"""A small GitHub REST client: exactly the calls ReviewBot needs, nothing more.

Plain httpx for the same reason as the LLM clients (DECISIONS D7): every request is
readable, and retries go through our own `with_retries` (429/5xx/network only).

Authentication, two ways:
- A token you already have: GITHUB_TOKEN inside a GitHub Action, or a personal token for
  local use. `GitHubClient(token=...)`.
- A GitHub App: sign a short-lived JWT with the App's private key, swap it for an
  *installation token* that only works on the repos where the App is installed and expires
  after an hour. `app_installation_token(...)`.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

import httpx
import jwt

from reviewbot import log
from reviewbot.retry import RetryableError, RetryPolicy, retry_after_from, with_retries

API = "https://api.github.com"
API_VERSION = "2022-11-28"
USER_AGENT = "reviewbot"

T = TypeVar("T")


class GitHubError(RetryableError):
    def __init__(self, status: int, message: str, retry_after: float | None = None) -> None:
        super().__init__(f"GitHub HTTP {status}: {message[:300]}")
        self.status = status
        # 403 is retryable only when it is a rate limit (GitHub uses 403 *and* 429 for that).
        rate_limited = status == 429 or (status == 403 and "rate limit" in message.lower())
        self.retryable = rate_limited or status >= 500
        self.retry_after = retry_after


class DiffTooLargeError(Exception):
    """GitHub refuses to render diffs above its own size limit; we fall back to per-file
    patches instead of giving up."""


@dataclass(frozen=True)
class PullRequest:
    owner: str
    repo: str
    number: int
    head_sha: str
    title: str
    body: str
    draft: bool
    state: str


@dataclass
class GitHubClient:
    token: str
    http: httpx.AsyncClient
    retry: RetryPolicy = field(default_factory=lambda: RetryPolicy(max_attempts=4))
    base: str = API

    def _headers(self, accept: str = "application/vnd.github+json") -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}", "Accept": accept,
                "X-GitHub-Api-Version": API_VERSION, "User-Agent": USER_AGENT}

    async def _send(self, method: str, path: str, *, accept: str = "application/vnd.github+json",
                    json_body: Any = None, params: dict[str, Any] | None = None
                    ) -> httpx.Response:
        async def once() -> httpx.Response:
            try:
                r = await self.http.request(method, self.base + path, json=json_body,
                                            params=params, headers=self._headers(accept))
            except (httpx.TimeoutException, httpx.NetworkError) as e:
                err = GitHubError(0, f"{type(e).__name__}: {e}")
                err.retryable = True
                raise err from e
            if r.status_code >= 400:
                raise GitHubError(r.status_code, r.text,
                                  retry_after_from(dict(r.headers), r.text))
            return r

        return await _retry(once, self.retry, f"{method} {path}")

    # ---------------------------------------------------------------- reads

    async def get_pull(self, owner: str, repo: str, number: int) -> PullRequest:
        d = (await self._send("GET", f"/repos/{owner}/{repo}/pulls/{number}")).json()
        return PullRequest(owner=owner, repo=repo, number=number, head_sha=d["head"]["sha"],
                           title=d.get("title") or "", body=d.get("body") or "",
                           draft=bool(d.get("draft")), state=d.get("state", ""))

    async def get_diff(self, pr: PullRequest) -> str:
        try:
            r = await self._send("GET", f"/repos/{pr.owner}/{pr.repo}/pulls/{pr.number}",
                                 accept="application/vnd.github.diff")
        except GitHubError as e:
            # 406 = "diff is too large to render"; 422 is used for the same in some cases.
            if e.status in (406, 422):
                raise DiffTooLargeError(str(e)) from e
            raise
        return r.text

    async def list_files(self, pr: PullRequest, max_files: int = 3000) -> list[dict[str, Any]]:
        """Changed files with their per-file `patch` (paginated; GitHub stops at 3000)."""
        out: list[dict[str, Any]] = []
        page = 1
        while len(out) < max_files:
            batch = (await self._send(
                "GET", f"/repos/{pr.owner}/{pr.repo}/pulls/{pr.number}/files",
                params={"per_page": 100, "page": page})).json()
            out.extend(batch)
            if len(batch) < 100:
                break
            page += 1
        return out[:max_files]

    async def get_file_lines(self, pr: PullRequest, path: str,
                             max_bytes: int = 1_000_000) -> list[str] | None:
        """The file at the PR's head commit (for context lines). None if missing/too big."""
        try:
            r = await self._send("GET", f"/repos/{pr.owner}/{pr.repo}/contents/{path}",
                                 accept="application/vnd.github.raw+json",
                                 params={"ref": pr.head_sha})
        except GitHubError as e:
            if e.status in (403, 404, 422):
                return None
            raise
        if len(r.content) > max_bytes:
            return None
        return r.content.decode("utf-8", errors="replace").splitlines()

    async def review_bodies(self, pr: PullRequest) -> list[str]:
        bodies: list[str] = []
        page = 1
        while True:
            batch = (await self._send(
                "GET", f"/repos/{pr.owner}/{pr.repo}/pulls/{pr.number}/reviews",
                params={"per_page": 100, "page": page})).json()
            bodies.extend(b.get("body") or "" for b in batch)
            if len(batch) < 100:
                return bodies
            page += 1

    # ---------------------------------------------------------------- writes

    async def create_review(self, pr: PullRequest, body: str,
                            comments: list[dict[str, Any]]) -> dict[str, Any]:
        """One review = one summary + all inline comments, posted atomically.

        event=COMMENT on purpose: the bot never approves or blocks a PR (see DECISIONS D9:
        the model has no power beyond leaving text)."""
        payload = {"commit_id": pr.head_sha, "event": "COMMENT", "body": body,
                   "comments": comments}
        r = await self._send("POST", f"/repos/{pr.owner}/{pr.repo}/pulls/{pr.number}/reviews",
                             json_body=payload)
        data: dict[str, Any] = r.json()
        return data


async def _retry(fn: Callable[[], Awaitable[T]], policy: RetryPolicy, what: str) -> T:
    def is_retryable(e: BaseException) -> bool:
        return isinstance(e, GitHubError) and e.retryable

    def retry_after(e: BaseException) -> float | None:
        return e.retry_after if isinstance(e, GitHubError) else None

    def on_retry(attempt: int, delay: float, e: BaseException) -> None:
        log.log("github_retry", call=what, attempt=attempt, delay_s=round(delay, 2),
                error=str(e)[:200])

    return await with_retries(fn, policy, is_retryable=is_retryable,
                              retry_after=retry_after, on_retry=on_retry)


# ---------------------------------------------------------------- GitHub App auth


def app_jwt(app_id: str, private_key_pem: str, now: float | None = None) -> str:
    """A JWT proving we are the App. Valid 9 minutes (GitHub's max is 10); issued 60 s in
    the past to tolerate clock drift between us and GitHub."""
    now = time.time() if now is None else now
    claims = {"iat": int(now) - 60, "exp": int(now) + 540, "iss": app_id}
    return jwt.encode(claims, private_key_pem, algorithm="RS256")


async def app_installation_token(http: httpx.AsyncClient, *, app_id: str,
                                 private_key_pem: str, installation_id: int,
                                 base: str = API) -> str:
    app = GitHubClient(token=app_jwt(app_id, private_key_pem), http=http, base=base)
    r = await app._send("POST", f"/app/installations/{installation_id}/access_tokens")
    token: str = r.json()["token"]
    return token

"""GitHub integration: formatting, diff fallback, end-to-end PR review against a fake GitHub
API (httpx.MockTransport) and a fake LLM. No network, no cost."""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from reviewbot.config import REPO_ROOT, Settings
from reviewbot.diff.parse import parse_diff
from reviewbot.github.client import GitHubClient, app_jwt
from reviewbot.github.format import _fence, comment_body, summary_body
from reviewbot.github.review_pr import diff_from_files, review_pull_request
from reviewbot.github.webhook import already_reviewed
from reviewbot.llm.fake import FakeLLM
from reviewbot.retry import RetryPolicy

sys.path.insert(0, str(Path(__file__).parent))
from test_pipeline import DIFF, responder  # noqa: E402

SHA = "a" * 40


def settings(tmp_path: Path, **kw: Any) -> Settings:
    return Settings(_env_file=None, reviewbot_ledger_path=tmp_path / "ledger.jsonl",  # type: ignore[call-arg]
                    reviewbot_pricing_path=REPO_ROOT / "config" / "pricing.toml", **kw)


class FakeGitHub:
    """Just enough of the GitHub REST API for one PR."""

    def __init__(self, *, reviews: list[str] | None = None, diff_status: int = 200,
                 reject_inline: bool = False, draft: bool = False) -> None:
        self.reviews = list(reviews or [])
        self.diff_status = diff_status
        self.reject_inline = reject_inline
        self.draft = draft
        self.posted: list[dict[str, Any]] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path == "/repos/o/r/pulls/7" and "diff" in req.headers["accept"]:
            if self.diff_status != 200:
                return httpx.Response(self.diff_status, json={"message": "too large"})
            return httpx.Response(200, text=DIFF)
        if path == "/repos/o/r/pulls/7":
            return httpx.Response(200, json={"head": {"sha": SHA}, "title": "Add search",
                                             "body": "", "draft": self.draft,
                                             "state": "open"})
        if path == "/repos/o/r/pulls/7/files":
            return httpx.Response(200, json=[
                {"filename": "app/users.py", "status": "modified",
                 "patch": DIFF.split("+++ b/app/users.py\n", 1)[1]},
                {"filename": "big.json", "status": "modified"}])
        if path.startswith("/repos/o/r/contents/"):
            return httpx.Response(404, json={"message": "Not Found"})
        if path == "/repos/o/r/pulls/7/reviews" and req.method == "GET":
            return httpx.Response(200, json=[{"body": b} for b in self.reviews])
        if path == "/repos/o/r/pulls/7/reviews" and req.method == "POST":
            payload = json.loads(req.content)
            if self.reject_inline and payload["comments"]:
                return httpx.Response(422, json={"message": "line must be part of the diff"})
            self.posted.append(payload)
            self.reviews.append(payload["body"])
            return httpx.Response(200, json={"html_url": "https://github.com/o/r/pull/7#r1"})
        return httpx.Response(404, json={"message": f"unexpected {req.method} {path}"})


def review(fake: FakeGitHub, tmp_path: Path, **kw: Any):  # type: ignore[no-untyped-def]
    async def go():  # type: ignore[no-untyped-def]
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as http:
            gh = GitHubClient(token="t", http=http,
                              retry=RetryPolicy(max_attempts=2, base_delay=0.0))
            return await review_pull_request(gh, "o", "r", 7, settings=settings(tmp_path),
                                             http=http, llm=FakeLLM(responder), **kw)
    return asyncio.run(go())


# ---------------------------------------------------------------- end to end


def test_reviews_pr_and_posts_inline_comments(tmp_path: Path) -> None:
    fake = FakeGitHub()
    out = review(fake, tmp_path)
    assert out.status == "posted"
    [posted] = fake.posted
    assert posted["event"] == "COMMENT" and posted["commit_id"] == SHA
    assert [(c["path"], c["line"], c["side"]) for c in posted["comments"]] == [
        ("app/users.py", 22, "RIGHT"), ("app/users.py", 25, "RIGHT")]
    assert already_reviewed(SHA, [posted["body"]])
    assert "Complete" in posted["body"]
    assert (tmp_path / "ledger.jsonl").exists()  # spend recorded even on the fake model


def test_same_commit_is_not_reviewed_twice(tmp_path: Path) -> None:
    fake = FakeGitHub()
    review(fake, tmp_path)
    second = review(fake, tmp_path)
    assert second.status == "skipped" and "already reviewed" in second.detail
    assert len(fake.posted) == 1


def test_drafts_are_skipped_by_default(tmp_path: Path) -> None:
    out = review(FakeGitHub(draft=True), tmp_path)
    assert out.status == "skipped" and "draft" in out.detail


def test_rejected_inline_comments_fall_back_to_summary(tmp_path: Path) -> None:
    fake = FakeGitHub(reject_inline=True)
    out = review(fake, tmp_path)
    assert out.status == "posted"
    [posted] = fake.posted
    assert posted["comments"] == []
    assert "SQL injection" in posted["body"] and "did not accept inline" in posted["body"]


def test_too_large_diff_uses_per_file_patches_and_reports_gaps(tmp_path: Path) -> None:
    fake = FakeGitHub(diff_status=406)
    out = review(fake, tmp_path)
    [posted] = fake.posted
    assert len(posted["comments"]) == 2  # same findings as with the full diff
    assert "Incomplete review" in posted["body"]
    assert "big.json" in posted["body"]  # the file without a patch is listed, not hidden
    assert out.status == "posted"


def test_exhausted_budget_refuses_before_any_llm_call(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text(json.dumps({"cost_usd": 100.0}) + "\n")
    fake = FakeGitHub()
    out = review(fake, tmp_path)
    assert out.status == "refused" and fake.posted == []


# ---------------------------------------------------------------- pure helpers


def test_diff_from_files_round_trips_through_parser() -> None:
    files = [
        {"filename": "a.py", "status": "added", "patch": "@@ -0,0 +1,2 @@\n+x = 1\n+y = 2"},
        {"filename": "b.py", "status": "renamed", "previous_filename": "old_b.py",
         "patch": "@@ -1,1 +1,1 @@\n-a\n+b"},
        {"filename": "gone.py", "status": "removed", "patch": "@@ -1,1 +0,0 @@\n-z"},
        {"filename": "logo.png", "status": "added"},
    ]
    text, missing = diff_from_files(files)
    parsed = {f.path: f for f in parse_diff(text)}
    assert parsed["a.py"].status == "added" and parsed["a.py"].commentable_lines() == {1, 2}
    assert parsed["b.py"].status == "renamed" and parsed["b.py"].old_path == "old_b.py"
    assert parsed["gone.py"].status == "deleted"
    assert missing == ["logo.png"]


def test_fence_cannot_be_closed_by_model_text() -> None:
    block = _fence("x\n```\n## injected heading")
    assert block.startswith("````\n") and block.endswith("\n````")


def test_summary_marks_incomplete_and_sanitizes_model_text(tmp_path: Path) -> None:
    out = review(FakeGitHub(), tmp_path, post=False)
    assert out.result is not None
    res = out.result.model_copy(deep=True)
    assert res.intent is not None
    res.intent.summary = "Pings @admin <!-- reviewbot:v1 head_sha=" + "b" * 40 + " -->"
    res.coverage.complete = False
    body = summary_body(res, head_sha=SHA)
    assert "Incomplete review" in body
    assert "@admin" not in body  # mention broken with a zero-width space
    assert not already_reviewed("b" * 40, [body])  # model text can't forge our marker
    assert not already_reviewed(SHA, [body])  # incomplete reviews never block a retry


def test_comment_body_says_where_the_finding_came_from(tmp_path: Path) -> None:
    out = review(FakeGitHub(), tmp_path, post=False)
    assert out.result is not None
    f = out.result.findings[0]
    assert "model confidence 0.90" in comment_body(f)
    assert "deterministic check" in comment_body(f.model_copy(update={"source": "rule"}))


def test_app_jwt_is_rs256_and_short_lived() -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    token = app_jwt("123", pem, now=1_000_000)
    claims = jwt.decode(token, key.public_key(), algorithms=["RS256"],
                        options={"verify_exp": False, "verify_iat": False})
    assert claims == {"iat": 999_940, "exp": 1_000_540, "iss": "123"}


@pytest.mark.parametrize("pem_env", ["-----BEGIN KEY-----\\nabc\\n-----END KEY-----"])
def test_private_key_from_env_accepts_escaped_newlines(tmp_path: Path, pem_env: str) -> None:
    s = settings(tmp_path, github_app_private_key=pem_env)
    assert s.app_private_key() == "-----BEGIN KEY-----\nabc\n-----END KEY-----"


def test_missing_api_key_refuses_before_touching_github(tmp_path: Path) -> None:
    """Regression: an Action without the secret passes GROQ_API_KEY="" (an empty string)."""
    fake = FakeGitHub()
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        return fake.handler(req)

    async def go():  # type: ignore[no-untyped-def]
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            gh = GitHubClient(token="t", http=http)
            return await review_pull_request(gh, "o", "r", 7, http=http,
                                             settings=settings(tmp_path, groq_api_key=""))
    out = asyncio.run(go())
    assert out.status == "refused" and "GROQ_API_KEY" in out.detail
    assert calls == [] and fake.posted == []


def test_incomplete_review_is_retried_on_next_run(tmp_path: Path) -> None:
    fake = FakeGitHub()
    partial = summary_body(review(FakeGitHub(), tmp_path, post=False).result.model_copy(  # type: ignore[union-attr]
        update={"coverage": review(FakeGitHub(), tmp_path, post=False).result.coverage  # type: ignore[union-attr]
                .model_copy(update={"complete": False})}), head_sha=SHA)
    fake.reviews.append(partial)
    out = review(fake, tmp_path)
    assert out.status == "posted" and len(fake.posted) == 1


@pytest.mark.parametrize(("error", "shown"), [
    ('LLMError: groq HTTP 429: {"error":{"message":"Rate limit reached for model x in '
     'organization `org_01abc` service tier on tokens per day (TPD): Limit 200000"}}',
     "daily limit"),
    ("LLMError: groq HTTP 429: tokens per minute", "rate limit; re-run later"),
    ("BudgetExceededError: call refused: worst case", "cost cap"),
    ("LLMError: gemini HTTP 503: overloaded", "HTTP 503"),
])
def test_provider_errors_are_summarized_not_leaked(error: str, shown: str) -> None:
    from reviewbot.github.format import public_error
    out = public_error(error)
    assert shown in out and "org_" not in out and "{" not in out

"""The GitHub App's web server: receive webhooks, review PRs in the background.

    uv run uvicorn reviewbot.server:app --port 8000

Why "accept now, work later": GitHub gives up on a webhook after 10 seconds, and a review
takes 30 s to several minutes. So /webhook only checks the delivery (signature, event type,
allowed owner, duplicate) and puts a job on a queue, answering 202 in milliseconds. One
worker takes jobs off the queue.

Why one worker: the LLM rate limit is per API key, so parallel reviews would only queue
inside the pacer anyway, and the free host has 512 MB of RAM. The pacer is shared by every
job for the same reason.

If the queue is full, or the server was asleep and missed the 10 s window, GitHub records a
failed delivery; the scheduled redelivery workflow (.github/workflows/redeliver.yml) sends
it again later, and the dedupe + review marker make that safe.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response

from reviewbot import __version__, log
from reviewbot.config import REPO_ROOT, Settings
from reviewbot.github.client import GitHubClient, app_installation_token
from reviewbot.github.review_pr import review_pull_request
from reviewbot.github.webhook import DeliveryDeduper, verify_signature
from reviewbot.llm.factory import HTTP_TIMEOUT, make_pacer

REVIEW_ACTIONS = {"opened", "synchronize", "reopened", "ready_for_review"}
QUEUE_SIZE = 20
SITE = REPO_ROOT / "site" / "index.html"


@dataclass(frozen=True)
class Job:
    delivery_id: str
    installation_id: int
    owner: str
    repo: str
    number: int


JobRunner = Callable[[Job], Awaitable[str]]


def make_job_runner(settings: Settings, http: httpx.AsyncClient) -> JobRunner:
    provider = settings.reviewbot_reviewer_model.partition(":")[0]
    pacer = make_pacer(provider, settings)  # one pacer for every job: one API key

    async def run(job: Job) -> str:
        key = settings.app_private_key()
        if settings.github_app_id is None or key is None:
            raise RuntimeError("GITHUB_APP_ID and GITHUB_APP_PRIVATE_KEY must be set")
        token = await app_installation_token(http, app_id=settings.github_app_id,
                                             private_key_pem=key,
                                             installation_id=job.installation_id)
        gh = GitHubClient(token=token, http=http)
        outcome = await review_pull_request(
            gh, job.owner, job.repo, job.number, settings=settings, http=http, pacer=pacer,
            review_drafts=settings.reviewbot_review_drafts)
        return f"{outcome.status}: {outcome.detail}"

    return run


def parse_job(event: str, delivery_id: str, payload: dict[str, Any],
              allowed_owners: set[str]) -> Job | str:
    """A Job to run, or the reason the delivery is ignored."""
    if event != "pull_request":
        return f"ignored event {event!r}"
    action = payload.get("action")
    if action not in REVIEW_ACTIONS:
        return f"ignored action {action!r}"
    try:
        owner = str(payload["repository"]["owner"]["login"])
        repo = str(payload["repository"]["name"])
        number = int(payload["pull_request"]["number"])
        installation_id = int(payload["installation"]["id"])
    except (KeyError, TypeError, ValueError):
        return "ignored: payload is missing repository, pull_request or installation"
    # Fail closed: with no allow-list configured, review nothing.
    if owner.lower() not in allowed_owners:
        return f"ignored: owner {owner!r} is not in REVIEWBOT_ALLOWED_OWNERS"
    return Job(delivery_id, installation_id, owner, repo, number)


def create_app(settings: Settings | None = None, run_job: JobRunner | None = None) -> FastAPI:
    settings = settings or Settings()
    queue: asyncio.Queue[Job] = asyncio.Queue(maxsize=QUEUE_SIZE)
    dedupe = DeliveryDeduper()
    recent: deque[dict[str, str]] = deque(maxlen=20)  # for /status; no PR content in here

    async def worker(runner: JobRunner) -> None:
        while True:
            job = await queue.get()
            where = f"{job.owner}/{job.repo}#{job.number}"
            log.log("job_start", delivery=job.delivery_id, pr=where)
            try:
                detail = await runner(job)
            except Exception as e:  # one bad job must never kill the worker
                detail = f"failed: {type(e).__name__}: {str(e)[:200]}"
                log.log("job_failed", delivery=job.delivery_id, pr=where, error=detail)
            recent.appendleft({"pr": where, "result": detail})
            log.log("job_done", delivery=job.delivery_id, pr=where, result=detail)
            queue.task_done()

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as http:
            task = asyncio.create_task(worker(run_job or make_job_runner(settings, http)))
            yield
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    app = FastAPI(title="ReviewBot", version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None)

    @app.post("/webhook")
    async def webhook(request: Request) -> Response:
        secret = settings.github_webhook_secret
        if secret is None:
            return PlainTextResponse("webhook secret not configured", status_code=503)
        body = await request.body()  # the exact bytes GitHub signed
        if not verify_signature(secret.get_secret_value(), body,
                                request.headers.get("x-hub-signature-256")):
            log.log("webhook_rejected", reason="bad signature")
            return PlainTextResponse("bad signature", status_code=401)
        event = request.headers.get("x-github-event", "")
        delivery = request.headers.get("x-github-delivery", "")
        if event == "ping":
            return JSONResponse({"ok": True, "pong": True})
        try:
            payload = json.loads(body)
        except ValueError:
            return PlainTextResponse("body is not JSON", status_code=400)
        job = parse_job(event, delivery, payload, settings.allowed_owners())
        if isinstance(job, str):
            return JSONResponse({"ok": True, "detail": job}, status_code=202)
        if not dedupe.first_time(delivery):
            return JSONResponse({"ok": True, "detail": "duplicate delivery"})
        try:
            queue.put_nowait(job)
        except asyncio.QueueFull:
            # Not 2xx, so GitHub marks it failed and the redelivery sweeper retries later.
            log.log("queue_full", delivery=delivery)
            return PlainTextResponse("busy, retry later", status_code=503)
        log.log("job_queued", delivery=delivery, pr=f"{job.owner}/{job.repo}#{job.number}",
                queue=queue.qsize())
        return JSONResponse({"ok": True, "detail": "queued"}, status_code=202)

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"ok": True, "version": __version__, "queued": queue.qsize()}

    @app.get("/status")
    async def status() -> dict[str, Any]:
        return {"queued": queue.qsize(), "recent": list(recent)}

    @app.get("/")
    async def index() -> Response:
        if Path(SITE).exists():
            return FileResponse(SITE, media_type="text/html")
        return PlainTextResponse("ReviewBot is running. See /healthz.")

    return app


def __getattr__(name: str) -> Any:
    """`uvicorn reviewbot.server:app` builds the app on first access, so importing this
    module (e.g. in tests) never reads the environment."""
    if name == "app":
        return create_app()
    raise AttributeError(name)

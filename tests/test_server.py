"""Webhook server: every delivery is checked before any work is queued."""

import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from reviewbot.config import Settings
from reviewbot.github.webhook import sign
from reviewbot.server import Job, create_app, parse_job

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
from redeliver_failed import failed_guids  # noqa: E402

SECRET = "whsec"


def pr_event(owner: str = "me", action: str = "opened") -> dict[str, Any]:
    return {"action": action, "repository": {"name": "r", "owner": {"login": owner}},
            "pull_request": {"number": 7}, "installation": {"id": 99}}


@pytest.fixture
def server():  # type: ignore[no-untyped-def]
    ran: list[Job] = []

    async def runner(job: Job) -> str:
        ran.append(job)
        return "posted: fake"

    s = Settings(_env_file=None, github_webhook_secret=SECRET,  # type: ignore[call-arg]
                 reviewbot_allowed_owners="Me, other-org")
    with TestClient(create_app(s, run_job=runner)) as client:
        yield client, ran


def post(client: TestClient, payload: Any, *, event: str = "pull_request",
         delivery: str = "d1", secret: str = SECRET):  # type: ignore[no-untyped-def]
    body = json.dumps(payload).encode()
    return client.post("/webhook", content=body, headers={
        "X-Hub-Signature-256": sign(secret, body), "X-GitHub-Event": event,
        "X-GitHub-Delivery": delivery, "Content-Type": "application/json"})


def wait_for(cond, timeout: float = 2.0) -> bool:  # type: ignore[no-untyped-def]
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_valid_pr_event_is_queued_and_reviewed(server) -> None:  # type: ignore[no-untyped-def]
    client, ran = server
    r = post(client, pr_event())
    assert r.status_code == 202 and r.json()["detail"] == "queued"
    assert wait_for(lambda: len(ran) == 1)
    assert ran[0] == Job("d1", 99, "me", "r", 7)
    assert wait_for(lambda: client.get("/status").json()["recent"] != [])


def test_forged_signature_is_rejected(server) -> None:  # type: ignore[no-untyped-def]
    client, ran = server
    assert post(client, pr_event(), secret="guess").status_code == 401
    assert ran == []


def test_duplicate_delivery_runs_once(server) -> None:  # type: ignore[no-untyped-def]
    client, ran = server
    post(client, pr_event(), delivery="same")
    r = post(client, pr_event(), delivery="same")
    assert r.json()["detail"] == "duplicate delivery"
    assert wait_for(lambda: len(ran) == 1)
    time.sleep(0.05)
    assert len(ran) == 1


def test_stranger_repos_and_other_events_are_ignored(server) -> None:  # type: ignore[no-untyped-def]
    client, ran = server
    assert "not in REVIEWBOT_ALLOWED_OWNERS" in post(client, pr_event("stranger")).text
    assert "ignored action" in post(client, pr_event(action="closed"), delivery="2").text
    assert "ignored event" in post(client, {}, event="issues", delivery="3").text
    assert post(client, {}, event="ping", delivery="4").json()["pong"]
    time.sleep(0.05)
    assert ran == []


def test_empty_allow_list_reviews_nothing() -> None:
    assert isinstance(parse_job("pull_request", "d", pr_event(), set()), str)


def test_missing_secret_refuses_everything() -> None:
    s = Settings(_env_file=None, reviewbot_allowed_owners="me")  # type: ignore[call-arg]
    with TestClient(create_app(s, run_job=lambda j: None)) as client:  # type: ignore[arg-type,return-value]
        assert post(client, pr_event()).status_code == 503


def test_health_and_page(server) -> None:  # type: ignore[no-untyped-def]
    client, _ = server
    assert client.get("/healthz").json()["ok"]
    assert client.get("/").status_code == 200


def test_redelivery_picks_only_events_that_never_succeeded() -> None:
    t = "2026-12-01T10:00:00Z"
    deliveries = [
        {"id": 1, "guid": "a", "delivered_at": t, "status_code": 502},
        {"id": 2, "guid": "a", "delivered_at": "2026-12-01T10:30:00Z", "status_code": 202},
        {"id": 3, "guid": "b", "delivered_at": t, "status_code": 0},
        {"id": 4, "guid": "b", "delivered_at": "2026-12-01T10:30:00Z", "status_code": 503},
        {"id": 5, "guid": "c", "delivered_at": "2026-11-01T10:00:00Z", "status_code": 500},
    ]
    from datetime import UTC, datetime
    assert failed_guids(deliveries, datetime(2026, 12, 1, tzinfo=UTC)) == [4]


def test_crashing_job_does_not_kill_the_worker() -> None:
    calls: list[int] = []

    async def runner(job: Job) -> str:
        calls.append(job.number)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return "posted: ok"

    s = Settings(_env_file=None, github_webhook_secret=SECRET,  # type: ignore[call-arg]
                 reviewbot_allowed_owners="me")
    with TestClient(create_app(s, run_job=runner)) as client:
        post(client, pr_event(), delivery="x1")
        post(client, pr_event(), delivery="x2")
        assert wait_for(lambda: len(client.get("/status").json()["recent"]) == 2)
        results = [r["result"] for r in client.get("/status").json()["recent"]]
    assert results == ["posted: ok", "failed: RuntimeError: boom"]

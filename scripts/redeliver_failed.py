"""Redeliver GitHub App webhook deliveries that failed (e.g. while the free server slept).

    uv run python -I scripts/redeliver_failed.py [--since-hours 6] [--dry-run]

Why: GitHub does not retry failed webhooks by itself, and Render's free instance sleeps
after 15 idle minutes and takes ~1 minute to wake, longer than GitHub's 10 s timeout. So the
first PR after a quiet period fails. This script (run every 30 minutes by
.github/workflows/redeliver.yml) lists recent deliveries and asks GitHub to send each failed
one again, unless a later attempt of the same delivery already succeeded. The request itself
wakes the server up.

Safe to run repeatedly: the server dedupes delivery IDs and skips commits that already carry
a ReviewBot review marker.

Needs GITHUB_APP_ID and GITHUB_APP_PRIVATE_KEY (or ..._PATH) in the environment.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from reviewbot.config import Settings
from reviewbot.github.client import API, GitHubClient, app_jwt


def failed_guids(deliveries: list[dict[str, Any]], since: datetime) -> list[int]:
    """IDs to redeliver: one per GUID whose every attempt failed, within the window.

    A delivery is redelivered under the same GUID with a new ID, so group by GUID: if any
    attempt got a 2xx, the event was handled and must not be sent again.
    """
    by_guid: dict[str, list[dict[str, Any]]] = {}
    for d in deliveries:
        when = datetime.fromisoformat(d["delivered_at"].replace("Z", "+00:00"))
        if when >= since:
            by_guid.setdefault(d["guid"], []).append(d)
    out = []
    for attempts in by_guid.values():
        if any(200 <= int(a.get("status_code") or 0) < 300 for a in attempts):
            continue
        out.append(max(attempts, key=lambda a: a["delivered_at"])["id"])
    return sorted(out)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since-hours", type=float, default=6.0)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    settings = Settings()
    key = settings.app_private_key()
    if settings.github_app_id is None or key is None:
        print("GITHUB_APP_ID and GITHUB_APP_PRIVATE_KEY are required", file=sys.stderr)
        return 2
    since = datetime.now(UTC) - timedelta(hours=args.since_hours)
    async with httpx.AsyncClient(timeout=30) as http:
        gh = GitHubClient(token=app_jwt(settings.github_app_id, key), http=http, base=API)
        deliveries: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(10):  # at most 1000 recent deliveries
            params: dict[str, Any] = {"per_page": 100}
            if cursor:
                params["cursor"] = cursor
            r = await gh._send("GET", "/app/hook/deliveries", params=params)
            page = r.json()
            deliveries += page
            nxt = r.links.get("next", {}).get("url", "")
            if not page or "cursor=" not in nxt:
                break
            oldest = min(datetime.fromisoformat(d["delivered_at"].replace("Z", "+00:00"))
                         for d in page)
            if oldest < since:
                break
            cursor = nxt.split("cursor=")[1].split("&")[0]
        todo = failed_guids(deliveries, since)
        print(f"{len(deliveries)} recent deliveries, {len(todo)} failed and not yet redelivered")
        for delivery_id in todo:
            if args.dry_run:
                print(f"would redeliver {delivery_id}")
                continue
            await gh._send("POST", f"/app/hook/deliveries/{delivery_id}/attempts")
            print(f"redelivered {delivery_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

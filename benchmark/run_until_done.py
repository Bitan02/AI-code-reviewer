"""Keep resuming the benchmark on a rate-limited free tier until every case is done.

    uv run python -I benchmark/run_until_done.py

Loop: run the multi-stage variant, then the single-prompt variant (each resumes where it
stopped and retries incomplete cases). If a run stops on the provider's daily limit
(exit 4), wait and try again; the limit is a rolling 24 h window, so capacity comes back
gradually. When both variants are complete, run the judge + metrics once.

Stops (instead of looping forever) on anything unexpected: budget cap (exit 3), a crash,
or too many rounds. Safe to kill and restart at any time: all progress is on disk.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WAIT_S = 30 * 60
MAX_ROUNDS = 400  # ~8 days of 30-minute waits: a hard stop, never an endless loop
EXIT_DAILY_LIMIT = 4


def say(msg: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M} {msg}", flush=True)


def missing_or_incomplete() -> int:
    """Cases without a complete saved result, across both variants (read from disk)."""
    ids = [json.loads(x)["id"] for x in (ROOT / "benchmark/data/cases.jsonl")
           .read_text(encoding="utf-8").splitlines() if x.strip()]
    todo = 0
    for variant in ("multi", "single"):
        for cid in ids:
            path = ROOT / "benchmark/results/raw" / variant / f"{cid}.json"
            done = path.exists() and json.loads(path.read_text(encoding="utf-8"))[
                "result"]["coverage"]["complete"]
            todo += not done
    return todo


def run(*args: str) -> int:
    cmd = [sys.executable, "-I", *args]
    return subprocess.run(cmd, cwd=ROOT).returncode


def main() -> int:
    for round_no in range(1, MAX_ROUNDS + 1):
        codes = []
        for variant in ("multi", "single"):
            code = run("benchmark/run.py", "--variant", variant, "--retry-incomplete")
            say(f"round {round_no}: {variant} exit {code}")
            codes.append(code)
            if code != 0:
                break  # don't start the next variant on a limit or an error
        if all(c == 0 for c in codes) and len(codes) == 2:
            left = missing_or_incomplete()
            if left == 0:
                say("all cases complete; running judge + metrics")
                code = run("benchmark/evaluate.py")
                if code != 0:
                    return code
                for step in (["benchmark/failure_analysis.py"],
                             ["benchmark/judge_validation.py", "sheet"],
                             ["scripts/publish_results.py"]):
                    run(*step)
                say("done: label benchmark/labels/judge_labels.csv, then run "
                    "judge_validation.py score and publish_results.py")
                return 0
            say(f"{left} case result(s) still incomplete (e.g. network errors); retrying")
        elif codes[-1] != EXIT_DAILY_LIMIT:
            say(f"stopping: unexpected exit code {codes[-1]} (not the daily limit)")
            return codes[-1]
        say(f"waiting {WAIT_S // 60} min")
        time.sleep(WAIT_S)
    say("stopping: too many rounds")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

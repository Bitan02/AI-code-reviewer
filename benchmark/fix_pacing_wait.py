"""One-off correction for results saved before commit "per-run pacing wait".

Bug: the benchmark shares one pacer across cases, and each result stored the pacer's
*running total* of rate-limit waiting instead of that case's own wait. Within one run
session the total only grows, and it restarts at 0 in a new session. So, in the order the
files were written, a case's own wait is (its total - previous total), or its total when
the value dropped (new session).

The original value is kept as `pacing_wait_s_cumulative_raw` so the correction can be
checked. Idempotent: files already corrected are skipped.

    uv run python -I benchmark/fix_pacing_wait.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path

RAW = Path(__file__).resolve().parents[1] / "benchmark" / "results" / "raw"


def main() -> None:
    for variant_dir in sorted(p for p in RAW.iterdir() if p.is_dir()):
        files = sorted(variant_dir.glob("*.json"), key=os.path.getmtime)
        prev = 0.0
        fixed = 0
        for path in files:
            rec = json.loads(path.read_text(encoding="utf-8"))
            res = rec["result"]
            if "pacing_wait_s_cumulative_raw" in res:
                prev = res["pacing_wait_s_cumulative_raw"]
                continue
            total = float(res["pacing_wait_s"])
            own = total - prev if total >= prev else total
            res["pacing_wait_s_cumulative_raw"] = total
            res["pacing_wait_s"] = round(own, 2)
            prev = total
            stat = path.stat()
            path.write_text(json.dumps(rec, indent=1), encoding="utf-8")
            os.utime(path, (stat.st_atime, stat.st_mtime))  # keep the write order intact
            fixed += 1
        print(f"{variant_dir.name}: corrected {fixed} file(s)")


if __name__ == "__main__":
    main()

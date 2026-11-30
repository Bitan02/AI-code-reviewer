"""Structured logs: one JSON object per line on stderr.

JSON lines can be grepped locally and parsed by any log tool in production. stdout stays
clean for the actual result.
"""

from __future__ import annotations

import json
import sys
import time
from typing import Any

_enabled = True


def set_enabled(on: bool) -> None:
    global _enabled
    _enabled = on


def log(event: str, **fields: Any) -> None:
    if not _enabled:
        return
    row = {"ts": round(time.time(), 3), "event": event, **fields}
    print(json.dumps(row, default=str), file=sys.stderr, flush=True)

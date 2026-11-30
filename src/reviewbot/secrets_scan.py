"""Block commits that contain API keys or private keys.

Runs as a git pre-commit hook (install with `uv run python scripts/install_hooks.py`) and
in CI. It scans the *staged* version of each file (what would actually be committed), not
the working copy.

Why our own small scanner instead of e.g. gitleaks: no extra binary to download and trust,
and the patterns we care about (Groq, Google, GitHub, private keys) fit in one screen.
gitleaks is the better choice for a large team; this is the explainable choice here.

To allow a deliberate match (e.g. a fake key in a test), put `secret-scan: allow` on that line.
"""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

PATTERNS: dict[str, re.Pattern[str]] = {
    "Groq API key": re.compile(r"\bgsk_[A-Za-z0-9]{40,}"),
    "Google API key": re.compile(r"\bAIza[0-9A-Za-z_\-]{35}"),
    "Google API key (AQ. format)": re.compile(r"\bAQ\.[A-Za-z0-9_\-]{40,}"),
    "GitHub token": re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}"),
    "GitHub fine-grained token": re.compile(r"\bgithub_pat_[A-Za-z0-9_]{60,}"),
    "OpenAI-style key": re.compile(r"\bsk-[A-Za-z0-9_\-]{32,}"),
    "Private key": re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    "Filled secret in env file": re.compile(
        # [ \t]* not \s*: \s also matches newlines, which made an empty "TOKEN=" line take
        # the *next* line as its value.
        r"^[ \t]*[A-Z_]*(?:API_KEY|SECRET|TOKEN|PASSWORD)[ \t]*=[ \t]*['\"]?[^\s'\"#]{12,}",
        re.MULTILINE),
}
ENV_ONLY = {"Filled secret in env file"}
ALLOW = "secret-scan: allow"


@dataclass(frozen=True)
class Hit:
    path: str
    line: int
    kind: str


def scan_text(path: str, text: str) -> list[Hit]:
    hits: list[Hit] = []
    is_env = path.rsplit("/", 1)[-1].startswith(".env")
    for kind, pattern in PATTERNS.items():
        if kind in ENV_ONLY and not is_env:
            continue
        for m in pattern.finditer(text):
            line_no = text.count("\n", 0, m.start()) + 1
            line = text.splitlines()[line_no - 1] if text else ""
            if ALLOW not in line:
                hits.append(Hit(path, line_no, kind))
    return hits


def _staged_files() -> list[str]:
    out = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"],
        capture_output=True, check=True,
    ).stdout.decode()
    return [p for p in out.split("\0") if p]


def _staged_content(path: str) -> str | None:
    res = subprocess.run(["git", "show", f":{path}"], capture_output=True)
    if res.returncode != 0 or b"\0" in res.stdout[:8000]:  # missing or binary
        return None
    return res.stdout.decode("utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] != "--staged":
        targets = [(p, Path(p).read_text(encoding="utf-8", errors="replace")) for p in args]
    else:
        targets = [(p, c) for p in _staged_files() if (c := _staged_content(p)) is not None]
    hits = [h for path, text in targets for h in scan_text(path, text)]
    for h in hits:
        # Never print the secret itself, only where it is.
        print(f"SECRET? {h.path}:{h.line}: {h.kind}", file=sys.stderr)
    if hits:
        print(f"\nBlocked: {len(hits)} possible secret(s). Move them to .env (git-ignored). "
              f"If a match is intentional, add '{ALLOW}' on that line.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

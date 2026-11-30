"""Install the git pre-commit hook that blocks committed secrets.

    uv run python scripts/install_hooks.py
"""

from __future__ import annotations

import subprocess
from pathlib import Path

HOOK = """#!/bin/sh
# Installed by scripts/install_hooks.py: block commits containing API keys.
exec uv run --quiet python -m reviewbot.secrets_scan --staged
"""


def main() -> None:
    git_dir = subprocess.run(["git", "rev-parse", "--git-dir"], capture_output=True,
                             text=True, check=True).stdout.strip()
    hook = Path(git_dir) / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(HOOK, encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    print(f"installed {hook}")


if __name__ == "__main__":
    main()

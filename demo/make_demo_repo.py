"""Create the demo repository: a small app on `main` and a PR branch with planted bugs.

    uv run python -I demo/make_demo_repo.py <target-folder>

Then push it to GitHub and open a PR from `add-discounts` into `main`:

    cd <target-folder>
    gh repo create reviewbot-demo --public --source . --push
    git push -u origin add-discounts
    gh pr create --base main --head add-discounts --title "Add order search and discounts"

`main` includes .github/workflows/reviewbot.yml, so the GitHub Action reviews the PR once
the repository has a GROQ_API_KEY secret (or install the ReviewBot App on it instead).
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKFLOW = HERE.parent / "docs" / "examples" / "reviewbot.yml"


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True)


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    target = Path(sys.argv[1]).resolve()
    if target.exists() and any(target.iterdir()):
        print(f"{target} is not empty; choose a new folder", file=sys.stderr)
        return 2
    shutil.copytree(HERE / "base", target, dirs_exist_ok=True)
    (target / ".github" / "workflows").mkdir(parents=True)
    shutil.copy(WORKFLOW, target / ".github" / "workflows" / "reviewbot.yml")
    (target / ".gitignore").write_text("__pycache__/\n*.db\n", encoding="utf-8")
    git(target, "init", "-q", "-b", "main")
    git(target, "add", "-A")
    git(target, "commit", "-q", "-m", "feat: order service with tests")
    git(target, "checkout", "-q", "-b", "add-discounts")
    shutil.copytree(HERE / "pr", target, dirs_exist_ok=True)
    git(target, "add", "-A")
    git(target, "commit", "-q", "-m", "feat: order search and discount codes")
    git(target, "checkout", "-q", "main")
    print(f"demo repo ready at {target} (branches: main, add-discounts)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

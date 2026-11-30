"""Build the benchmark: BugsInPy bug cases + matched clean cases from the same projects.

    uv run python -I benchmark/build_dataset.py --bugs 40

Inputs (downloaded, git-ignored):
  benchmark/data/repos/BugsInPy      the BugsInPy index (only bug.info / bug_patch.txt read)
  benchmark/data/repos/<project>     partial clones of the upstream projects

Outputs:
  benchmark/data/cases.jsonl          COMMITTED: metadata only (ids, SHAs, line numbers)
  benchmark/data/build/<case id>/     git-ignored, rebuilt by this script:
      pr.diff      the diff the reviewer sees (base -> head, one source file)
      head.py      the file at head, for extra context lines
      fix.diff     bug cases: the developer's real fix (head -> base), for the judge
      message.txt  bug cases: the fix commit message, for the judge

Safety: upstream content is only read as text. Nothing from these repos is executed, and
git is always called with an argument list, never through a shell. Run with `python -I`.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import subprocess
import sys
from pathlib import Path

from reviewbot.bench.dataset import (
    MAX_CHANGED,
    MIN_CHANGED,
    BenchCase,
    code_changed,
    count_changed,
    is_source_py,
    looks_like_fix,
    looks_like_release,
    truth_lines,
)
from reviewbot.diff.parse import parse_diff

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "benchmark" / "data"
REPOS = DATA / "repos"
BUILD = DATA / "build"
INDEX = REPOS / "BugsInPy" / "projects"

SEED = 42
PER_PROJECT_MAX = 3
HISTORY_DEPTH = 300  # commits before each bug searched for its clean partner
LATER_FIX_WINDOW = 10  # a clean commit is rejected if one of the next N commits to its
                       # file looks like a fix


class GitError(Exception):
    pass


def git(repo: Path, *args: str, check: bool = True) -> str:
    res = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    if check and res.returncode != 0:
        raise GitError(f"git {' '.join(args[:3])}: {res.stderr.decode(errors='replace')[:300]}")
    return res.stdout.decode("utf-8", errors="replace")


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- BugsInPy index


def read_info(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    # Tolerate spaces around "=" (youtube-dl's entries are written `fixed_commit_id ="..."`).
    return dict(re.findall(r'^\s*(\w+)\s*=\s*"([^"]*)"', text, re.MULTILINE))


def eligible_bugs() -> dict[str, list[dict[str, str]]]:
    """Bugs whose fix touches exactly one non-test .py file with 1-12 changed lines."""
    by_project: dict[str, list[dict[str, str]]] = {}
    for proj_dir in sorted(p for p in INDEX.iterdir() if p.is_dir()):
        url = read_info(proj_dir / "project.info").get("github_url", "").rstrip("/")
        for bug_dir in sorted((proj_dir / "bugs").iterdir(), key=lambda p: p.name):
            if not bug_dir.name.isdigit():
                continue
            info = read_info(bug_dir / "bug.info")
            if not info.get("buggy_commit_id") or not info.get("fixed_commit_id"):
                log(f"  index: {proj_dir.name}-{bug_dir.name} has no commit ids, skipped")
                continue
            patch = (bug_dir / "bug_patch.txt").read_text(encoding="utf-8", errors="replace")
            files = re.findall(r"^diff --git a/(\S+) b/", patch, re.MULTILINE)
            if len(files) != 1 or not is_source_py(files[0]):
                continue
            if not MIN_CHANGED <= count_changed(patch) <= MAX_CHANGED:
                continue
            by_project.setdefault(proj_dir.name, []).append({
                "project": proj_dir.name, "id": bug_dir.name, "url": url, "file": files[0],
                "buggy": info["buggy_commit_id"], "fixed": info["fixed_commit_id"],
            })
    return by_project


def pick_round_robin(by_project: dict[str, list[dict[str, str]]], rng: random.Random
                     ) -> list[list[dict[str, str]]]:
    """Per project, a shuffled queue of candidates (at most PER_PROJECT_MAX are used)."""
    queues = []
    for proj in sorted(by_project):
        q = list(by_project[proj])
        rng.shuffle(q)
        queues.append(q)
    rng.shuffle(queues)
    return queues


# ---------------------------------------------------------------- upstream git


def ensure_repo(project: str, url: str) -> Path:
    repo = REPOS / project
    if not (repo / ".git").exists():
        repo.mkdir(parents=True, exist_ok=True)
        git(repo, "init", "-q")
        git(repo, "remote", "add", "origin", url + ".git")
        git(repo, "config", "remote.origin.promisor", "true")
        git(repo, "config", "remote.origin.partialclonefilter", "blob:none")
    return repo


def fetch(repo: Path, sha: str) -> None:
    if git(repo, "cat-file", "-t", sha, check=False).strip() == "commit":
        return
    git(repo, "fetch", "-q", "--filter=blob:none", f"--depth={HISTORY_DEPTH}", "origin", sha)


def file_diff(repo: Path, base: str, head: str, path: str) -> str:
    return git(repo, "diff", "--no-color", "--no-ext-diff", "-U3", base, head, "--", path)


def write_build(case_id: str, files: dict[str, str]) -> None:
    out = BUILD / case_id
    out.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (out / name).write_text(text, encoding="utf-8", newline="\n")


# ---------------------------------------------------------------- bug cases


def build_bug(bug: dict[str, str]) -> BenchCase | None:
    repo = ensure_repo(bug["project"], bug["url"])
    fetch(repo, bug["fixed"])
    fetch(repo, bug["buggy"])
    path = bug["file"]
    pr = file_diff(repo, bug["fixed"], bug["buggy"], path)  # fixed -> buggy
    if not pr.strip():
        log(f"  skip {bug['project']}-{bug['id']}: empty diff")
        return None
    changed = count_changed(pr)
    # Truth from a whitespace-insensitive diff: if the fix also re-indented lines, those
    # cosmetic lines are not where the bug is. Line numbers still refer to the buggy file.
    pr_no_ws = git(repo, "diff", "--no-color", "--no-ext-diff", "-U3", "-w",
                   bug["fixed"], bug["buggy"], "--", path)
    truth = truth_lines(pr_no_ws)
    if not truth or not MIN_CHANGED <= changed <= MAX_CHANGED:
        log(f"  skip {bug['project']}-{bug['id']}: changed={changed} truth={truth}")
        return None
    commentable = {n for f in parse_diff(pr) for n in f.commentable_lines()}
    if not set(truth) <= commentable:
        log(f"  note {bug['project']}-{bug['id']}: truth {truth} partly outside visible diff")
    parent = git(repo, "rev-parse", f"{bug['fixed']}^", check=False).strip()
    case = BenchCase(
        id=f"bug-{bug['project']}-{bug['id']}", kind="bug", project=bug["project"],
        repo_url=bug["url"], base_sha=bug["fixed"], head_sha=bug["buggy"], file=path,
        changed_lines=changed, truth_lines=truth, bugsinpy_id=int(bug["id"]),
        buggy_is_parent_of_fixed=(parent == bug["buggy"]),
    )
    write_build(case.id, {
        "pr.diff": pr,
        "head.py": git(repo, "show", f"{bug['buggy']}:{path}"),
        "fix.diff": file_diff(repo, bug["buggy"], bug["fixed"], path),
        "message.txt": git(repo, "log", "-1", "--format=%B", bug["fixed"]),
    })
    return case


# ---------------------------------------------------------------- clean cases


def build_clean(bug_case: BenchCase, used: set[str], rng: random.Random) -> BenchCase | None:
    """A normal commit from the ~300 commits before the bug, passing every filter."""
    repo = REPOS / bug_case.project
    window = git(repo, "rev-list", "--no-merges", f"-n{HISTORY_DEPTH - 1}",
                 bug_case.head_sha).split()
    # The last few commits sit at the shallow boundary (parent not fetched): skip them.
    candidates = window[: max(0, len(window) - 5)]
    rng.shuffle(candidates)
    for sha in candidates:
        if sha in used or sha in (bug_case.base_sha, bug_case.head_sha):
            continue
        names = git(repo, "diff-tree", "--no-commit-id", "-r", "--name-only", sha,
                    check=False).split()
        src = [n for n in names if n.endswith(".py")]
        if len(src) != 1 or not is_source_py(src[0]) or src[0] == bug_case.file:
            continue
        message = git(repo, "log", "-1", "--format=%B", sha)
        if looks_like_fix(message):
            continue
        path = src[0]
        pr = file_diff(repo, f"{sha}^", sha, path)
        changed = count_changed(pr)
        if not MIN_CHANGED <= changed <= MAX_CHANGED:
            continue
        if "new file mode" in pr or "deleted file mode" in pr:
            continue
        if looks_like_release(message, pr):
            continue
        before = git(repo, "show", f"{sha}^:{path}", check=False)
        after = git(repo, "show", f"{sha}:{path}", check=False)
        if code_changed(before, after) is not True:  # False = cosmetic; None = unparsable
            continue
        later = git(repo, "log", "--format=%s", "--reverse", f"{sha}..{bug_case.head_sha}",
                    "--", path).splitlines()[:LATER_FIX_WINDOW]
        if any(looks_like_fix(m) for m in later):
            continue
        case = BenchCase(
            id=f"clean-{bug_case.project}-{sha[:10]}", kind="clean",
            project=bug_case.project, repo_url=bug_case.repo_url,
            base_sha=git(repo, "rev-parse", f"{sha}^").strip(), head_sha=sha, file=path,
            changed_lines=changed, truth_lines=[], paired_bug=bug_case.id,
        )
        write_build(case.id, {"pr.diff": pr, "head.py": git(repo, "show", f"{sha}:{path}"),
                              "message.txt": message})
        used.add(sha)
        return case
    log(f"  no clean partner found for {bug_case.id}")
    return None


# ---------------------------------------------------------------- main


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bugs", type=int, default=40)
    args = ap.parse_args()
    rng = random.Random(SEED)

    queues = pick_round_robin(eligible_bugs(), rng)
    log(f"eligible projects: {len(queues)}, bugs: {sum(len(q) for q in queues)}")

    bugs: list[BenchCase] = []
    taken = {i: 0 for i in range(len(queues))}
    while len(bugs) < args.bugs and any(queues):
        for i, q in enumerate(queues):
            if len(bugs) >= args.bugs:
                break
            while q and taken[i] < PER_PROJECT_MAX:
                bug = q.pop(0)
                log(f"bug {bug['project']}-{bug['id']}")
                try:
                    case = build_bug(bug)
                except GitError as e:
                    log(f"  skip: {e}")
                    case = None
                if case:
                    bugs.append(case)
                    taken[i] += 1
                    break
            else:
                q.clear()  # project exhausted or at its cap

    cleans: list[BenchCase] = []
    used: set[str] = set()
    for b in bugs:
        log(f"clean partner for {b.id}")
        try:
            c = build_clean(b, used, rng)
        except GitError as e:
            log(f"  skip: {e}")
            c = None
        if c:
            cleans.append(c)

    out = DATA / "cases.jsonl"
    with out.open("w", encoding="utf-8", newline="\n") as fh:
        for case in bugs + cleans:
            fh.write(case.model_dump_json() + "\n")
    print(json.dumps({"bugs": len(bugs), "clean": len(cleans), "out": str(out)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

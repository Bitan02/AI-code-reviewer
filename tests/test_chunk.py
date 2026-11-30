from reviewbot.diff.chunk import plan_review
from reviewbot.diff.parse import parse_diff
from reviewbot.diff.render import render_unit


def _file_diff(name: str, n_added: int, start: int = 1) -> str:
    body = "".join(f"+value_{i} = compute_something({i})  # padding padding\n"
                   for i in range(n_added))
    return (f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n"
            f"@@ -{start},0 +{start},{n_added} @@\n{body}")


def _all_added(files) -> set[tuple[str, int]]:  # type: ignore[no-untyped-def]
    return {(f.path, ln.new_line) for f in files for h in f.hunks for ln in h.lines
            if ln.kind == "add"}


def _covered(plan) -> set[tuple[str, int]]:  # type: ignore[no-untyped-def]
    return {(i.file_path, ln.new_line) for u in plan.units for i in u.items
            for h in i.hunks for ln in h.lines if ln.kind == "add"}


def test_small_files_are_packed_together() -> None:
    files = parse_diff(_file_diff("a.py", 3) + _file_diff("b.py", 3))
    plan = plan_review(files, unit_token_budget=3000)
    assert len(plan.units) == 1
    assert plan.units[0].files == ["a.py", "b.py"]


def test_huge_hunk_is_split_and_nothing_is_lost() -> None:
    files = parse_diff(_file_diff("big.py", 2000))
    plan = plan_review(files, unit_token_budget=1500)
    assert len(plan.units) > 5
    assert _covered(plan) == _all_added(files)  # every added line is reviewed somewhere
    parts = [i for u in plan.units for i in u.items]
    assert all(i.parts == len(parts) for i in parts)
    assert [i.part for i in parts] == list(range(1, len(parts) + 1))


def test_split_windows_overlap() -> None:
    files = parse_diff(_file_diff("big.py", 400))
    plan = plan_review(files, unit_token_budget=1000)
    windows = [[ln.new_line for h in i.hunks for ln in h.lines]
               for u in plan.units for i in u.items]
    assert len(windows) > 1
    for a, b in zip(windows, windows[1:], strict=False):
        assert set(a) & set(b), "neighbouring windows should share a few lines"


def test_skipped_files_are_reported() -> None:
    diff = (
        "diff --git a/img.png b/img.png\nBinary files a/img.png and b/img.png differ\n"
        "diff --git a/gone.py b/gone.py\ndeleted file mode 100644\n--- a/gone.py\n"
        "+++ /dev/null\n@@ -1,1 +0,0 @@\n-x = 1\n"
    )
    plan = plan_review(parse_diff(diff))
    assert plan.units == []
    assert {s.path: s.reason for s in plan.skipped} == {
        "img.png": "binary file", "gone.py": "file deleted"}


def test_context_lines_from_source_are_marked() -> None:
    files = parse_diff(_file_diff("a.py", 2, start=10))
    source_lines = [f"line {i}" for i in range(1, 30)]
    plan = plan_review(files, source=lambda p: source_lines, context_lines=3)
    item = plan.units[0].items[0]
    assert [ln.new_line for ln in item.context_before] == [7, 8, 9]
    assert [ln.new_line for ln in item.context_after] == [12, 13, 14]
    text = render_unit(plan.units[0])
    assert "     7 ~ line 7" in text
    assert "    10 + value_0" in text

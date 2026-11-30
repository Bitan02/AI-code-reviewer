from reviewbot.bench.dataset import (
    count_changed,
    has_code_change,
    is_source_py,
    looks_like_fix,
    truth_lines,
)


def pr(hunk: str, header: str = "@@ -10,6 +10,6 @@") -> str:
    return f"diff --git a/m.py b/m.py\n--- a/m.py\n+++ b/m.py\n{header}\n{hunk}"


def test_replaced_lines_are_the_truth() -> None:
    # The fix changed "x > 0" to "x >= 0"; the bug-introducing PR does the reverse.
    diff = pr(" a = 1\n b = 2\n-if x >= 0:\n+if x > 0:\n c = 3\n d = 4\n")
    assert truth_lines(diff) == [12]


def test_removed_check_anchors_on_surrounding_lines() -> None:
    # The fix ADDED a None check; the bug-introducing PR deletes it.
    diff = pr(" def f(x):\n-    if x is None:\n-        return 0\n     return x + 1\n",
              "@@ -10,4 +10,2 @@")
    assert truth_lines(diff) == [10, 11]


def test_multiple_blocks() -> None:
    diff = pr(" a\n-b\n+B\n c\n d\n-e\n f\n", "@@ -1,6 +1,5 @@")
    assert truth_lines(diff) == [2, 4, 5]


def test_filters() -> None:
    assert is_source_py("pandas/core/frame.py")
    assert not is_source_py("pandas/tests/frame/test_api.py")
    assert not is_source_py("tests/test_black.py")
    assert not is_source_py("docs/conf.txt")
    assert looks_like_fix("BUG: fix groupby with NaN (#123)")
    assert looks_like_fix("Revert 'speedup'")
    assert not looks_like_fix("Add support for Python 3.9")
    assert not looks_like_fix("DOC: prefix-free naming")  # 'prefix' is not 'fix'


def test_comment_only_change_is_not_code() -> None:
    assert not has_code_change(pr(" a = 1\n-# old\n+# new\n"))
    assert has_code_change(pr(" a = 1\n-b = 2\n+b = 3\n"))
    assert count_changed(pr(" a = 1\n-b = 2\n+b = 3\n")) == 2

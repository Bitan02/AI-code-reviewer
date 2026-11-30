from reviewbot.bench.dataset import (
    code_changed,
    count_changed,
    has_code_change,
    is_source_py,
    looks_like_fix,
    looks_like_release,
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


# ---- regressions from the first human sample check (2026-12-01) ----

def test_docstring_only_change_is_not_code() -> None:
    # tornado c702cf56b3 added ".. deprecated::" notes inside docstrings only.
    before = 'def stop(self):\n    """Stop the loop."""\n    return 1\n'
    after = ('def stop(self):\n    """Stop the loop.\n\n    .. deprecated:: 5.1\n    """\n'
             '    return 1\n')
    assert code_changed(before, after) is False


def test_comment_and_formatting_only_is_not_code() -> None:
    assert code_changed("x = f(1,2)\n", "x = f(1, 2)  # tidy\n") is False


def test_real_change_is_code() -> None:
    assert code_changed("x = f(1)\n", "x = f(2)\n") is True


def test_unparsable_source_is_rejected() -> None:
    assert code_changed("print 'py2'\n", "print 'py2!'\n") is None  # Python 2 syntax


def test_version_bump_is_release() -> None:
    # fastapi 203e10596f / 4473e6a096: only __version__ changed.
    diff = pr(' """doc"""\n-__version__ = "0.37.0"\n+__version__ = "0.38.0"\n')
    assert looks_like_release("Some message", diff)
    assert looks_like_release(":bookmark: Release 0.6.1: GraphQL", pr(" a\n-b = 1\n+b = 2\n"))
    assert not looks_like_release("Add OpenBSD to NIX list", pr(" a\n-b = 1\n+b = 2\n"))


def test_hidden_fix_wording() -> None:
    # luigi 5a2e0d7b2c: "so it won't break when there is space in self.task_id"
    assert looks_like_fix("add double quote on mapred.job.name\n\nso it won't break when ...")
    assert looks_like_fix("Handle empty input")
    assert looks_like_fix("Make X work properly")
    assert looks_like_fix("Something\n\ncloses #638")
    assert not looks_like_fix("Add OpenBSD to the list of NIX systems")

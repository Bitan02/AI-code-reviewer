from pathlib import Path

from reviewbot.diff.parse import normalize_path, parse_diff

EXAMPLE = Path(__file__).parents[1] / "examples" / "search_users.diff"

MULTI = """\
diff --git a/a.py b/a.py
index 111..222 100644
--- a/a.py
+++ b/a.py
@@ -1,3 +1,3 @@ def f():
 x = 1
-y = 2
+y = 3
 z = 4
@@ -10,2 +10,3 @@
 p = 1
+q = 2
 r = 3
diff --git a/new.py b/new.py
new file mode 100644
--- /dev/null
+++ b/new.py
@@ -0,0 +1,2 @@
+print("hi")
+print("there")
\\ No newline at end of file
diff --git a/gone.py b/gone.py
deleted file mode 100644
--- a/gone.py
+++ /dev/null
@@ -1,1 +0,0 @@
-old = True
diff --git a/img.png b/img.png
Binary files a/img.png and b/img.png differ
diff --git a/old_name.py b/new_name.py
similarity index 100%
rename from old_name.py
rename to new_name.py
"""


def test_line_numbers_match_new_file() -> None:
    [f] = parse_diff(EXAMPLE.read_text())
    assert f.path == "app/users.py"
    assert f.status == "modified"
    added = {ln.new_line: ln.content for h in f.hunks for ln in h.lines if ln.kind == "add"}
    # Line 22 of the new file is the f-string SQL query.
    assert "LIKE '%{name}%'" in added[22]
    assert added[25].strip() == "except:"
    assert min(added) == 17 and max(added) == 33


def test_multi_file_statuses() -> None:
    files = {f.path: f for f in parse_diff(MULTI)}
    assert files["a.py"].status == "modified"
    assert files["new.py"].status == "added"
    assert files["gone.py"].status == "deleted"
    assert files["img.png"].is_binary
    assert files["new_name.py"].status == "renamed"
    assert files["new_name.py"].hunks == []


def test_hunk_numbering_and_removed_lines() -> None:
    a = parse_diff(MULTI)[0]
    h1, h2 = a.hunks
    assert h1.section == "def f():"
    removed = [ln for ln in h1.lines if ln.kind == "del"]
    assert removed[0].old_line == 2 and removed[0].new_line is None
    assert [ln.new_line for ln in h2.lines] == [10, 11, 12]
    assert a.commentable_lines() == {1, 2, 3, 10, 11, 12}


def test_no_newline_marker_is_ignored() -> None:
    new = next(f for f in parse_diff(MULTI) if f.path == "new.py")
    assert [ln.content for ln in new.hunks[0].lines] == ['print("hi")', 'print("there")']


def test_removed_line_that_looks_like_a_header() -> None:
    # A removed line whose content starts with "-- " shows up as "--- ..." in the diff.
    diff = (
        "diff --git a/q.sql b/q.sql\n--- a/q.sql\n+++ b/q.sql\n"
        "@@ -1,2 +1,1 @@\n--- a comment\n SELECT 1;\n"
    )
    [f] = parse_diff(diff)
    assert f.hunks[0].lines[0].kind == "del"
    assert f.hunks[0].lines[0].content == "-- a comment"


def test_normalize_path() -> None:
    assert normalize_path("b/src/x.py") == "src/x.py"
    assert normalize_path("./src/x.py") == "src/x.py"
    assert normalize_path("`src\\x.py`") == "src/x.py"

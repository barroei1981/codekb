"""Reading which files and lines a unified diff changes."""

import pytest

from src.service.unified_diff import DiffError, parse

TWO_FILES = """diff --git a/app/orders.py b/app/orders.py
index 111..222 100644
--- a/app/orders.py
+++ b/app/orders.py
@@ -1,4 +1,5 @@
 def load():
-    return 1
+    value = 2
+    return value

 def save():
diff --git a/app/users.py b/app/users.py
--- a/app/users.py
+++ b/app/users.py
@@ -10,3 +10,3 @@ def keep():
     first
-    old
+    new
     last
"""


def test_two_files_ranges():
    orders, users = parse(TWO_FILES)

    assert (orders.path, orders.old_path, orders.deleted) == ("app/orders.py", None, False)
    assert orders.added_or_changed_lines == [(2, 3)]
    assert [block.old_lines for block in orders.blocks] == [(2, 2)]
    assert users.added_or_changed_lines == [(11, 11)]


def test_new_file():
    (created,) = parse(
        "diff --git a/n.py b/n.py\nnew file mode 100644\n--- /dev/null\n+++ b/n.py\n"
        "@@ -0,0 +1,2 @@\n+a = 1\n+b = 2\n"
    )

    assert (created.path, created.deleted) == ("n.py", False)
    assert created.added_or_changed_lines == [(1, 2)]
    assert [block.old_lines for block in created.blocks] == [None]


def test_deleted_file():
    (removed,) = parse(
        "diff --git a/gone.py b/gone.py\ndeleted file mode 100644\n--- a/gone.py\n+++ /dev/null\n"
        "@@ -1 +0,0 @@\n-a = 1\n"
    )

    assert (removed.path, removed.deleted) == ("gone.py", True)


def test_rename_uses_old_path():
    (renamed,) = parse(
        "diff --git a/old.py b/new.py\nsimilarity index 100%\nrename from old.py\nrename to new.py\n"
    )

    assert (renamed.path, renamed.old_path, renamed.blocks) == ("new.py", "old.py", [])


def test_no_newline_marker():
    (changed,) = parse(
        "--- a/x.py\t2026-01-01 00:00:00\n+++ b/x.py\t2026-01-02 00:00:00\n@@ -1 +1 @@\n"
        "-a\n\\ No newline at end of file\n+b\n\\ No newline at end of file\n"
    )

    assert (changed.path, changed.added_or_changed_lines) == ("x.py", [(1, 1)])


def test_a_removal_alone_is_kept_with_the_place_it_was_removed_from():
    (changed,) = parse("--- a/x.py\n+++ b/x.py\n@@ -1,3 +1,2 @@\n a\n-b\n c\n")

    (block,) = changed.blocks
    assert (block.old_lines, block.new_lines) == ((2, 2), (2, 2))
    assert changed.added_or_changed_lines == []


def test_removed_line_that_looks_like_a_file_header_is_a_removal():
    (changed,) = parse("--- a/q.sql\n+++ b/q.sql\n@@ -1,2 +1,1 @@\n--- comment\n kept\n")

    assert [block.old_lines for block in changed.blocks] == [(1, 1)]


def test_quoted_path_is_decoded():
    (changed,) = parse(
        '--- "a/caf\\303\\251.py"\n+++ "b/caf\\303\\251.py"\n@@ -1 +1 @@\n-a\n+b\n'
    )

    assert changed.path == "café.py"


@pytest.mark.parametrize(
    "text",
    ["this is not a diff\n", "--- a/x.py\n+++ b/x.py\n@@ -1,5 +1,5 @@\n a\n"],
    ids=["no_file_in_it", "cut_short"],
)
def test_a_diff_that_cannot_be_read_is_refused(text):
    with pytest.raises(DiffError):
        parse(text)

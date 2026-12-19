from twinge.diffparse import apply_hunk_text, changed_lines, is_test_path, parse_unified_diff

SAMPLE = """diff --git a/src/calc.py b/src/calc.py
index 1111111..2222222 100644
--- a/src/calc.py
+++ b/src/calc.py
@@ -1,5 +1,6 @@
 def add(a, b):
-    return a - b
+    # fixed the sign
+    return a + b

 def sub(a, b):
     return a - b
diff --git a/tests/test_calc.py b/tests/test_calc.py
new file mode 100644
index 0000000..3333333
--- /dev/null
+++ b/tests/test_calc.py
@@ -0,0 +1,4 @@
+from src.calc import add
+
+def test_add():
+    assert add(2, 3) == 5
"""


# A blank context line in a unified diff is a single space; editors strip it
# from the literal above, so restore it explicitly.
SAMPLE = SAMPLE.replace("\n\n def sub(a, b):", "\n \n def sub(a, b):")


def test_parses_two_files_with_hunks():
    files = parse_unified_diff(SAMPLE)
    assert [f.path for f in files] == ["src/calc.py", "tests/test_calc.py"]
    src, test = files
    assert not src.is_new and src.is_source and not src.is_test
    assert test.is_new and test.is_test and not test.is_source
    assert len(src.hunks) == 1
    assert src.hunks[0].old_start == 1 and src.hunks[0].new_len == 6


def test_changed_lines_are_new_side_numbers():
    src = parse_unified_diff(SAMPLE)[0]
    # old: 1 def add, 2 return a-b, 3 blank, 4 def sub, 5 return
    # new: 1 def add, 2 comment, 3 return a+b, 4 blank, 5 def sub, 6 return
    assert changed_lines(src) == {2, 3}


def test_apply_hunk_text_reconstructs_new_file():
    original = "def add(a, b):\n    return a - b\n\ndef sub(a, b):\n    return a - b\n"
    src = parse_unified_diff(SAMPLE)[0]
    rebuilt = apply_hunk_text(original, src)
    lines = rebuilt.splitlines()
    assert lines == ["def add(a, b):", "    # fixed the sign", "    return a + b", "", "def sub(a, b):", "    return a - b"]
    assert "# fixed the sign" in rebuilt


def test_apply_hunk_text_rejects_mismatch():
    src = parse_unified_diff(SAMPLE)[0]
    try:
        apply_hunk_text("something else entirely\n", src)
        raise AssertionError("expected ValueError")
    except ValueError:
        pass


def test_deleted_file_marked_deleted():
    diff = "diff --git a/gone.py b/gone.py\ndeleted file mode 100644\n--- a/gone.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x = 1\n"
    (f,) = parse_unified_diff(diff)
    assert f.is_deleted and f.path == "gone.py"


def test_rename_without_hunks_is_listed():
    diff = "diff --git a/old_name.py b/new_name.py\nsimilarity index 100%\nrename from old_name.py\nrename to new_name.py\n"
    (f,) = parse_unified_diff(diff)
    assert f.is_renamed and f.path == "new_name.py" and f.old_path == "old_name.py"


def test_is_test_path():
    assert is_test_path("tests/test_a.py")
    assert is_test_path("pkg/tests/helpers.py")
    assert is_test_path("src/foo_test.py")
    assert is_test_path("conftest.py")
    assert not is_test_path("src/calculator.py")
    assert not is_test_path("testing_utils.py")

from twinge.tests_ast import collect_test_functions, new_or_modified_tests

OLD = '''
import pytest

def test_add():
    assert add(1, 2) == 3

def test_unchanged():
    assert True

class TestCalc:
    def test_mul(self):
        assert mul(2, 3) == 6

    def helper(self):
        pass
'''

NEW = '''
import pytest

def test_add():
    assert add(1, 2) == 3
    assert add(-1, 1) == 0

def test_unchanged():
    assert True

def test_sub_new():
    assert sub(5, 2) == 3

class TestCalc:
    def test_mul(self):
        assert mul(2, 3) == 6

    def helper(self):
        pass
'''


def test_collect_test_functions_finds_module_and_class_tests():
    funcs = collect_test_functions(NEW)
    assert set(funcs) == {"test_add", "test_unchanged", "test_sub_new", "TestCalc::test_mul"}
    assert funcs["test_sub_new"].lineno == 11


def test_delta_reports_added_and_modified_only():
    deltas = new_or_modified_tests(OLD, NEW, "tests/test_calc.py")
    by = {d.node_suffix: d for d in deltas}
    assert set(by) == {"test_add", "test_sub_new"}
    assert by["test_add"].status == "modified"
    assert by["test_sub_new"].status == "added"
    assert by["test_sub_new"].nodeid == "tests/test_calc.py::test_sub_new"


def test_new_file_means_every_test_is_added():
    deltas = new_or_modified_tests(None, NEW, "tests/test_new.py")
    assert {d.node_suffix for d in deltas} == {"test_add", "test_unchanged", "test_sub_new", "TestCalc::test_mul"}


def test_syntax_error_is_tolerated():
    assert new_or_modified_tests(OLD, "def broken(:\n", "tests/test_x.py") == []

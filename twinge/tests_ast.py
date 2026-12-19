"""Find the test functions a pull request adds or modifies, using the AST."""

from __future__ import annotations

import ast
from dataclasses import dataclass


@dataclass
class TestFunc:
    node_suffix: str  # pytest node id suffix: "test_x" or "TestClass::test_x"
    lineno: int
    end_lineno: int
    source: str  # ast.dump without line numbers, for change detection


@dataclass
class TestDelta:
    node_suffix: str
    file: str
    status: str  # added | modified
    lineno: int

    @property
    def nodeid(self) -> str:
        return f"{self.file}::{self.node_suffix}"


def _func_dump(node: ast.AST) -> str:
    return ast.dump(node, annotate_fields=True, include_attributes=False)


def collect_test_functions(src: str) -> dict[str, TestFunc]:
    """Return test functions in a module keyed by pytest node suffix."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return {}
    out: dict[str, TestFunc] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            out[node.name] = TestFunc(
                node_suffix=node.name,
                lineno=node.lineno,
                end_lineno=node.end_lineno or node.lineno,
                source=_func_dump(node),
            )
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and sub.name.startswith("test"):
                    suffix = f"{node.name}::{sub.name}"
                    out[suffix] = TestFunc(
                        node_suffix=suffix,
                        lineno=sub.lineno,
                        end_lineno=sub.end_lineno or sub.lineno,
                        source=_func_dump(sub),
                    )
    return out


def new_or_modified_tests(old_src: str | None, new_src: str, file: str) -> list[TestDelta]:
    """Tests present in ``new_src`` that are absent from, or differ in, ``old_src``."""
    new_funcs = collect_test_functions(new_src)
    old_funcs = collect_test_functions(old_src) if old_src is not None else {}
    deltas: list[TestDelta] = []
    for suffix, fn in new_funcs.items():
        old = old_funcs.get(suffix)
        if old is None:
            deltas.append(TestDelta(suffix, file, "added", fn.lineno))
        elif old.source != fn.source:
            deltas.append(TestDelta(suffix, file, "modified", fn.lineno))
    return deltas


def test_function_source(src: str, suffix: str) -> tuple[int, int, str] | None:
    """Return (start, end, source_text) for a test function in ``src``."""
    lines = src.splitlines()
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return None
    parts = suffix.split("::")
    for node in tree.body:
        if len(parts) == 1 and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == parts[0]:
            return node.lineno, node.end_lineno or node.lineno, "\n".join(lines[node.lineno - 1 : node.end_lineno or node.lineno])
        if len(parts) == 2 and isinstance(node, ast.ClassDef) and node.name == parts[0]:
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and sub.name == parts[1]:
                    return sub.lineno, sub.end_lineno or sub.lineno, "\n".join(lines[sub.lineno - 1 : sub.end_lineno or sub.lineno])
    return None


def decorators_of(src: str, suffix: str) -> list[str]:
    """Decorator source lines of a test function (e.g. pytest.mark.parametrize)."""
    lines = src.splitlines()
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    parts = suffix.split("::")
    targets: list[ast.AST] = []
    for node in tree.body:
        if len(parts) == 1 and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == parts[0]:
            targets = list(node.decorator_list)
        elif len(parts) == 2 and isinstance(node, ast.ClassDef) and node.name == parts[0]:
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and sub.name == parts[1]:
                    targets = list(sub.decorator_list)
    out = []
    for dec in targets:
        seg = ast.get_source_segment(src, dec)
        if seg:
            out.append(seg if seg.startswith("@") else "@" + seg)
    return out

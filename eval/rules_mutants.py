"""Rule-based mutants for held-out evaluation.

These mutants come from fixed operator rules on the changed functions, not
from a language model, so a test that kills them proves something independent
of the model that wrote the test.
"""

from __future__ import annotations

import ast
import copy
import random
from dataclasses import dataclass

CMP_SWAPS = {
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
}
BIN_SWAPS = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.FloorDiv, ast.FloorDiv: ast.Mult}


@dataclass
class RuleMutant:
    id: str
    file: str
    line: int
    operator: str
    function: str
    new_text: str  # full new file text with the mutant applied

    def as_dict(self) -> dict:
        return {"id": self.id, "file": self.file, "line": self.line, "operator": self.operator, "function": self.function}


def _key(node: ast.AST) -> tuple:
    return (type(node).__name__, getattr(node, "lineno", None), getattr(node, "col_offset", None))


class _Replace:
    """Replace the first node whose (type, lineno, col_offset) matches the target."""

    def __init__(self, key: tuple, make_new):
        self.key = key
        self.make_new = make_new
        self.done = False

    def visit(self, node: ast.AST) -> ast.AST:
        if not self.done and _key(node) == self.key:
            new_node = self.make_new(node)
            if new_node is not None:
                self.done = True
                return new_node
        for field, value in ast.iter_fields(node):
            if isinstance(value, list):
                for i, item in enumerate(value):
                    if isinstance(item, ast.AST):
                        value[i] = self.visit(item)
            elif isinstance(value, ast.AST):
                setattr(node, field, self.visit(value))
        return node


def _make_cmp(idx: int, new_op_cls):
    def make(node: ast.Compare):
        ops = [copy.deepcopy(o) for o in node.ops]
        ops[idx] = new_op_cls()
        return ast.Compare(left=node.left, ops=ops, comparators=node.comparators)

    return make


def _make_binop(new_op_cls):
    def make(node: ast.BinOp):
        return ast.BinOp(left=node.left, op=new_op_cls(), right=node.right)

    return make


def _make_boolop(new_op_cls):
    def make(node: ast.BoolOp):
        return ast.BoolOp(op=new_op_cls(), values=node.values)

    return make


def _make_const(value):
    def make(node: ast.Constant):
        return ast.Constant(value=value)

    return make


def _indent_of(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def generate_rule_mutants(file_text: str, file: str, changed: set[int], limit: int = 8, seed: int = 7) -> list[RuleMutant]:
    """Rule mutants inside functions that overlap ``changed`` line numbers."""
    try:
        tree = ast.parse(file_text)
    except SyntaxError:
        return []
    lines = file_text.splitlines()
    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    targets: list[tuple[ast.AST, object, str]] = []
    for fn in functions:
        start, end = fn.lineno, fn.end_lineno or fn.lineno
        if not (set(range(start, end + 1)) & changed):
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Compare):
                for i, op in enumerate(node.ops):
                    if type(op) in CMP_SWAPS:
                        targets.append((node, _make_cmp(i, CMP_SWAPS[type(op)]), f"{type(op).__name__}->{CMP_SWAPS[type(op)].__name__}"))
            elif isinstance(node, ast.BinOp) and type(node.op) in BIN_SWAPS:
                targets.append((node, _make_binop(BIN_SWAPS[type(node.op)]), f"{type(node.op).__name__}->{BIN_SWAPS[type(node.op)].__name__}"))
            elif isinstance(node, ast.BoolOp):
                new_op = ast.Or if isinstance(node.op, ast.And) else ast.And
                targets.append((node, _make_boolop(new_op), f"{type(node.op).__name__}->{new_op.__name__}"))
            elif isinstance(node, ast.Constant) and isinstance(node.value, bool):
                targets.append((node, _make_const(not node.value), "bool-flip"))
            elif isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
                targets.append((node, _make_const(node.value + 1), "int+1"))
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value:
                targets.append((node, _make_const(node.value + "_x"), "str-suffix"))

    rng = random.Random(seed)
    rng.shuffle(targets)
    out: list[RuleMutant] = []
    for node, make_new, opname in targets:
        if len(out) >= limit:
            break
        fn = node
        while fn is not None and not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn = parents.get(fn)
        if fn is None:
            continue
        try:
            new_tree = copy.deepcopy(tree)
            _Replace(_key(node), make_new).visit(new_tree)
            new_fn = None
            for cand in ast.walk(new_tree):
                if isinstance(cand, (ast.FunctionDef, ast.AsyncFunctionDef)) and cand.lineno == fn.lineno and cand.name == fn.name:
                    new_fn = cand
                    break
            if new_fn is None:
                continue
            new_fn.decorator_list = []
            src = ast.unparse(new_fn)
        except Exception:  # noqa: BLE001
            continue
        start, end = fn.lineno, fn.end_lineno or fn.lineno
        indent = _indent_of(lines[start - 1]) if fn.col_offset else ""
        if indent:
            src = "\n".join((indent + ln) if ln.strip() else ln for ln in src.splitlines())
        new_lines = lines[: start - 1] + src.splitlines() + lines[end:]
        new_text = "\n".join(new_lines) + ("\n" if file_text.endswith("\n") else "")
        try:
            if ast.dump(ast.parse(new_text)) == ast.dump(tree):
                continue
        except SyntaxError:
            continue
        out.append(RuleMutant(id=f"r{len(out) + 1}", file=file, line=node.lineno, operator=opname, function=fn.name, new_text=new_text))
    return out

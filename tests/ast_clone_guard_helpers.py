"""Exact cross-file AST function clone detector for architectural ratchet tests."""

from __future__ import annotations

import ast
from collections import defaultdict
import copy
import hashlib
from pathlib import Path

EXACT_AST_CLONE_MIN_LINES = 12


def _is_overload_stub(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(
        (isinstance(dec, ast.Name) and dec.id == "overload")
        or (isinstance(dec, ast.Attribute) and dec.attr == "overload")
        for dec in node.decorator_list
    )


def _normalized_function_hash(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    fn = copy.deepcopy(node)
    if (
        fn.body
        and isinstance(fn.body[0], ast.Expr)
        and isinstance(fn.body[0].value, ast.Constant)
        and isinstance(fn.body[0].value.value, str)
    ):
        fn.body = fn.body[1:]
    if not fn.body:
        return None
    fn.name = "_FN"
    fn.decorator_list = []
    fn.returns = None
    for arg in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs:
        arg.annotation = None
    if fn.args.vararg is not None:
        fn.args.vararg.annotation = None
    if fn.args.kwarg is not None:
        fn.args.kwarg.annotation = None
    return hashlib.sha1(ast.dump(fn, include_attributes=False).encode("utf-8")).hexdigest()[:12]


def find_exact_cross_file_ast_clones(
    package_dir: Path,
    *,
    min_lines: int = EXACT_AST_CLONE_MIN_LINES,
) -> list[tuple[str, list[tuple[str, str, int, int]]]]:
    """Return groups of structurally identical functions (>= min_lines) across distinct files."""
    buckets: dict[str, list[tuple[str, str, int, int]]] = defaultdict(list)
    for path in sorted(package_dir.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        rel = path.relative_to(package_dir).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            end_lineno = getattr(node, "end_lineno", node.lineno) or node.lineno
            span = end_lineno - node.lineno + 1
            if span < min_lines or _is_overload_stub(node):
                continue
            digest = _normalized_function_hash(node)
            if digest is not None:
                buckets[digest].append((rel, node.name, node.lineno, span))
    return [
        (digest, sorted(entries))
        for digest, entries in sorted(buckets.items())
        if len({entry[0] for entry in entries}) >= 2
    ]

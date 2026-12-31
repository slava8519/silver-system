"""Architectural invariants and ratchet guards for second_brain/."""

from __future__ import annotations

import ast
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys
import tempfile
import unittest

if __package__:
    from .annotation_guard_helpers import collect_pep585_aliases, is_pep585_subscript
    from .ast_clone_guard_helpers import EXACT_AST_CLONE_MIN_LINES, find_exact_cross_file_ast_clones
else:
    from annotation_guard_helpers import collect_pep585_aliases, is_pep585_subscript
    from ast_clone_guard_helpers import EXACT_AST_CLONE_MIN_LINES, find_exact_cross_file_ast_clones


PACKAGE_DIR = Path(__file__).resolve().parents[1] / "second_brain"
BASELINE_PATH = Path(__file__).resolve().with_name("architecture_baseline.json")

DEFAULT_MAX_FILE_LINES = 650
DEFAULT_MAX_FUNCTION_LINES = 150
ATTR_CALL_BUILTINS = frozenset({"getattr", "setattr", "hasattr", "delattr"})
MAX_ROOT_PYTHON_FILES = 5
MAX_INTERFACE_FANOUT = 12
INTERFACE_ENTRYPOINTS = (
    "__main__",
    "interfaces.cli.runner",
    "interfaces.cli.subcommands",
    "mcp_server",
    "interfaces.mcp.mcp_server",
    "interfaces.web.webserver",
)
DOMAIN_PACKAGES = frozenset({
    "gateway",
    "catalog",
    "work",
    "project_records",
    "core",
    "search",
    "vault",
    "inbox",
    "people",
    "personalization",
    "projects",
    "planning",
    "okr",
    "reports",
})
ALLOWED_CORE_INTERFACE_TARGETS = frozenset({
    "core.api",
    "core.archive_reader",
    "core.citations",
    "core.evidence",
})


def is_private_symbol(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def is_interface_module(dotted: str) -> bool:
    if dotted in {"__main__", "webserver", "work_control", "web_language", "interfaces"}:
        return True
    if dotted.startswith("interfaces."):
        return True
    leaf = dotted.rsplit(".", 1)[-1]
    return leaf.startswith("mcp_") or leaf.endswith("_cli") or leaf.endswith("_web")


def _iter_python_files(package_dir: Path) -> list[Path]:
    return [
        path
        for path in sorted(package_dir.rglob("*.py"))
        if "__pycache__" not in path.parts
    ]


def _dotted_name_for_path(path: Path, package_dir: Path) -> str:
    rel = path.relative_to(package_dir)
    if rel.as_posix() == "__init__.py":
        return "__init__"
    if path.name == "__init__.py":
        return ".".join(rel.parts[:-1])
    return ".".join(rel.with_suffix("").parts)


def discover_modules(package_dir: Path = PACKAGE_DIR) -> dict[str, Path]:
    modules: dict[str, Path] = {}
    for path in _iter_python_files(package_dir):
        dotted = _dotted_name_for_path(path, package_dir)
        if dotted == "__init__":
            continue
        modules[dotted] = path
    return modules


def _resolve_import_from_base(
    caller_path: Path,
    package_dir: Path,
    node: ast.ImportFrom,
    package_name: str | None = None,
) -> str | None:
    pkg_name = package_name or package_dir.name
    if node.level == 0:
        if not node.module:
            return None
        if node.module == pkg_name:
            return ""
        prefix = pkg_name + "."
        if node.module.startswith(prefix):
            return node.module[len(prefix) :]
        return None

    rel = caller_path.relative_to(package_dir)
    caller_pkg_parts = rel.parts[:-1]
    up = node.level - 1
    if up > len(caller_pkg_parts):
        return None
    base_parts = list(caller_pkg_parts[: len(caller_pkg_parts) - up])
    if node.module:
        base_parts.extend(node.module.split("."))
    return ".".join(base_parts)


def _resolve_module_expr(
    expr: ast.AST,
    alias_to_target: dict[str, str],
    modules: dict[str, Path],
) -> str | None:
    if isinstance(expr, ast.Name):
        target = alias_to_target.get(expr.id)
        if target is not None and (target == "" or target in modules):
            return target
        return None
    if isinstance(expr, ast.Attribute):
        prefix = _resolve_module_expr(expr.value, alias_to_target, modules)
        if prefix is None:
            return None
        cand = expr.attr if prefix == "" else f"{prefix}.{expr.attr}"
        if cand in modules or any(m.startswith(cand + ".") for m in modules):
            return cand
    return None


def _analyze_module(
    caller: str,
    path: Path,
    package_dir: Path,
    modules: dict[str, Path],
) -> tuple[set[str], list[tuple[str, str, int]]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    pkg_name = package_dir.name
    edges: set[str] = set()
    alias_to_target: dict[str, str] = {}
    private_hits: list[tuple[str, str, int]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod_name = alias.name
                target: str | None = None
                if mod_name == pkg_name:
                    target = ""
                elif mod_name.startswith(pkg_name + "."):
                    target = mod_name[len(pkg_name) + 1 :]
                if target is None:
                    continue
                if target and target in modules and target != caller:
                    edges.add(target)
                if alias.asname:
                    alias_to_target[alias.asname] = target
                else:
                    alias_to_target[pkg_name] = ""
        elif isinstance(node, ast.ImportFrom):
            base = _resolve_import_from_base(path, package_dir, node, pkg_name)
            if base is None:
                continue
            for alias in node.names:
                if alias.name == "*":
                    if base and base in modules and base != caller:
                        edges.add(base)
                    continue
                cand = alias.name if base == "" else f"{base}.{alias.name}"
                if cand in modules:
                    if cand != caller:
                        edges.add(cand)
                    local_name = alias.asname or alias.name
                    alias_to_target[local_name] = cand
                    if is_private_symbol(alias.name):
                        parent_mod = base if base in modules else "__init__"
                        if parent_mod != caller:
                            private_hits.append((parent_mod, alias.name, node.lineno))
                elif base and base in modules:
                    if base != caller:
                        edges.add(base)
                    if is_private_symbol(alias.name) and base != caller:
                        private_hits.append((base, alias.name, node.lineno))
                elif base == "" and is_private_symbol(alias.name) and caller != "__init__":
                    private_hits.append(("__init__", alias.name, node.lineno))

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            if not is_private_symbol(node.attr):
                continue
            target_mod = _resolve_module_expr(node.value, alias_to_target, modules)
            if target_mod and target_mod in modules and target_mod != caller:
                private_hits.append((target_mod, node.attr, node.lineno))
        elif isinstance(node, ast.Call):
            if (
                isinstance(node.func, ast.Name)
                and node.func.id in ATTR_CALL_BUILTINS
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)
                and is_private_symbol(node.args[1].value)
            ):
                target_mod = _resolve_module_expr(node.args[0], alias_to_target, modules)
                if target_mod and target_mod in modules and target_mod != caller:
                    private_hits.append((target_mod, node.args[1].value, node.lineno))

    return edges, private_hits


def _module_import_graph(package_dir: Path = PACKAGE_DIR) -> tuple[dict[str, Path], dict[str, set[str]]]:
    modules = discover_modules(package_dir)
    edges: dict[str, set[str]] = defaultdict(set)
    for mod, path in modules.items():
        mod_edges, _ = _analyze_module(mod, path, package_dir, modules)
        if mod_edges:
            edges[mod] = mod_edges
    return modules, edges


def _tarjan_sccs(nodes, graph) -> list[list[str]]:
    index = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    sccs: list[list[str]] = []

    def strongconnect(node: str) -> None:
        nonlocal index
        indices[node] = lowlink[node] = index
        index += 1
        stack.append(node)
        on_stack.add(node)
        for target in sorted(graph.get(node, ())):
            if target not in indices:
                strongconnect(target)
                lowlink[node] = min(lowlink[node], lowlink[target])
            elif target in on_stack:
                lowlink[node] = min(lowlink[node], indices[target])
        if lowlink[node] == indices[node]:
            component: list[str] = []
            while True:
                member = stack.pop()
                on_stack.remove(member)
                component.append(member)
                if member == node:
                    break
            if len(component) > 1:
                sccs.append(sorted(component))

    for node in sorted(nodes):
        if node not in indices:
            strongconnect(node)
    return sccs


def find_circular_imports(package_dir: Path = PACKAGE_DIR) -> list[list[str]]:
    modules, edges = _module_import_graph(package_dir)
    return _tarjan_sccs(modules.keys(), edges)


def find_reverse_layer_imports(package_dir: Path = PACKAGE_DIR) -> list[tuple[str, str]]:
    modules, edges = _module_import_graph(package_dir)
    violations: list[tuple[str, str]] = []
    for caller in sorted(modules):
        if is_interface_module(caller):
            continue
        for target in sorted(edges.get(caller, ())):
            if is_interface_module(target):
                violations.append((caller, target))
    return violations


def find_root_python_files(package_dir: Path = PACKAGE_DIR) -> list[str]:
    return sorted(
        path.name
        for path in package_dir.glob("*.py")
        if "__pycache__" not in path.parts
    )


def missing_future_annotations(tree: ast.Module) -> int | None:
    """Find the first PEP 585 generic or PEP 604 union in an unpostponed annotation."""
    if any(isinstance(node, ast.ImportFrom) and node.module == "__future__"
           and any(alias.name == "annotations" for alias in node.names) for node in tree.body):
        return None
    mod_aliases, sym_aliases = collect_pep585_aliases(tree)
    for node in ast.walk(tree):
        if isinstance(node, (ast.arg, ast.AnnAssign)):
            annotation = node.annotation
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            annotation = node.returns
        else:
            continue
        if annotation is None:
            continue
        for expr in ast.walk(annotation):
            if (isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitOr)) or (
                isinstance(expr, ast.Subscript) and is_pep585_subscript(expr, mod_aliases, sym_aliases)
            ):
                return expr.lineno
    return None


def find_interface_fanout_violations(
    package_dir: Path = PACKAGE_DIR,
    *,
    entrypoints: tuple[str, ...] = INTERFACE_ENTRYPOINTS,
    max_fanout: int = MAX_INTERFACE_FANOUT,
) -> list[tuple[str, int, list[str]]]:
    modules, edges = _module_import_graph(package_dir)
    violations: list[tuple[str, int, list[str]]] = []
    for mod in entrypoints:
        if mod not in modules:
            violations.append((mod, -1, []))
            continue
        direct = sorted(edges.get(mod, set()))
        facades = [target for target in direct if target.split(".", 1)[0] in DOMAIN_PACKAGES]
        if len(direct) > max_fanout or len(facades) > max_fanout:
            violations.append((mod, len(direct), direct))
    return violations


def find_interface_non_facade_imports(package_dir: Path = PACKAGE_DIR) -> list[tuple[str, str]]:
    modules, edges = _module_import_graph(package_dir)
    violations: list[tuple[str, str]] = []
    for caller in sorted(modules):
        if not is_interface_module(caller):
            continue
        for target in sorted(edges.get(caller, ())):
            if is_interface_module(target):
                continue
            domain = target.split(".", 1)[0]
            if domain not in DOMAIN_PACKAGES:
                continue
            if domain == "core":
                if target not in ALLOWED_CORE_INTERFACE_TARGETS:
                    violations.append((caller, target))
            elif target != f"{domain}.api":
                violations.append((caller, target))
    return violations


def scan_private_accesses(
    package_dir: Path = PACKAGE_DIR,
) -> tuple[Counter[tuple[str, str, str]], dict[tuple[str, str, str], list[int]]]:
    modules = discover_modules(package_dir)
    counts: Counter[tuple[str, str, str]] = Counter()
    locations: dict[tuple[str, str, str], list[int]] = defaultdict(list)

    for path in _iter_python_files(package_dir):
        caller = _dotted_name_for_path(path, package_dir)
        _, hits = _analyze_module(caller, path, package_dir, modules)
        for target, sym, lineno in hits:
            key = (caller, target, sym)
            counts[key] += 1
            locations[key].append(lineno)

    return counts, locations


def find_private_access_violations(
    package_dir: Path,
    baseline: dict,
) -> list[tuple[str, str, str, int, int, list[int]]]:
    baseline_private = baseline.get("private_accesses", {})
    counts, locations = scan_private_accesses(package_dir)
    violations: list[tuple[str, str, str, int, int, list[int]]] = []
    for (caller, target, sym), actual in sorted(counts.items()):
        allowed = int(baseline_private.get(caller, {}).get(target, {}).get(sym, 0))
        if actual > allowed:
            violations.append((caller, target, sym, actual, allowed, sorted(locations[(caller, target, sym)])))
    return violations


class _FunctionCollector(ast.NodeVisitor):
    def __init__(self) -> None:
        self.scope: list[str] = []
        self.functions: list[tuple[str, int, int]] = []

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_func(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_func(node)

    def _visit_func(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.scope.append(node.name)
        qualname = ".".join(self.scope)
        end_lineno = node.end_lineno if node.end_lineno is not None else node.lineno
        self.functions.append((qualname, node.lineno, end_lineno - node.lineno + 1))
        self.generic_visit(node)
        self.scope.pop()


def _scan_sizes(
    package_dir: Path,
) -> tuple[dict[str, int], list[tuple[str, str, int, int]]]:
    file_sizes: dict[str, int] = {}
    function_entries: list[tuple[str, str, int, int]] = []

    for path in _iter_python_files(package_dir):
        rel_path = path.relative_to(package_dir).as_posix()
        source = path.read_text(encoding="utf-8")
        file_sizes[rel_path] = len(source.splitlines())
        tree = ast.parse(source, str(path))
        collector = _FunctionCollector()
        collector.visit(tree)
        for qualname, lineno, line_count in collector.functions:
            function_entries.append((rel_path, qualname, lineno, line_count))

    return file_sizes, function_entries


def find_size_violations(
    package_dir: Path,
    baseline: dict,
) -> tuple[list[tuple[str, int, int]], list[tuple[str, int, int, int]]]:
    max_file_lines = int(baseline.get("max_file_lines", DEFAULT_MAX_FILE_LINES))
    max_function_lines = int(baseline.get("max_function_lines", DEFAULT_MAX_FUNCTION_LINES))
    oversized_files = baseline.get("oversized_files", {})
    oversized_functions = baseline.get("oversized_functions", {})

    file_sizes, function_entries = _scan_sizes(package_dir)
    file_violations: list[tuple[str, int, int]] = []
    for rel_path, line_count in sorted(file_sizes.items()):
        limit = int(oversized_files.get(rel_path, max_file_lines))
        if line_count > limit:
            file_violations.append((rel_path, line_count, limit))

    func_violations: list[tuple[str, int, int, int]] = []
    for rel_path, qualname, lineno, line_count in function_entries:
        key = f"{rel_path}:{qualname}"
        limit = int(oversized_functions.get(key, max_function_lines))
        if line_count > limit:
            func_violations.append((key, lineno, line_count, limit))

    return file_violations, func_violations


def build_baseline(package_dir: Path = PACKAGE_DIR) -> dict:
    file_sizes, function_entries = _scan_sizes(package_dir)
    oversized_files = {
        rel_path: count
        for rel_path, count in sorted(file_sizes.items())
        if count > DEFAULT_MAX_FILE_LINES
    }
    oversized_functions: dict[str, int] = {}
    for rel_path, qualname, _, count in function_entries:
        if count > DEFAULT_MAX_FUNCTION_LINES:
            key = f"{rel_path}:{qualname}"
            oversized_functions[key] = max(oversized_functions.get(key, 0), count)

    counts, _ = scan_private_accesses(package_dir)
    private_accesses: dict[str, dict[str, dict[str, int]]] = {}
    for (caller, target, sym), count in sorted(counts.items()):
        private_accesses.setdefault(caller, {}).setdefault(target, {})[sym] = count

    return {
        "schema_version": 1,
        "max_file_lines": DEFAULT_MAX_FILE_LINES,
        "max_function_lines": DEFAULT_MAX_FUNCTION_LINES,
        "oversized_files": oversized_files,
        "oversized_functions": {k: oversized_functions[k] for k in sorted(oversized_functions)},
        "private_accesses": private_accesses,
    }


def _load_baseline(baseline_path: Path = BASELINE_PATH) -> dict:
    return json.loads(baseline_path.read_text(encoding="utf-8"))


class ArchitectureTests(unittest.TestCase):
    def test_domain_checks_cover_all_python_subpackages(self):
        domains = {
            path.relative_to(PACKAGE_DIR).parts[0]
            for path in _iter_python_files(PACKAGE_DIR)
            if path.parent != PACKAGE_DIR and not is_interface_module(_dotted_name_for_path(path, PACKAGE_DIR))
        }
        self.assertEqual(domains, DOMAIN_PACKAGES)

    def test_modern_annotations_are_postponed_for_python_39(self):
        missing = []
        for path in _iter_python_files(PACKAGE_DIR):
            line = missing_future_annotations(ast.parse(path.read_text(encoding="utf-8"), str(path)))
            if line is not None:
                missing.append(f"{path.relative_to(PACKAGE_DIR)}:{line}")
        self.assertFalse(missing, f"Добавьте from __future__ import annotations в {missing}")

    def test_annotation_guard_ignores_runtime_expressions_and_quoted_types(self):
        for source in ("def read(data: list[str]): pass", "async def read() -> str | None: pass",
                       "items: Mapping[str, tuple[int, ...]]"):
            self.assertEqual(missing_future_annotations(ast.parse(source)), 1)
            self.assertIsNone(missing_future_annotations(ast.parse("from __future__ import annotations\n" + source)))
        self.assertIsNone(missing_future_annotations(ast.parse(
            "data: 'list[str]' = []\nfirst = data[0]\nflags = READ | WRITE\nitem: Optional[str] = None"
        )))

    def test_zero_circular_imports_across_second_brain(self):
        sccs = find_circular_imports(PACKAGE_DIR)
        self.assertEqual(sccs, [], f"Обнаружены циклические импорты в second_brain/: {sccs}")

    def test_layer_zero_and_storage_boundaries(self):
        _, edges = _module_import_graph(PACKAGE_DIR)
        for leaf in ("core.types", "core.fs_ops", "core.primitives", "core.text_utils", "core.markdown_sections"):
            self.assertEqual(edges.get(leaf, set()), set(), f"{leaf}.py не должен импортировать модули second_brain")
        self.assertLessEqual(edges.get("core.storage", set()), {"core.fs_ops", "core.types"})
        self.assertLessEqual(edges.get("core.plan_transaction", set()), {"core.storage", "core.types"})
        self.assertLessEqual(edges.get("core.state_store", set()), {"core.storage", "core.types"})

    def test_zero_exact_cross_file_ast_clones(self):
        clones = find_exact_cross_file_ast_clones(PACKAGE_DIR)
        self.assertEqual(
            clones,
            [],
            f"Обнаружены точные кросс-файловые AST-клоны функций (>= {EXACT_AST_CLONE_MIN_LINES} строк): {clones}",
        )

    def test_ast_clone_guard_detects_clones_and_ignores_overloads(self):
        sample_fn = "\n".join([
            "def compute(items):", "    total = 0", "    for item in items:",
            "        if item > 0:", "            total += item", "        else:",
            "            total -= item", "    if total > 100:", "        return 100",
            "    if total < 0:", "        return 0", "    return total",
        ]) + "\n"
        overload_stub = (
            "from typing import overload\n@overload\ndef fetch(\n"
            + "".join(f"    p{i}: int,\n" for i in range(10))
            + ") -> int: ...\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp)
            (pkg / "a.py").write_text(sample_fn + overload_stub, encoding="utf-8")
            (pkg / "b.py").write_text(sample_fn.replace("compute", "compute_copy") + overload_stub, encoding="utf-8")
            clones = find_exact_cross_file_ast_clones(pkg)
            self.assertEqual(len(clones), 1)
            self.assertEqual({entry[0] for entry in clones[0][1]}, {"a.py", "b.py"})

    def test_no_reverse_layer_imports(self):
        violations = find_reverse_layer_imports(PACKAGE_DIR)
        self.assertEqual(
            violations,
            [],
            f"Доменные/ядровые модули не должны импортировать интерфейсы: {violations}",
        )

    def test_no_new_private_cross_module_accesses(self):
        baseline = _load_baseline(BASELINE_PATH)
        violations = find_private_access_violations(PACKAGE_DIR, baseline)
        self.assertEqual(
            violations,
            [],
            f"Обнаружены новые cross-module обращения к _-приватным символам: {violations}",
        )

    def test_file_and_function_size_ratchet(self):
        baseline = _load_baseline(BASELINE_PATH)
        file_violations, func_violations = find_size_violations(PACKAGE_DIR, baseline)
        self.assertEqual(
            file_violations,
            [],
            f"Превышен потолок строк файла (rel_path, lines, limit): {file_violations}",
        )
        self.assertEqual(
            func_violations,
            [],
            f"Превышен потолок строк функции (key, lineno, lines, limit): {func_violations}",
        )

    def test_root_python_file_count_within_ceiling(self):
        root_files = find_root_python_files(PACKAGE_DIR)
        self.assertLessEqual(
            len(root_files),
            MAX_ROOT_PYTHON_FILES,
            f"В корне second_brain/ должно быть <= {MAX_ROOT_PYTHON_FILES} .py файлов: {root_files}",
        )

    def test_interface_entrypoint_fanout_within_ceiling(self):
        violations = find_interface_fanout_violations(PACKAGE_DIR)
        self.assertEqual(
            violations,
            [],
            f"Превышен лимит fan-out интерфейсных точек входа (<= {MAX_INTERFACE_FANOUT}): {violations}",
        )

    def test_interfaces_only_import_domain_facades(self):
        violations = find_interface_non_facade_imports(PACKAGE_DIR)
        self.assertEqual(
            violations,
            [],
            f"Интерфейсы должны импортировать домены только через фасады <domain>.api: {violations}",
        )


if __name__ == "__main__":
    if "--write-baseline" in sys.argv[1:]:
        generated = build_baseline(PACKAGE_DIR)
        BASELINE_PATH.write_text(
            json.dumps(generated, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        triple_count = sum(
            len(syms)
            for targets in generated["private_accesses"].values()
            for syms in targets.values()
        )
        total_accesses = sum(
            count
            for targets in generated["private_accesses"].values()
            for syms in targets.values()
            for count in syms.values()
        )
        print(
            f"Wrote {BASELINE_PATH} "
            f"(oversized_files={len(generated['oversized_files'])}, "
            f"oversized_functions={len(generated['oversized_functions'])}, "
            f"private_access_triples={triple_count}, total_private_accesses={total_accesses})"
        )
    else:
        unittest.main()

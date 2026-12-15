"""Package contracts that remain important even when the file graph is acyclic."""

from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path
import unittest

if __package__:
    from . import test_architecture as architecture
else:
    import test_architecture as architecture


# Review new directions individually. A smaller edge count alone can hide a reversed dependency.
DEPENDENCIES = {
    "core": set(),
    "gateway": {"core"},
    "personalization": {"core"},
    "catalog": {"core"},
    "work": {"catalog", "core"},
    "people": {"catalog", "core"},
    "project_records": {"core", "people", "work"},
    "okr": {"core", "people", "work"},
    "planning": {"core", "people", "okr", "project_records", "work"},
    "inbox": {"core", "okr", "people", "planning", "project_records"},
    "projects": {"core", "inbox", "okr", "people", "planning", "project_records", "work"},
    "search": {"catalog", "core", "inbox", "people", "planning", "project_records"},
    "reports": {"core", "planning", "project_records", "search"},
    "vault": {"core", "personalization", "inbox", "okr", "people", "planning", "project_records", "projects", "reports", "search"},
}
NARROW_FACADES = {"inbox.receipts_api", "okr.readiness_api", "people.index_api", "people.visibility_api", "planning.work_api", "projects.card_api"}


def domain_graph(edges):
    dependencies = defaultdict(set)
    bypasses = []
    for source, targets in edges.items():
        domain = source.partition(".")[0]
        if domain not in DEPENDENCIES:
            continue
        for target in targets:
            package = target.partition(".")[0]
            if package == domain:
                continue
            dependencies[domain].add(package)
            # Shared writers may ask for a visibility decision, never the underlying person cards.
            if domain in {"planning", "project_records"} and package == "people" and target != "people.visibility_api":
                bypasses.append((source, target))
            elif package != "core" and target != package + ".api" and target not in NARROW_FACADES:
                bypasses.append((source, target))
    return dependencies, sorted(bypasses)


class DomainBoundaries(unittest.TestCase):
    def test_shared_writers_only_receive_the_visibility_guard(self):
        for name in ("planning.writer", "project_records.writer"):
            _, bypasses = domain_graph({name: {"people.api", "people.visibility_api", "people.index_api"}})
            self.assertEqual(bypasses, [(name, "people.api"), (name, "people.index_api")])

    def test_graph_detects_package_cycles_between_unrelated_files(self):
        edges = {"work.reader": {"okr.api"}, "okr.writer": {"work.internal"}, "core.util": {"people.api"}}
        graph, bypasses = domain_graph(edges)
        self.assertEqual(architecture._tarjan_sccs(edges, edges), [])
        self.assertEqual(architecture._tarjan_sccs(graph, graph), [["okr", "work"]])
        self.assertEqual(bypasses, [("okr.writer", "work.internal")])
        self.assertEqual(graph["core"], {"people"})

    def test_package_layers_and_adapter_imports(self):
        modules, edges = architecture._module_import_graph()
        packages = {name.split(".")[0] for name in modules if "." in name and not architecture.is_interface_module(name)}
        self.assertEqual(packages, architecture.DOMAIN_PACKAGES)
        self.assertEqual(packages, set(DEPENDENCIES))
        graph, bypasses = domain_graph(edges)
        self.assertEqual(bypasses, [])
        self.assertEqual(architecture._tarjan_sccs(packages, graph), [])
        for domain, targets in graph.items():
            self.assertLessEqual(targets, DEPENDENCIES[domain], domain)
        for name, imports in edges.items():
            if architecture.is_interface_module(name):
                self.assertLessEqual(len(imports), architecture.MAX_INTERFACE_FANOUT, name)

    def test_public_signatures_and_test_module_sizes(self):
        missing = []
        for module, path in architecture.discover_modules().items():
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or node.name.startswith("_"):
                    continue
                args = node.args
                params = [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
                if node.returns is None or any(
                    arg and arg.arg not in {"self", "cls"} and arg.annotation is None for arg in params
                ):
                    missing.append(f"{module}:{node.lineno}:{node.name}")
        self.assertEqual(missing, [])
        for path in Path(__file__).parent.rglob("*.py"):
            self.assertLessEqual(len(path.read_text(encoding="utf-8").splitlines()), 650, str(path))

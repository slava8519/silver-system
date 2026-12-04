"""Architectural invariants: zero circular imports and strict layering in second_brain/."""

import ast
from collections import defaultdict
from pathlib import Path
import unittest


PACKAGE_DIR = Path(__file__).resolve().parents[1] / "second_brain"


def _module_import_graph():
    modules = {p.stem: p for p in sorted(PACKAGE_DIR.glob("*.py")) if p.stem != "__init__"}
    edges = defaultdict(set)
    for mod, path in modules.items():
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 1:
                if node.module and node.module in modules and node.module != mod:
                    edges[mod].add(node.module)
                elif not node.module:
                    for alias in node.names:
                        if alias.name in modules and alias.name != mod:
                            edges[mod].add(alias.name)
    return modules, edges


def _tarjan_sccs(nodes, graph):
    index = 0
    stack = []
    on_stack = set()
    indices = {}
    lowlink = {}
    sccs = []

    def strongconnect(node):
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
            component = []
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


class ArchitectureTests(unittest.TestCase):
    def test_zero_circular_imports_across_second_brain(self):
        modules, edges = _module_import_graph()
        sccs = _tarjan_sccs(modules.keys(), edges)
        self.assertEqual(sccs, [], f"Обнаружены циклические импорты в second_brain/: {sccs}")

    def test_layer_zero_and_storage_boundaries(self):
        _, edges = _module_import_graph()
        for leaf in ("fs_ops", "text_utils", "markdown_sections"):
            self.assertEqual(edges.get(leaf, set()), set(), f"{leaf}.py не должен импортировать модули second_brain")
        self.assertEqual(edges.get("storage", set()), {"fs_ops"})
        self.assertEqual(edges.get("plan_transaction", set()), {"storage"})
        self.assertEqual(edges.get("state_store", set()), {"storage"})


if __name__ == "__main__":
    unittest.main()

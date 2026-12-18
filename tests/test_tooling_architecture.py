"""Architecture, Python 3.9 annotation, and ceiling checks for tooling & gateway packages."""

from __future__ import annotations

import ast
from pathlib import Path
import unittest

if __package__:
    from . import test_architecture as architecture
else:
    import test_architecture as architecture


REPO_ROOT = Path(__file__).resolve().parents[1]
TOOLING_ROOTS: tuple[tuple[str, Path], ...] = (
    ("gateway/second_brain_gateway", REPO_ROOT / "gateway" / "second_brain_gateway"),
    ("lab/analyst", REPO_ROOT / "lab" / "analyst"),
    ("tools", REPO_ROOT / "tools"),
)


def _skill_script_roots() -> list[tuple[str, Path]]:
    skills_dir = REPO_ROOT / ".agents" / "skills"
    roots: list[tuple[str, Path]] = []
    if not skills_dir.is_dir():
        return roots
    for scripts_dir in sorted(skills_dir.glob("*/scripts")):
        if scripts_dir.is_dir():
            roots.append((scripts_dir.relative_to(REPO_ROOT).as_posix(), scripts_dir))
    return roots


def _all_tooling_roots() -> list[tuple[str, Path]]:
    return [*TOOLING_ROOTS, *_skill_script_roots()]


class ToolingArchitectureTests(unittest.TestCase):
    def test_expanded_pep585_annotation_guard_detects_stdlib_generics(self) -> None:
        positive_cases = (
            "import collections.abc\ndef f(cb: collections.abc.Callable[[int], str]) -> None: pass",
            "from collections.abc import Mapping\nx: Mapping[str, int] = {}",
            "from collections.abc import Sequence as Seq\ndef f() -> Seq[str]: return []",
            "from collections import abc\nx: abc.Iterable[str]",
            "import collections.abc as cabc\nx: cabc.Iterator[int]",
            "from collections import defaultdict\nx: defaultdict[str, list[int]]",
            "import re\np: re.Pattern[str]",
            "from re import Match\nm: Match[str] | None = None",
            "import os\ndef read(path: os.PathLike[str]) -> None: pass",
            "from os import PathLike\ndef read(path: PathLike[str]) -> None: pass",
            "import queue\nq: queue.Queue[bytes]",
            "from queue import LifoQueue\nq: LifoQueue[int]",
            "from contextlib import AbstractContextManager\ndef ctx() -> AbstractContextManager[None]: ...",
            "from weakref import WeakKeyDictionary\ncache: WeakKeyDictionary[object, int]",
        )
        for source in positive_cases:
            with self.subTest(source=source):
                self.assertIsNotNone(architecture.missing_future_annotations(ast.parse(source)), source)
                postponed = "from __future__ import annotations\n" + source
                self.assertIsNone(architecture.missing_future_annotations(ast.parse(postponed)), postponed)

        negative_cases = (
            "from typing import Mapping, Sequence, Callable, Pattern, Match\n"
            "x: Mapping[str, int] = {}\n"
            "y: Sequence[str] = []\n"
            "fn: Callable[[int], str]\n"
            "pat: Pattern[str]\n"
            "m: Match[str]",
            "import typing\nx: typing.Mapping[str, int] = {}",
            "from collections.abc import Mapping\nx: 'Mapping[str, int]' = {}",
            "import re\nx = re.Pattern",
        )
        for source in negative_cases:
            with self.subTest(source=source):
                self.assertIsNone(architecture.missing_future_annotations(ast.parse(source)), source)

    def test_tooling_and_skills_postpone_modern_annotations(self) -> None:
        missing: list[str] = []
        for label, root in _all_tooling_roots():
            self.assertTrue(root.is_dir(), f"Expected directory: {root}")
            for path in sorted(root.rglob("*.py")):
                if "__pycache__" in path.parts:
                    continue
                tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
                line = architecture.missing_future_annotations(tree)
                if line is not None:
                    missing.append(f"{label}/{path.relative_to(root).as_posix()}:{line}")
        self.assertEqual(missing, [], f"Добавьте from __future__ import annotations в {missing}")

    def test_tooling_and_skills_zero_private_cross_module_accesses(self) -> None:
        violations: list[tuple[str, str, str, str, int]] = []
        for label, root in _all_tooling_roots():
            counts, _ = architecture.scan_private_accesses(root)
            for (caller, target, sym), count in sorted(counts.items()):
                violations.append((label, caller, target, sym, count))
        self.assertEqual(violations, [], f"Cross-module _-private accesses in tooling: {violations}")

    def test_gateway_tools_and_skills_zero_circular_imports(self) -> None:
        cycles: list[tuple[str, list[list[str]]]] = []
        for label, root in _all_tooling_roots():
            if label == "lab/analyst":
                continue
            sccs = architecture.find_circular_imports(root)
            if sccs:
                cycles.append((label, sccs))
        self.assertEqual(cycles, [], f"Circular imports in tooling: {cycles}")

    def test_tooling_and_skills_function_and_file_ceilings(self) -> None:
        file_violations: list[tuple[str, int, int]] = []
        func_violations: list[tuple[str, int, int, int]] = []
        for label, root in _all_tooling_roots():
            file_sizes, function_entries = architecture._scan_sizes(root)
            for rel_path, count in sorted(file_sizes.items()):
                # tools/install.py is ratcheted separately on main until split in a dedicated milestone.
                if label == "tools" and rel_path == "install.py":
                    limit = 665
                else:
                    limit = architecture.DEFAULT_MAX_FILE_LINES
                if count > limit:
                    file_violations.append((f"{label}/{rel_path}", count, limit))
            for rel_path, qualname, lineno, count in function_entries:
                if count > architecture.DEFAULT_MAX_FUNCTION_LINES:
                    func_violations.append((f"{label}/{rel_path}:{qualname}", lineno, count, architecture.DEFAULT_MAX_FUNCTION_LINES))
        self.assertEqual(file_violations, [], f"Tooling file size violations: {file_violations}")
        self.assertEqual(func_violations, [], f"Tooling function size violations: {func_violations}")


if __name__ == "__main__":
    unittest.main()

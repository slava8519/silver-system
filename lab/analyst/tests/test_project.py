from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lab.analyst.project import create_project


class ProjectTests(unittest.TestCase):
    def test_isolated_reproducible_history_and_fresh_clone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, second, clone = root / "git one", root / "git two", root / "clone"
            with patch.dict(os.environ, {"GIT_DIR": str(root / "foreign"), "GIT_AUTHOR_NAME": "External"}):
                revs = create_project(first)
            self.assertFalse((root / "foreign").exists())
            self.assertEqual(revs, create_project(second))
            env = {"PATH": os.environ.get("PATH", os.defpath), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
            subprocess.run(["git", "clone", "--template=", "--local", str(first), str(clone)],
                           capture_output=True, check=True, env=env)

            def git(*args: str) -> str:
                return subprocess.check_output(["git", *args], cwd=clone, env=env, text=True).strip()

            self.assertEqual(git("branch", "--show-current"), "main")
            self.assertEqual(git("rev-parse", "HEAD"), revs["C"])
            self.assertEqual(set(git("rev-list", "main").splitlines()), set(revs.values()))
            self.assertEqual(git("log", "-1", "--format=%an"), "Shop Lab")
            self.assertEqual(git("tag", "--list"), "")
            for name in ("A", "B", "N", "C"):
                git("checkout", "--quiet", "--detach", revs[name])
                subprocess.run([sys.executable, "-B", "-m", "unittest", "-v"], cwd=clone, check=True,
                               capture_output=True, timeout=15, env=env)
                lines = (clone / "orders.py").read_text().splitlines()
                if name in ("A", "N"):
                    self.assertEqual(lines[7].strip(), "return quote(items)")
                elif name == "B":
                    self.assertEqual(lines[7].strip(), "return sum(quote([item]) for item in items)")
                else:
                    self.assertIn("return sum(", lines[10])
                self.assertEqual(git("status", "--porcelain"), "")

    def test_refuses_nonempty_and_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "existing"
            data.write_text("unchanged")
            with self.assertRaises(ValueError):
                create_project(root)
            self.assertEqual(data.read_text(), "unchanged")
            self.assertFalse((root / ".git").exists())
            (root / "target").mkdir()
            (root / "link").symlink_to(root / "target", target_is_directory=True)
            with self.assertRaises(ValueError):
                create_project(root / "link")
            self.assertEqual(list((root / "target").iterdir()), [])

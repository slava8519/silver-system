from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from lab.analyst import runtime
from lab.analyst.project import CHECKOUT_BRANCH, create_project


ORIGINAL = {
    "A": "2776b9565f8fd58f2fc4efa880c65aa541f4a847",
    "N": "b698fd479955fab471b031b2c15c3c958ea6ce1a",
    "B": "3b5ffe91a46fc13393617c24df49ceb5d0a48af8",
    "C": "7dda670fcb03e6187153cde3d156fa8b10eb687b",
}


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
            self.assertEqual(set(git("rev-list", "main").splitlines()), set(ORIGINAL.values()))
            self.assertEqual({name: revs[name] for name in ORIGINAL}, ORIGINAL)
            self.assertEqual(git("rev-parse", f"origin/{CHECKOUT_BRANCH}"), revs["X"])
            self.assertEqual(git("rev-parse", revs["X"] + "^"), revs["D"])
            self.assertEqual(git("rev-parse", revs["D"] + "^"), revs["N"])
            self.assertEqual(git("diff", "--name-only", revs["N"], revs["X"]), "service.py")
            self.assertEqual(git("log", "-1", "--format=%an"), "Shop Lab")
            self.assertEqual(git("tag", "--list"), "")
            for name in ("A", "B", "N", "C", "D", "X"):
                git("checkout", "--quiet", "--detach", revs[name])
                subprocess.run([sys.executable, "-B", "-m", "unittest", "-v"], cwd=clone, check=True,
                               capture_output=True, timeout=15, env=env)
                lines = (clone / "orders.py").read_text().splitlines()
                if name in ("A", "N", "D", "X"):
                    self.assertEqual(lines[7].strip(), "return quote(items)")
                elif name == "B":
                    self.assertEqual(lines[7].strip(), "return sum(quote([item]) for item in items)")
                else:
                    self.assertIn("return sum(", lines[10])
                self.assertEqual(git("status", "--porcelain"), "")

    def test_seed_upgrades_original_shop_and_preserves_every_previous_sha(self) -> None:
        # Exercise the actual push/clone/checkout path against an offline bare remote.
        with tempfile.TemporaryDirectory() as tmp, patch.object(runtime, "BASE", Path(tmp).resolve()):
            lab = runtime.Lab("sample", create=True)
            lab.data["refs"] = dict(ORIGINAL)
            (lab.path / "vault").mkdir()
            (lab.path / "secrets").mkdir()
            (lab.path / "secrets/gitea-admin").write_text("test-only")
            remote = lab.path / "shop/orders.git"
            runtime.execute(["git", "init", "--bare", "--template=", "--initial-branch=main", str(remote)])
            original = runtime.execute
            built = []

            def execute(command: list[str], **kwargs: Any) -> str:
                if command[0] != "docker":
                    return original(command, **kwargs)
                if command[1:3] == ["image", "inspect"]:
                    raise RuntimeError("no image")
                self.assertEqual(command[1], "build")
                sha = original(["git", "rev-parse", "HEAD"], cwd=kwargs["cwd"], env={"PATH": os.environ["PATH"]})
                self.assertIn("COMMIT_SHA=" + sha, command)
                built.append(sha)
                return ""

            with patch.object(runtime, "execute", execute), patch.object(lab, "deploy") as deploy, \
                    patch.object(lab, "dc", return_value=""), patch.object(lab, "url", return_value=str(lab.path)):
                with patch.dict(os.environ, {"GIT_DIR": str(lab.path / "foreign"),
                                             "GIT_WORK_TREE": str(lab.path / "foreign-tree")}):
                    lab.seed()
                self.assertFalse((lab.path / "foreign").exists())
                deploy.assert_called_once_with("A")
                refs = runtime.read(lab.state)["refs"]
                self.assertEqual({key: refs[key] for key in ORIGINAL}, ORIGINAL)
                self.assertEqual(set(built), {refs[key] for key in ("A", "N", "B", "D", "X")})
                self.assertEqual(original(["git", "rev-parse", CHECKOUT_BRANCH], cwd=remote), refs["X"])
                lab.data["refs"]["D"] = "0" * 40
                with self.assertRaisesRegex(ValueError, "изменились"):
                    lab.seed()
                deploy.assert_called_once_with("A")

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

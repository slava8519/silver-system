from contextlib import contextmanager
from email.parser import Parser
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import site
import subprocess
import sys
import sysconfig
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from second_brain.interfaces.web import guide_web
from tools import build_package, build_wheel


ROOT = Path(__file__).resolve().parents[1]


def _find_uv():
    found = shutil.which("uv")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/uv", "/usr/local/bin/uv"):
        if Path(candidate).is_file():
            return candidate
    return None


def _stage_source_copy(dest):
    shutil.copy2(ROOT / "pyproject.toml", dest / "pyproject.toml")
    shutil.copy2(ROOT / "README.md", dest / "README.md")
    shutil.copy2(ROOT / "LICENSE", dest / "LICENSE")
    shutil.copytree(
        ROOT / "second_brain",
        dest / "second_brain",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    shutil.copytree(ROOT / "docs", dest / "docs")
    shutil.copytree(
        ROOT / ".agents" / "skills",
        dest / ".agents" / "skills",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )


def _executable(folder: Path, name: str) -> Path:
    return folder / (name + ".exe" if os.name == "nt" else name)


def _venv_executable(venv: Path, name: str) -> Path:
    return _executable(venv / ("Scripts" if os.name == "nt" else "bin"), name)


def _clean_env(extra=None):
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")
    }
    if extra:
        env.update(extra)
    return env


@contextmanager
def _temp_dir():
    with tempfile.TemporaryDirectory() as raw:
        yield Path(raw).resolve()


class PackagingTests(unittest.TestCase):
    def _build_wheel(self, source_dir, dist_dir):
        uv = _find_uv()
        if uv:
            subprocess.run(
                [uv, "build", "--offline", "--wheel", str(source_dir), "--out-dir", str(dist_dir)],
                cwd=dist_dir, env=_clean_env(),
                check=True,
                capture_output=True,
                text=True,
            )
            return next(dist_dir.glob("*.whl"))
        check = subprocess.run(
            [sys.executable, "-c", "import setuptools, wheel; assert int(setuptools.__version__.split('.')[0]) >= 61"],
            cwd=dist_dir,
            env=_clean_env(),
            capture_output=True,
            text=True,
        )
        if check.returncode == 0:
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "wheel",
                    "--no-build-isolation",
                    "--no-deps",
                    "--wheel-dir",
                    str(dist_dir),
                    str(source_dir),
                ],
                cwd=dist_dir,
                env=_clean_env(),
                check=True,
                capture_output=True,
                text=True,
            )
            return next(dist_dir.glob("*.whl"))
        self.skipTest("Neither uv nor setuptools>=61+wheel is available to build a PEP 621 wheel offline.")

    def test_pyproject_metadata_and_docs_dir_resolution(self):
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('build-backend = "setuptools.build_meta"', pyproject)
        self.assertIn('name = "second-brain"', pyproject)
        self.assertIn('requires-python = ">=3.9"', pyproject)
        self.assertIn("dependencies = []", pyproject)
        self.assertIn('second-brain = "second_brain.__main__:main"', pyproject)
        data_files_section = pyproject.split("[tool.setuptools.data-files]", 1)[1]
        pyproject_skills = set(re.findall(r'"(\.agents/skills/[^"]+)"', data_files_section))
        self.assertEqual(pyproject_skills, set(build_package.inventory()))
        self.assertEqual(guide_web.DOCS, (ROOT / "docs").resolve())
        self.assertTrue((ROOT / "docs" / "macos-setup.md").is_file())

        with _temp_dir() as tmp:
            fake_pkg = tmp / "venv" / "lib" / "python3.9" / "site-packages" / "second_brain" / "interfaces" / "web" / "guide_web.py"
            fake_pkg.parent.mkdir(parents=True)
            fake_pkg.write_text("", encoding="utf-8")
            # A foreign site-packages/docs directory without guide.md must be ignored.
            (fake_pkg.parents[3] / "docs").mkdir()
            prefix = tmp / "venv"
            installed_docs = prefix / "share" / "second-brain" / "docs"
            installed_docs.mkdir(parents=True)
            (installed_docs / "guide.md").write_text("# Руководство\n", encoding="utf-8")

            with (
                patch.object(guide_web, "__file__", str(fake_pkg)),
                patch.object(sys, "prefix", str(prefix)),
                patch.object(sys, "base_prefix", str(tmp / "base")),
                patch.object(sysconfig, "get_path", return_value=str(prefix)),
                patch.object(site, "getuserbase", return_value=str(tmp / "userbase")),
            ):
                self.assertEqual(guide_web._docs_dir(), installed_docs)

    def _check_installed_cli(self, cli: Path, vault: Path, outside: Path) -> None:
        env = _clean_env({"HOME": str(outside), "CLAUDE_CONFIG_DIR": str(outside / ".claude")})
        overview = subprocess.run(
            [str(cli), "--vault", str(vault), "overview", "--brief"],
            cwd=outside, env=env, check=True, capture_output=True, text=True,
        )
        self.assertIn("counts", json.loads(overview.stdout))

        # Exercise the installed helper and its sibling module without the checkout or site-packages.
        project = outside / "Sample project"
        project.mkdir()
        config = project / ".mcp.json"
        data = json.dumps({"mcpServers": {"demo": {"command": "unused", "args": []}}})
        config.write_text(data, encoding="utf-8")
        helper = vault / ".agents/skills/brain-environment/scripts/environment.py"
        listing = subprocess.run(
            [str(_executable(cli.parent, "python")), "-B", "-S", str(helper), "--client", "claude",
             "--project", str(project), "list"],
            cwd=outside, env=env, check=True, capture_output=True, text=True,
        )
        self.assertEqual([server["name"] for server in json.loads(listing.stdout)["servers"]], ["demo"])
        self.assertEqual(config.read_text(encoding="utf-8"), data)

    def test_wheel_contents_and_isolated_venv_install_without_runtime_copy(self) -> None:
        with _temp_dir() as tmp:
            src = tmp / "src"
            src.mkdir()
            _stage_source_copy(src)
            scripts = src / ".agents/skills/brain-environment/scripts"
            (scripts / "local.py").write_text("UNPUBLISHED", encoding="utf-8")
            dist = tmp / "dist"
            dist.mkdir()
            wheel = self._build_wheel(src, dist)

            with ZipFile(wheel) as archive:
                names = set(archive.namelist())
                metadata_name = next(n for n in names if n.endswith(".dist-info/METADATA"))
                entry_points_name = next(n for n in names if n.endswith(".dist-info/entry_points.txt"))
                top_level_name = next(n for n in names if n.endswith(".dist-info/top_level.txt"))
                metadata = Parser().parsestr(archive.read(metadata_name).decode("utf-8"))
                self.assertEqual(metadata["Name"], "second-brain")
                self.assertEqual(metadata["Version"], "0.2.0")
                self.assertEqual(metadata["Requires-Python"], ">=3.9")
                self.assertEqual(metadata.get_all("Requires-Dist"), None)
                self.assertTrue(any(n.endswith(".dist-info/LICENSE") or n.endswith(".dist-info/licenses/LICENSE") for n in names))
                self.assertIn(
                    "second-brain = second_brain.__main__:main",
                    archive.read(entry_points_name).decode("utf-8"),
                )
                self.assertEqual(archive.read(top_level_name).decode("utf-8").strip().splitlines(), ["second_brain"])

                self.assertIn("second_brain/__main__.py", names)
                self.assertIn("second_brain/web-messages.en.json", names)
                self.assertIn("second_brain/web/workspace.html", names)
                self.assertFalse(any(n.startswith("second_brain/web/en/") for n in names))
                self.assertIn("second_brain/web/workspace.js", names)
                self.assertIn("second_brain/web/app/workspace.js", names)
                self.assertIn("second_brain/web/gantt/gantt.js", names)
                self.assertIn("second_brain/web/tokens.css", names)
                self.assertIn("second_brain/web/base.css", names)
                self.assertIn("second_brain/web/intake/intake-people.css", names)
                self.assertIn("second_brain/web/environments/environments.css", names)
                self.assertIn("second_brain/web/environments/editor.js", names)
                self.assertIn("second_brain/web/environments/view.js", names)
                self.assertIn("second_brain/web/shared/messages/common.en.js", names)
                self.assertNotIn("second_brain/web/workspace.css", names)
                self.assertNotIn("second_brain/web/app.css", names)
                self.assertNotIn("second_brain/web/ui-polish.css", names)
                self.assertTrue(any(n.endswith(".data/data/share/second-brain/docs/guide.md") for n in names))
                self.assertTrue(any(n.endswith(".data/data/share/second-brain/docs/guide.en.md") for n in names))
                self.assertTrue(any(n.endswith(".data/data/share/second-brain/docs/macos-setup.md") for n in names))
                self.assertTrue(any(n.endswith(".data/data/share/second-brain/skills/brain-start/SKILL.md") for n in names))
                for resource in ("SKILL.md", "references/incident.md"):
                    self.assertTrue(any(n.endswith(".data/data/share/second-brain/skills/brain-analyze/" + resource)
                                        for n in names))
                prefix = ".data/data/share/second-brain/skills/"
                self.assertEqual({name.split(prefix, 1)[1] for name in names if prefix in name},
                                 {path.removeprefix(".agents/skills/") for path in build_package.inventory()})
                for forbidden in ("private/", "tests/", "examples/", "plugins/", "tools/", "lab/"):
                    self.assertFalse(any(n.startswith(forbidden) for n in names), forbidden)

                guides = [n for n in names if "/share/second-brain/docs/" in n]
                self.assertEqual(len(guides), 13)
                for name in guides:
                    self.assertFalse(name.endswith("-plan.md") or "simplification" in name, name)
                    self.assertNotRegex(archive.read(name).decode(), r"/Users/(?!YOUR_USER/)[^/\s]+/")

            outside = tmp / "outside"
            outside.mkdir()
            env = _clean_env()
            venv = tmp / "venv"
            subprocess.run([sys.executable, "-m", "venv", str(venv)], cwd=outside, env=env,
                           check=True, capture_output=True)
            venv_python = _venv_executable(venv, "python")
            subprocess.run(
                [str(venv_python), "-m", "pip", "install", "--no-index", "--no-deps", str(wheel)],
                cwd=outside,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )

            vault = tmp / "Vault"
            cli = _venv_executable(venv, "second-brain")
            self.assertTrue(cli.is_file())
            self.assertTrue(_executable(cli.parent, "second-brain-mcp").is_file())

            init = subprocess.run(
                [str(cli), "--vault", str(vault), "init", "--lang", "en", "--with-skills"],
                cwd=outside,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            init_payload = json.loads(init.stdout)
            self.assertEqual(init_payload["vault"], str(vault))
            self.assertEqual(init_payload["skills"]["skillsCount"], 18)
            self.assertTrue((vault / "Home.md").is_file())
            self.assertTrue((vault / ".agents/skills/brain-start/SKILL.md").is_file())
            self.assertTrue((vault / ".agents/second-brain-manifest.json").is_file())
            self.assertTrue((vault / "AGENTS.md").is_file())
            self.assertTrue((vault / "CLAUDE.md").is_file())
            self.assertFalse((vault / ".runtime").exists())

            self._check_installed_cli(cli, vault, outside)

            probe = f"""
import http.client, json, threading
from pathlib import Path
from second_brain.interfaces.web import guide_web, webserver

expected_docs = (Path({str(venv)!r}) / "share" / "second-brain" / "docs").resolve()
assert guide_web.DOCS.resolve() == expected_docs, (guide_web.DOCS, expected_docs)
assert Path(webserver.__file__).resolve().is_relative_to(Path({str(venv)!r}).resolve())
html = guide_web.handbook("guide", "en", "/guide?page=guide&lang=en")
assert "User guide" in html

with webserver.server(Path({str(vault)!r}), port=0, mode="work") as httpd:
    worker = threading.Thread(target=httpd.serve_forever, daemon=True)
    worker.start()
    conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
    try:
        for path, code, needle in (
            ("/", 200, "workspace.js"),
            ("/tokens.css", 200, "--paper"),
            ("/base.css", 200, "body"),
            ("/environments/environments.css", 200, ".environment-catalog"),
            ("/environments/question.js", 200, "promptText"),
            ("/en", 200, "Second Brain"),
            ("/en/", 200, "Second Brain"),
            ("/en/workspace.html", 200, "Second Brain"),
            ("/guide?page=guide&lang=en", 200, "User guide"),
            ("/guide?page=guide&lang=ru", 200, "Справочник"),
            ("/missing", 404, "Page not found."),
        ):
            conn.request("GET", path)
            res = conn.getresponse()
            body = res.read().decode("utf-8")
            assert res.status == code, (path, res.status, body)
            assert needle in body, (path, needle)
    finally:
        conn.close()
        httpd.shutdown()
        worker.join()
print("ISOLATED_OK")
"""
            res = subprocess.run(
                [str(venv_python), "-c", probe],
                cwd=outside,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.stdout.strip(), "ISOLATED_OK")

    def test_uv_tool_and_editable_installs_work_offline(self):
        uv = _find_uv()
        if not uv:
            self.skipTest("uv is not installed")
        with _temp_dir() as tmp:
            src = tmp / "src"
            src.mkdir()
            _stage_source_copy(src)

            tool_dir = tmp / "uv-tools"
            tool_bin = tmp / "uv-bin"
            cache_dir = Path.home() / ".cache" / "uv"
            env = _clean_env(
                {
                    "UV_TOOL_DIR": str(tool_dir),
                    "UV_TOOL_BIN_DIR": str(tool_bin),
                    **({"UV_CACHE_DIR": str(cache_dir)} if cache_dir.is_dir() else {}),
                }
            )
            subprocess.run(
                [uv, "tool", "install", "--offline", str(src)],
                cwd=tmp,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            outside = tmp / "outside"
            outside.mkdir()
            vault = tmp / "ToolVault"
            cli = _executable(tool_bin, "second-brain")
            subprocess.run(
                [str(cli), "--vault", str(vault), "init", "--lang", "ru"],
                cwd=outside,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            brief = subprocess.run(
                [str(cli), "--vault", str(vault), "overview", "--brief"],
                cwd=outside,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn("counts", json.loads(brief.stdout))
            self.assertFalse((vault / ".runtime").exists())

            tool_python = _venv_executable(tool_dir / "second-brain", "python")
            guide_out = subprocess.run(
                [
                    str(tool_python),
                    "-c",
                    "from second_brain.interfaces.web import guide_web; print(guide_web.DOCS); "
                    "assert 'User guide' in guide_web.handbook('guide', 'en', '/guide?page=guide&lang=en')",
                ],
                cwd=outside,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn(str((tool_dir / "second-brain" / "share" / "second-brain" / "docs").resolve()), guide_out.stdout)

            # Verify editable install against the temp source copy.
            ed_venv = tmp / "editable-venv"
            subprocess.run([uv, "venv", str(ed_venv)], env=env, check=True, capture_output=True, text=True)
            subprocess.run(
                [uv, "pip", "install", "--offline", "--python", str(_venv_executable(ed_venv, "python")), "-e", str(src)],
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            ed_brief = subprocess.run(
                [str(_venv_executable(ed_venv, "second-brain")), "--vault", str(vault), "overview", "--brief"],
                cwd=outside,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn("counts", json.loads(ed_brief.stdout))
            ed_docs = subprocess.run(
                [
                    str(_venv_executable(ed_venv, "python")),
                    "-c",
                    "from second_brain.interfaces.web import guide_web; print(guide_web.DOCS.resolve())",
                ],
                cwd=outside,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(ed_docs.stdout.strip(), str((src / "docs").resolve()))

    def test_clean_wheel_builder_ignores_stale_build_and_excludes_retired_p5_files(self) -> None:
        if not build_wheel.find_uv():
            check = subprocess.run(
                [sys.executable, "-c", "import setuptools, wheel; assert int(setuptools.__version__.split('.')[0]) >= 61"],
                capture_output=True,
                text=True,
            )
            if check.returncode != 0:
                self.skipTest("Neither uv nor setuptools>=61+wheel is available to build a PEP 621 wheel offline.")
        with _temp_dir() as tmp:
            src = tmp / "src"
            src.mkdir()
            _stage_source_copy(src)
            for stale_rel in build_wheel.RETIRED_P5_PATHS:
                stale = src / "build" / "lib" / stale_rel
                stale.parent.mkdir(parents=True, exist_ok=True)
                stale.write_text("# stale 1609ba2 artifact\n", encoding="utf-8")
            dist = tmp / "dist"
            report = build_wheel.build_clean_wheel(src, dist)
            self.assertIsNone(report["requiresDist"])
            self.assertEqual(report["retiredP5Files"], [])
            wheel = Path(report["wheel"])
            with ZipFile(wheel) as archive:
                self.assertEqual(build_wheel.find_retired_p5_in_wheel(archive.namelist()), [])
                metadata_name = next(n for n in archive.namelist() if n.endswith(".dist-info/METADATA"))
                metadata = Parser().parsestr(archive.read(metadata_name).decode("utf-8"))
                self.assertIsNone(metadata.get_all("Requires-Dist"))

            dirty_wheel = tmp / "dirty.whl"
            with ZipFile(wheel) as src_z, ZipFile(dirty_wheel, "w") as dst_z:
                for info in src_z.infolist():
                    dst_z.writestr(info, src_z.read(info.filename))
                dst_z.writestr(build_wheel.RETIRED_P5_PATHS[0], b"# leaked\n")
            with self.assertRaisesRegex(ValueError, "Retired P5"):
                build_wheel.inspect_wheel(dirty_wheel)

    def test_wheel_upgrade_over_1609ba2_removes_all_retired_p5_files(self) -> None:
        with _temp_dir() as tmp:
            p5_src = tmp / "p5_src"
            p5_src.mkdir()
            (p5_src / "pyproject.toml").write_text(
                '[build-system]\nrequires = ["setuptools>=61.0"]\nbuild-backend = "setuptools.build_meta"\n'
                '[project]\nname = "second-brain"\nversion = "0.1.0"\nrequires-python = ">=3.9"\ndependencies = []\n'
                '[tool.setuptools.packages.find]\ninclude = ["second_brain", "second_brain.*"]\nexclude = ["second_brain.web*"]\n'
                '[tool.setuptools.package-data]\nsecond_brain = ["web/**"]\n',
                encoding="utf-8",
            )
            (p5_src / "second_brain" / "personalization").mkdir(parents=True)
            (p5_src / "second_brain" / "__init__.py").write_text("", encoding="utf-8")
            (p5_src / "second_brain" / "personalization" / "__init__.py").write_text("", encoding="utf-8")
            for rel in build_wheel.RETIRED_P5_PATHS:
                target = p5_src / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("// retired P5\n" if rel.endswith(".js") else "# retired P5\n", encoding="utf-8")
            old_dist = tmp / "old_dist"
            old_dist.mkdir()
            old_wheel = self._build_wheel(p5_src, old_dist)

            new_dist = tmp / "new_dist"
            new_wheel = Path(build_wheel.build_clean_wheel(ROOT, new_dist)["wheel"])

            venv = tmp / "venv"
            env = _clean_env()
            subprocess.run([sys.executable, "-m", "venv", str(venv)], env=env, check=True, capture_output=True)
            vpy = _venv_executable(venv, "python")
            subprocess.run([str(vpy), "-m", "pip", "install", "--no-index", "--no-deps", str(old_wheel)], env=env, check=True, capture_output=True)
            sp_dir = Path(subprocess.check_output(
                [str(vpy), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], env=env, cwd=tmp, text=True,
            ).strip())
            for rel in build_wheel.RETIRED_P5_PATHS:
                self.assertTrue((sp_dir / rel).is_file(), f"Missing P5 seed file before upgrade: {rel}")

            subprocess.run(
                [str(vpy), "-m", "pip", "install", "--upgrade", "--no-index", "--no-deps", str(new_wheel)],
                env=env, cwd=tmp, check=True, capture_output=True,
            )
            for rel in build_wheel.RETIRED_P5_PATHS:
                self.assertFalse((sp_dir / rel).exists(), f"Retired P5 file survived wheel upgrade: {rel}")


if __name__ == "__main__":
    unittest.main()

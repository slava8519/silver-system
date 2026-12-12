from pathlib import Path
import tempfile
import unittest

if __package__:
    from . import test_architecture as architecture
else:
    import test_architecture as architecture


def _write_pkg_files(pkg_dir: Path, files: dict[str, str]) -> Path:
    pkg_dir.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        path = pkg_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return pkg_dir


class RatchetGuardUnitTests(unittest.TestCase):
    def test_rejects_new_private_cross_module_imports_and_attributes(self):
        empty_baseline = {
            "max_file_lines": architecture.DEFAULT_MAX_FILE_LINES,
            "max_function_lines": architecture.DEFAULT_MAX_FUNCTION_LINES,
            "oversized_files": {},
            "oversized_functions": {},
            "private_accesses": {},
        }
        with tempfile.TemporaryDirectory() as tmp:
            pkg = _write_pkg_files(
                Path(tmp) / "second_brain",
                {
                    "__init__.py": "",
                    "core/__init__.py": "",
                    "core/helper.py": "def _secret():\n    return 1\n\ndef __dunder__():\n    return 2\n",
                    "helper.py": "def _local():\n    return 3\n",
                    "caller_rel.py": "from .helper import _local\n",
                    "caller_attr.py": "from . import helper as h\n\ndef run():\n    return h._local()\n",
                    "sub/__init__.py": "",
                    "sub/caller_sub_rel.py": "from ..core.helper import _secret\n",
                    "sub/caller_abs.py": "from second_brain.core.helper import _secret\n",
                    "sub/caller_getattr.py": "import second_brain.core.helper as ch\n\nx = getattr(ch, '_secret')\n",
                    "sub/caller_dotted.py": "import second_brain.core.helper\n\nx = second_brain.core.helper._secret()\n",
                    "clean.py": "from .core.helper import __dunder__\n\ndef _own():\n    return 0\n\ny = _own()\n",
                },
            )
            violations = architecture.find_private_access_violations(pkg, empty_baseline)
            found_triples = {(c, t, s) for c, t, s, _, _, _ in violations}
            self.assertEqual(
                found_triples,
                {
                    ("caller_rel", "helper", "_local"),
                    ("caller_attr", "helper", "_local"),
                    ("sub.caller_sub_rel", "core.helper", "_secret"),
                    ("sub.caller_abs", "core.helper", "_secret"),
                    ("sub.caller_getattr", "core.helper", "_secret"),
                    ("sub.caller_dotted", "core.helper", "_secret"),
                },
            )

    def test_rejects_oversized_files_functions_and_monolith_growth(self):
        baseline = {
            "max_file_lines": 650,
            "max_function_lines": 150,
            "oversized_files": {"mono.py": 700},
            "oversized_functions": {"mono.py:big": 200},
            "private_accesses": {},
        }
        with tempfile.TemporaryDirectory() as tmp:
            ok_big_body = "\n".join("    x += 1" for _ in range(198))
            ok_pad = "\n".join(f"# pad {i}" for i in range(500))
            ok_mono = f"def big(x):\n{ok_big_body}\n    return x\n{ok_pad}\n"
            self.assertEqual(len(ok_mono.splitlines()), 700)

            pkg_ok = _write_pkg_files(
                Path(tmp) / "ok" / "second_brain",
                {"__init__.py": "", "mono.py": ok_mono},
            )
            self.assertEqual(architecture.find_size_violations(pkg_ok, baseline), ([], []))

            new_big_file = "\n".join(f"X{i} = {i}" for i in range(651)) + "\n"
            new_big_func = "def too_long(x):\n" + "\n".join("    x += 1" for _ in range(149)) + "\n    return x\n"
            dup_qualname_fn = (
                "def outer(flag):\n"
                "    if flag:\n"
                "        def inner(x):\n"
                + "\n".join("            x += 1" for _ in range(149))
                + "\n            return x\n"
                "    else:\n"
                "        def inner(x):\n"
                "            return x\n"
                "    return inner(1)\n"
            )
            grown_mono = ok_mono + "EXTRA = 1\n"
            grown_big_func = (
                "def big(x):\n"
                + "\n".join("    x += 1" for _ in range(199))
                + "\n    return x\n"
            )
            pkg_bad = _write_pkg_files(
                Path(tmp) / "bad" / "second_brain",
                {
                    "__init__.py": "",
                    "new_big.py": new_big_file,
                    "new_fn.py": new_big_func,
                    "dup_fn.py": dup_qualname_fn,
                    "mono.py": grown_mono,
                },
            )
            self.assertEqual(len(new_big_func.splitlines()), 151)
            file_v, func_v = architecture.find_size_violations(pkg_bad, baseline)
            self.assertEqual(
                {(rel, lines, lim) for rel, lines, lim in file_v},
                {("new_big.py", 651, 650), ("mono.py", 701, 700)},
            )
            self.assertEqual(
                {(key, lines, lim) for key, _, lines, lim in func_v},
                {
                    ("new_fn.py:too_long", 151, 150),
                    ("dup_fn.py:outer", 157, 150),
                    ("dup_fn.py:outer.inner", 151, 150),
                },
            )

            pkg_bad_fn = _write_pkg_files(
                Path(tmp) / "bad_fn" / "second_brain",
                {"__init__.py": "", "mono.py": grown_big_func},
            )
            _, mono_func_v = architecture.find_size_violations(pkg_bad_fn, baseline)
            self.assertEqual(
                [(k, lines, lim) for k, _, lines, lim in mono_func_v],
                [("mono.py:big", 201, 200)],
            )

    def test_rejects_reverse_layer_imports(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = _write_pkg_files(
                Path(tmp) / "second_brain",
                {
                    "__init__.py": "",
                    "webserver.py": "def app():\n    return None\n",
                    "mcp_server.py": "def serve():\n    return None\n",
                    "foo_cli.py": "def main():\n    return None\n",
                    "interfaces/__init__.py": "",
                    "interfaces/web/__init__.py": "",
                    "interfaces/web/app.py": "def run():\n    return None\n",
                    "domain_a.py": "from . import webserver\n",
                    "domain_b.py": "from .foo_cli import main\n",
                    "domain_c.py": "from .interfaces.web import app\n",
                    "sub/__init__.py": "",
                    "sub/domain.py": "from .. import mcp_server\n",
                    "ok_cli.py": "from . import webserver\n",
                },
            )
            violations = set(architecture.find_reverse_layer_imports(pkg))
            self.assertEqual(
                violations,
                {
                    ("domain_a", "webserver"),
                    ("domain_b", "foo_cli"),
                    ("domain_c", "interfaces.web.app"),
                    ("sub.domain", "mcp_server"),
                },
            )

    def test_detects_cross_subpackage_circular_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = _write_pkg_files(
                Path(tmp) / "second_brain",
                {
                    "__init__.py": "",
                    "a/__init__.py": "",
                    "a/x.py": "from ..b import y\n",
                    "b/__init__.py": "",
                    "b/y.py": "from ..a import x\n",
                },
            )
            self.assertEqual(architecture.find_circular_imports(pkg), [["a.x", "b.y"]])

    def test_rejects_excess_root_python_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            ok_pkg = _write_pkg_files(
                Path(tmp) / "ok" / "second_brain",
                {"__init__.py": "", "__main__.py": "", "mcp_server.py": ""},
            )
            self.assertEqual(len(architecture.find_root_python_files(ok_pkg)), 3)
            self.assertLessEqual(len(architecture.find_root_python_files(ok_pkg)), architecture.MAX_ROOT_PYTHON_FILES)

            bad_pkg = _write_pkg_files(
                Path(tmp) / "bad" / "second_brain",
                {"__init__.py": "", **{f"mod_{i}.py": "" for i in range(architecture.MAX_ROOT_PYTHON_FILES)}},
            )
            self.assertEqual(len(architecture.find_root_python_files(bad_pkg)), architecture.MAX_ROOT_PYTHON_FILES + 1)
            self.assertGreater(len(architecture.find_root_python_files(bad_pkg)), architecture.MAX_ROOT_PYTHON_FILES)

    def test_rejects_interface_fanout_over_ceiling(self):
        with tempfile.TemporaryDirectory() as tmp:
            ok_files = {"__init__.py": ""}
            for i in range(architecture.MAX_INTERFACE_FANOUT):
                ok_files[f"m{i}.py"] = ""
            ok_files["__main__.py"] = "".join(f"from . import m{i}\n" for i in range(architecture.MAX_INTERFACE_FANOUT))
            ok_pkg = _write_pkg_files(Path(tmp) / "ok" / "second_brain", ok_files)
            self.assertEqual(architecture.find_interface_fanout_violations(ok_pkg, entrypoints=("__main__",)), [])

            bad_files = {"__init__.py": ""}
            for i in range(architecture.MAX_INTERFACE_FANOUT + 1):
                bad_files[f"m{i}.py"] = ""
            bad_files["__main__.py"] = "".join(f"from . import m{i}\n" for i in range(architecture.MAX_INTERFACE_FANOUT + 1))
            bad_pkg = _write_pkg_files(Path(tmp) / "bad" / "second_brain", bad_files)
            violations = architecture.find_interface_fanout_violations(bad_pkg, entrypoints=("__main__",))
            self.assertEqual(len(violations), 1)
            self.assertEqual(violations[0][0], "__main__")
            self.assertEqual(violations[0][1], architecture.MAX_INTERFACE_FANOUT + 1)

    def test_rejects_interface_non_facade_domain_imports(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = _write_pkg_files(
                Path(tmp) / "second_brain",
                {
                    "__init__.py": "",
                    "core/__init__.py": "",
                    "core/api.py": "",
                    "core/citations.py": "",
                    "core/storage.py": "",
                    "planning/__init__.py": "",
                    "planning/api.py": "",
                    "planning/plan_core.py": "",
                    "interfaces/__init__.py": "",
                    "interfaces/web/__init__.py": "",
                    "interfaces/web/ok.py": (
                        "from ...core import api as core\n"
                        "from ...core.citations import line_ref\n"
                        "from ...planning import api as planning\n"
                    ),
                    "interfaces/cli/__init__.py": "",
                    "interfaces/cli/bad.py": (
                        "from ...core import storage\n"
                        "from ...planning import plan_core\n"
                    ),
                },
            )
            self.assertEqual(
                architecture.find_interface_non_facade_imports(pkg),
                [
                    ("interfaces.cli.bad", "core.storage"),
                    ("interfaces.cli.bad", "planning.plan_core"),
                ],
            )

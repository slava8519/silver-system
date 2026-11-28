from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from tools import build_package, codex_admin


class CodexAdminTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        bundle = tempfile.TemporaryDirectory()
        cls.addClassCleanup(bundle.cleanup)
        package = Path(bundle.name).resolve()
        cls.helper = package / "scripts/codex_vault.py"
        cls.helper.parent.mkdir()
        for filename in ("codex_vault.py", "codex_admin.py"):
            shutil.copyfile(build_package.ROOT / "tools" / filename, cls.helper.parent / filename)
        build_package.build_package(build_package.ROOT, package / "runtime/second-brain.zip")

    def setUp(self):
        case = tempfile.TemporaryDirectory()
        self.addCleanup(case.cleanup)
        self.scratch = Path(case.name).resolve()
        self.vault = self.scratch / "Мой проект"
        self.env = {**os.environ, "HOME": str(self.scratch), "USERPROFILE": str(self.scratch),
                    "CODEX_HOME": str(self.scratch / "codex"), "SECOND_BRAIN_PARENT_STDIN": "1"}
        self.run_dir = self.scratch / ".second-brain/run"

    def helper_call(self, command, root=None, success=True):
        args = [sys.executable, "-I", "-B", str(self.helper), command]
        if root is not None:
            args.append(str(root))
        result = subprocess.run(args, cwd=self.scratch, env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode == 0, success, (result.stdout, result.stderr))
        return json.loads(result.stdout)

    def launch_cli(self, vault, port=0, argument=None):
        process = subprocess.Popen([sys.executable, "-B", "-m", "second_brain", "--vault", argument or str(vault),
                                    "work", "--port", str(port)], cwd=vault / ".runtime",
                                   env={**self.env, "SECOND_BRAIN_PARENT_STDIN": "0"},
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
        def cleanup():
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=8)
            process.stdout.close()
        self.addCleanup(cleanup)
        origin = process.stdout.readline().strip()
        self.assertRegex(origin, r"^http://127\.0\.0\.1:\d+/$")
        return int(origin.rsplit(":", 1)[1][:-1])

    def stop_created(self, port):
        # The launching helper has exited. Use only this fixture's key and require its exact root.
        client = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            client.request("GET", "/api/planning-vault")
            info = json.load(client.getresponse())
            self.assertEqual(Path(info["root"]), self.vault)
            key = (self.run_dir / (info["workControl"] + ".key")).read_text()
            message = f"stop:{info['workControl']}:{port}:{info['binding']}".encode("ascii")
            proof = hmac.digest(bytes.fromhex(key), message, "sha256").hex()
            payload = json.dumps({"instance": info["workControl"], "proof": proof})
            client.request("POST", "/api/work/stop", payload,
                           {"Content-Type": "application/json", "X-Brain-Vault": info["binding"]})
            self.assertEqual(json.load(client.getresponse()), {"stopping": True})
        finally:
            client.close()
        end = time.monotonic() + 5
        while (self.run_dir / (info["workControl"] + ".key")).exists() and time.monotonic() < end:
            time.sleep(0.05)

    def test_parallel_detached_start_uses_the_selected_vault_and_preserves_a_foreign_server(self):
        other = self.scratch / "Другое хранилище"
        self.helper_call("create", other)
        self.helper_call("create", self.vault)
        foreign = self.launch_cli(other)
        config = self.vault / ".obsidian/plugins/obsidian-gantt/data.json"
        config.write_text(json.dumps({"port": foreign}))
        # Even a cached port that has since been reused by another vault must be verified.
        binding = hashlib.sha256(str(self.vault).encode()).hexdigest()
        (self.run_dir / (binding + ".open")).write_text(str(foreign))
        with ThreadPoolExecutor(max_workers=3) as workers:
            results = list(workers.map(lambda _: self.helper_call("open-admin"), range(3)))
        ports = {item["port"] for item in results}
        for port in ports - {foreign}:
            self.addCleanup(self.stop_created, port)
        self.assertEqual(len(ports), 1)
        port, = ports
        self.assertNotEqual(port, foreign)
        self.assertEqual(sum(result["started"] for result in results), 1)
        self.assertTrue(all(result["url"] == f"http://127.0.0.1:{port}/" for result in results))
        self.assertTrue(codex_admin.serves_vault(foreign, other))
        self.assertTrue(codex_admin.serves_vault(port, self.vault))
        self.assertFalse(self.helper_call("open-admin", self.vault)["started"])
        response = self.helper_call("open-admin", other)
        self.assertFalse(response["started"])
        self.assertEqual(response["port"], foreign)
        self.assertEqual(self.helper_call("open-admin")["port"], port)

    def test_reuses_registered_cli_ephemeral_and_old_explicit_port(self):
        self.helper_call("create", self.vault)
        with socket.socket() as available:
            available.bind(("127.0.0.1", 0))
            chosen = available.getsockname()[1]
        port = self.launch_cli(self.vault, chosen)
        marker, = self.run_dir.glob("*.endpoint")
        registered = list(codex_admin.registered_ports(self.run_dir, hashlib.sha256(str(self.vault).encode()).hexdigest()))
        self.assertEqual(registered, [str(port)])
        result = self.helper_call("open-admin", self.vault)
        self.assertEqual((result["port"], result["started"]), (port, False))
        # The previous runtime published only an instance key. Simulate it before the first plugin visit.
        marker.unlink()
        cache, = self.run_dir.glob("*.open")
        cache.unlink()
        if os.name == "posix" or shutil.which("powershell.exe"):
            self.assertIn(str(port), list(codex_admin.legacy_cli_ports(self.vault)))
            result = self.helper_call("open-admin", self.vault)
            self.assertEqual((result["port"], result["started"]), (port, False))

    def test_propagates_child_startup_failure_and_never_initializes_unselected_folder(self):
        error = self.helper_call("open-admin", success=False)
        self.assertIsNone(error["vault"])
        self.assertIn("хранилищ", error["error"])
        self.assertIn("подключённое", self.helper_call("open-admin", self.vault, success=False)["error"])
        self.assertFalse(self.vault.exists())
        self.helper_call("create", self.vault)
        (self.vault / ".runtime/second_brain/__main__.py").write_text("import sys; sys.exit('fixture failed to start')\n")
        self.assertIn("fixture failed to start", self.helper_call("open-admin", success=False)["error"])

    def test_old_work_port_zero_is_identified_by_its_own_listening_socket(self):
        self.helper_call("create", self.vault)
        other = self.scratch / "Другой проект"
        self.helper_call("create", other)
        other_port = self.launch_cli(other)
        port = self.launch_cli(self.vault, argument="..")
        # A real work --port 0 for each vault, with only the instance keys available to the client.
        for endpoint in self.run_dir.glob("*.endpoint"):
            endpoint.unlink()
        ports = list(codex_admin.legacy_cli_ports(self.vault))
        self.assertIn(str(port), ports)
        self.assertNotIn(str(other_port), ports)
        result = self.helper_call("open-admin", self.vault)
        self.assertEqual((result["port"], result["started"]), (port, False))
        self.assertTrue(codex_admin.serves_vault(other_port, other))

    def test_identity_requires_work_mode_and_matching_binding(self):
        binding = hashlib.sha256(str(self.vault).encode()).hexdigest()
        for data, expected in (({"root": str(self.vault), "binding": binding, "workspaceEmbed": True}, True),
                               ({"root": str(self.vault), "binding": binding, "workspaceEmbed": False}, False),
                               ({"root": str(self.vault), "binding": binding}, False),
                               ({"root": str(self.vault), "binding": "0" * 64, "workspaceEmbed": True}, False)):
            with self.subTest(data=data), patch.object(http.client, "HTTPConnection") as client:
                response = client.return_value.getresponse.return_value
                response.status = 200
                response.read.return_value = json.dumps(data).encode()
                self.assertEqual(codex_admin.serves_vault(1234, self.vault), expected)


if __name__ == "__main__":
    unittest.main()

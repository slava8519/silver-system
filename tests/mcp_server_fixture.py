import json
from pathlib import Path
import tempfile
import unittest
from second_brain.core import storage

EXPECTED_TOOLS = [
    "vault_overview",
    "context_bundle",
    "vault_search",
    "read_lines",
    "record_get",
    "record_write",
    "record_lifecycle",
    "inbox_manage",
    "people_manage",
    "project_updates",
    "plan_gantt",
    "task_manage",
    "okr_manage",
    "report_manage",
    "vault_check",
    "inbox_read",
    "people_read",
    "plan_read",
    "okr_read",
    "report_read",
    "vault_inspect",
    "ops_undo",
    "draft_manage",
    "personalization_read",
    "personalization_manage",
    "open_web",
]


def _rpc(proc, msg_id, method, params=None):
    payload = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        payload["params"] = params
    proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    assert line, f"EOF waiting for response to {method}"
    return json.loads(line)


def _notify(proc, method, params=None):
    payload = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        payload["params"] = params
    proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
    proc.stdin.flush()

class MCPServerFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve() / "Vault"
        storage.initialize(self.root, language="en")

    def tearDown(self):
        self._tmp.cleanup()

    def _call_helper(self, server):
        def call(name, arguments=None, *, expect_error=False):
            res = server.call_tool(name, arguments or {})
            self.assertEqual(res["isError"], expect_error, res)
            if not expect_error:
                self.assertIn("structuredContent", res)
                self.assertEqual(json.loads(res["content"][0]["text"]), res["structuredContent"])
                return res["structuredContent"]
            return res["content"][0]["text"]

        return call

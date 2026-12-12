from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from second_brain import mcp_server
from second_brain.core import storage



class Stage3AnalyticsFixture(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name))
        self.dir_it_path = storage.create(self.root, "direction", "ИТ-проекты")
        self.dir_personal_path = storage.create(self.root, "direction", "Личное")
        self.dir_perfume_path = storage.create(self.root, "direction", "Парфюмерия")
        self.dir_it = storage.read_record(self.dir_it_path)["id"]
        self.dir_personal = storage.read_record(self.dir_personal_path)["id"]
        self.dir_perfume = storage.read_record(self.dir_perfume_path)["id"]
        self.mcp = mcp_server.SecondBrainMCPServer(self.root)

    def _source(self, path: Path, quote: str) -> dict:
        lines = path.read_text(encoding="utf-8").splitlines()
        line = next(i + 1 for i, text in enumerate(lines) if quote in text)
        return {"path": path.relative_to(self.root).as_posix(), "line": line, "quote": quote}

    def _mcp(self, name: str, args: dict) -> dict:
        resp = self.mcp.call_tool(name, args)
        self.assertFalse(resp.get("isError"), f"MCP tool {name} failed: {resp}")
        return resp["structuredContent"]

    def _complete_task(self, task_id: str, date: str, reason: str = "Выполнено"):
        prev = self._mcp("task_manage", {"action": "schedule", "id": task_id, "field": "completed", "value": date, "actor": "manual", "reason": reason})
        self._mcp("task_manage", {
            "action": "schedule", "id": task_id, "field": "completed", "value": date,
            "actor": "manual", "reason": reason, "revision": prev["revision"],
        })

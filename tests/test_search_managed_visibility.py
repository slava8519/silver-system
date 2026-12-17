"""Saved excerpts in cards must obey today's permissions, including previously indexed hits."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from second_brain.core import storage
from second_brain.inbox.api import Batch
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.planning.api import Gantt, Planning
from second_brain.project_records.api import read_updates, write_update
from second_brain.search import api as search, candidate_visibility


class ManagedSearchVisibilityTests(TestCase):
    marker = "СкрытаяПартия"
    day = "2026-03-10"
    quote = f"{day}. {marker} принята."

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name).resolve() / "Vault")
        self.raw = self.quote.encode()
        self.digest = sha256(self.raw).hexdigest()
        name = f"Sources/Originals/{self.digest}.txt"
        (self.root / name).write_bytes(self.raw)
        self.reference = dict(path=name, line=1, quote=self.quote)
        self.direction = storage.read_record(storage.create(self.root, "direction", "Парфюмерия"))["id"]
        target = storage.create(self.root, "project", "Выпуск", "Общая отметка.", direction=self.direction)
        self.relative = target.relative_to(self.root).as_posix()
        self.project = storage.read_record(target)["id"]
        row = read_updates(self.root, self.project)
        for field in ("brief", "desk", "event"):
            row = write_update(self.root, self.project, field=field, text=self.quote, sources=[self.reference],
                               revision=row["revision"], date=self.day if field == "event" else None)

    def restrict(self) -> None:
        path = "Inbox/Протокол.txt"
        (self.root / path).write_bytes(self.raw)
        Batch(self.root).apply(dict(path=path, revision=self.digest,
                                    actions=[dict(kind="context", line=1, quote=self.quote, personal=True)]))

    def test_exact_coordinates_across_cold_and_warm_search_and_mcp_lines(self) -> None:
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        args = dict(query=self.marker, history="include", hits_per_file=10)
        before = server.call_tool("vault_search", args)["structuredContent"]
        self.assertIn(self.marker, str(before["items"]))
        path = self.root / self.relative
        data = path.read_bytes()
        numbers = [n for n, line in enumerate(data.decode().splitlines(), 1) if self.marker in line]
        self.assertEqual(len(numbers), 3)
        self.restrict()
        for cold in (False, True):
            with self.subTest(cold=cold):
                if cold:
                    (self.root / ".second-brain/search.sqlite3").unlink()
                shown = server.call_tool("read_lines", dict(path=self.relative, start=1, end=200))["structuredContent"]
                self.assertNotIn(self.marker, shown["text"])
                self.assertIn("Общая отметка.", shown["text"])
                self.assertEqual(shown["totalLines"], len(data.decode().splitlines()))
                for n in numbers:
                    self.assertIn(f"{n}: […]", shown["text"])
                    self.assertEqual(search.fragment(self.root, self.relative, n, n), "[…]")
                result = server.call_tool("vault_search", args)["structuredContent"]
                self.assertEqual(result["items"], [])
                self.assertEqual(result["totalMatching"], 0)
                for history in (False, True):
                    self.assertFalse(search.search(self.root, self.marker, history=history))
                self.assertEqual(path.read_bytes(), data)

    def test_filter_precedes_pagination_and_checks_only_matching_cards_once(self) -> None:
        for i in range(3):
            storage.create(self.root, "note", f"Сосед {i}", "Общая отметка.")
        storage.create(self.root, "project", "Вне выборки", "Другой текст.")
        self.restrict()
        search.rebuild(self.root)
        options = dict(history="include", hits_per_file=1, scopes=["project", "note"])
        query = self.marker + " OR отметка"
        with patch.object(candidate_visibility, "document_text", wraps=candidate_visibility.document_text) as read:
            whole = search.unified_search_page(self.root, query, **options)
        self.assertEqual([call.args[1] for call in read.call_args_list], [self.relative])
        self.assertEqual(whole["totalMatching"], 4)
        self.assertNotIn(self.marker, str(whole))
        self.assertIn(self.relative, [row["path"] for row in whole["items"]])
        pages = [search.unified_search_page(self.root, query, offset=i, limit=2, **options) for i in (0, 2)]
        self.assertEqual([page["totalMatching"] for page in pages], [4, 4])
        self.assertEqual([page["truncated"] for page in pages], [True, False])
        self.assertEqual(pages[0]["items"] + pages[1]["items"], whole["items"])

    def test_task_event_redacted_without_masking_independent_public_text(self) -> None:
        task = Planning(self.root).create_task("Передать", project=self.project)
        Gantt(self.root).edit(dict(id=task["id"], field="latest", actor="ai", date=self.day,
                                   revision=task["revision"], sources=[self.reference], text=self.quote))
        options = dict(scopes=["task"], history="include")
        hit, = search.unified_search(self.root, self.marker, **options)
        self.restrict()
        self.assertFalse(search.unified_search(self.root, self.marker, **options))
        result = search.read_lines(self.root, hit["path"], 1, 200)
        self.assertIn("Передать", result["text"])
        self.assertNotIn(self.marker, result["text"])
        self.assertEqual(result["text"].splitlines()[hit["start"] - 1], "[…]")
        note = storage.create(self.root, "note", "Самостоятельная запись", self.marker)
        public, = search.unified_search(self.root, self.marker)
        self.assertEqual(public["path"], note.relative_to(self.root).as_posix())

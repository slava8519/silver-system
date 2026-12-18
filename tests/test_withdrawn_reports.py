"""Published Markdown must observe withdrawn access without editing an issued file."""

from __future__ import annotations

from hashlib import sha256

from second_brain.core import storage
from second_brain.core.citations import line_ref
from second_brain.inbox.api import Batch
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.okr.api import KeyResults
from second_brain.planning.api import Cycles, GanttReport, Planning
from second_brain.project_records.api import read_updates, write_update
from second_brain.reports import report_sources
from second_brain.search.api import WorkspaceQuery
from second_brain.search.source_visibility import redact_report

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class WithdrawnReports(MCPServerFixture):
    def test_withdrawn_week_and_month_share_only_permitted_lines(self) -> None:
        day = "2026-03-19"
        marker = "НомерФлакона"
        text = f"{day}. {marker} утверждён."
        public = "Доставка согласована."
        data = (text + "\n" + public).encode()
        digest = sha256(data).hexdigest()
        relative = f"Sources/Originals/{digest}.txt"
        (self.root / relative).write_bytes(data)
        private_ref = dict(path=relative, line=1, quote=text)
        shared_ref = dict(path=relative, line=2, quote=public)
        direction = storage.read_record(storage.create(self.root, "direction", "Парфюмерия"))["id"]
        project = storage.read_record(storage.create(self.root, "project", "Флаконы", direction=direction))["id"]
        revision = read_updates(self.root, project)["revision"]
        write_update(self.root, project, revision=revision, field="event", text=text, date=day, sources=[private_ref])
        plans = Planning(self.root)
        plan = plans.create_plan("Поставка")["id"]
        plans.add_task(plan, plans.create_task("Получить", project=project)["id"])
        okr = KeyResults(self.root)
        goal = okr.create_objective("Выпуск", plan_id=plan, direction=direction)
        kr = okr.create("Упаковка", objective_id=goal["id"], unit="шт.", target=10)
        reports = GanttReport(self.root, legacy=True)
        draft = reports.view(plan, day)
        edit = reports.edit(plan, day, draft["revision"], [
            dict(resultId=kr["id"], month=day[:7], field=field, text=ref["quote"], sources=[ref])
            for field, ref in [("done", private_ref), ("plan", shared_ref)]
        ], actor="ai")
        saved = reports.save(plan, day, edit["revision"])
        cycles = Cycles(self.root)
        cycles.close(plan, cycles.preview(plan)["revision"])
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        call = self._call_helper(server)
        week = call("report_manage", dict(action="weekly_review", plan_id=plan, save=True,
                                          start=day, end=day, timezone="UTC"))
        month = self.root / saved["snapshots"][0]["path"]
        originals = {path: path.read_text() for path in (month, self.root / week["path"])}
        project_lines = storage.find_record(self.root, project).read_text().splitlines()
        number = next(n for n, row in enumerate(project_lines, 1) if marker in row)
        link = dict(id=project, line=number, ref=line_ref(project_lines[number - 1]))
        reader = WorkspaceQuery(self.root)
        self.assertIn(marker, str(reader.open_citation(link)[1]))
        saved_source, = report_sources.verify(self.root, [
            dict(path=storage.find_record(self.root, project).relative_to(self.root).as_posix(), line=number)
        ])
        self.assertIn(marker, str(report_sources.resolve(self.root, saved_source, "", context=True)))
        for path, raw in originals.items():
            self.assertIn(marker, raw)
            self.assertEqual(redact_report(self.root, path, raw), raw)
        self.assertIn(marker, str(call("vault_search", dict(query=marker))))
        incoming = "Inbox/Письмо.txt"
        (self.root / incoming).write_bytes(data)
        Batch(self.root).apply(dict(path=incoming, revision=digest, actions=[
            dict(kind="context", line=1, quote=text, personal=True), dict(kind="context", line=2, quote=public)]))
        with self.assertRaises(storage.ConflictError):
            reader.open_citation(link)
        self.assertNotIn(marker, str(report_sources.resolve(self.root, saved_source, "", context=True)))
        self.assertNotIn(marker, str(call("vault_search", dict(query=marker))))
        for path, raw in originals.items():
            safe = redact_report(self.root, path, raw)
            shown = call("read_lines", dict(path=path.relative_to(self.root).as_posix(), start=1, end=100))
            self.assertNotIn(marker, str(shown))
            self.assertNotIn(marker, safe)
            self.assertEqual(len(safe.splitlines()), len(raw.splitlines()))
            if path == month:
                self.assertIn(public, safe)
                self.assertNotIn(marker, redact_report(self.root, path, raw + "broken"))
            self.assertEqual(path.read_text(), raw)

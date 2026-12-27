"""Reviewed Inbox evidence on work and project cards. Quoted speakers are distinct from the writer."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile

from examples.planning_vault import create_examples
from second_brain.core import state_store, storage
from second_brain.inbox.api import Capture, Inbox, extract_inbox_text
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.okr.api import Progress

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class InboxWorkEvidenceTests(MCPServerFixture):
    day = "2026-04-15"
    header = "Дата приёмки 15.04.2026"

    def setUp(self):
        super().setUp()
        create_examples(self.root)  # All three directions and their records from examples/scenarios.json.
        self.examples = {record["title"]: record for _, record in storage.iter_records(self.root)}
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        self.call = self._call_helper(server)

    def work(self, example, project, task, initial=50):
        seed = self.examples[example]
        if seed["type"] == "project":
            action = dict(action="edit", id=seed["id"], revision=seed["revision"])
        else:
            action = dict(action="create", type="project", title=project, direction=seed["direction"],
                          body=seed["body"])
        parent = self.call("record_write", dict(action, status="В работе"))
        row = self.call("task_manage", dict(action="create", title=task, project=parent["id"]))
        manual = Progress(self.root).set_readiness(
            row["id"], revision=row["revision"], value=initial, kind="estimate", date="2026-04-14",
            actor="manual", from_gantt=True, reason="Оценка на начало работы.",
        )
        self.assertEqual(manual["readiness"]["value"], str(initial))
        return seed["direction"], parent, manual

    def snapshot(self, *exclude):
        omitted = {self.root / item["path"] for item in exclude}
        omitted.update(state_store.state_path(self.root, item["type"], item["id"]) for item in exclude)
        return {p: p.read_bytes() for folder in ("Projects", "Tasks", "Directions", "Notes",
                                                "Settings/State/tasks", "Settings/State/projects")
                for p in (self.root / folder).rglob("*") if p.is_file() and p not in omitted}

    def screenshot(self, text):
        image = b"\x89PNG\r\n\x1a\nsynthetic-image"
        uploaded = Capture(self.root).save_file("chat.png", image)

        def extract(path, *, max_pages):
            self.assertEqual(path.read_bytes(), image)
            return {"extractor": "synthetic-ocr", "totalPages": 1, "truncated": False,
                    "pages": [{"page": 1, "method": "vision", "text": text}]}

        sidecar = extract_inbox_text(self.root, uploaded["path"], extractor_fn=extract)
        self.assertEqual(sidecar["sourceSha256"], sha256(image).hexdigest())
        return self.transcript(uploaded, image, sidecar)

    def document(self, text):
        data = BytesIO()
        with ZipFile(data, "w") as archive:
            paragraphs = "".join(f"<w:p><w:r><w:t>{s}</w:t></w:r></w:p>" for s in text.splitlines())
            archive.writestr("word/document.xml",
                             '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                             f"<w:body>{paragraphs}</w:body></w:document>")
        uploaded = Capture(self.root).save_file("protocol.docx", data.getvalue())
        sidecar = self.call("inbox_manage", dict(action="extract_text", path=uploaded["path"]))
        self.assertEqual(sidecar["extractor"], "python-docx")
        return self.transcript(uploaded, data.getvalue(), sidecar)

    def transcript(self, uploaded, raw, sidecar):
        preview = self.call("inbox_read", dict(action="read", path=sidecar["path"], limit=30))
        lines = [row["text"] for row in preview["lines"]]
        self.assertIn(f'source_sha256: "{uploaded["revision"]}"', lines)
        self.assertIn(f'source_attachment: "{uploaded["path"]}"', lines)
        # Use the reviewed lines in the standard attachment workflow, retaining the original bytes.
        transcript = "\n".join(lines[lines.index(self.header):])
        receipt = self.call("inbox_manage", dict(action="apply", path=uploaded["path"], revision=uploaded["revision"],
                            actions=[dict(kind="transcript", line=0, quote="", text=transcript)]))
        self.assertEqual(Inbox(self.root).attachment(receipt["source"]["id"])[1], raw)
        return receipt["transcript"]["path"], uploaded["revision"]

    def review(self, work, channel, quote):
        area, project, task = work
        text = f"{self.header}\n{quote}"
        attachment = None
        if channel == "Скриншот":
            path, attachment = self.screenshot(text)
        elif channel == "DOCX":
            path, attachment = self.document(text)
        else:
            path = self.call("inbox_manage", dict(action="capture_text", title=channel, text=text))["path"]
        page = self.call("inbox_read", dict(action="read", path=path))
        numbers = {row["text"]: row["n"] for row in page["lines"]}
        date = dict(line=numbers[self.header], quote=self.header)
        event = dict(kind="project_event", direction=area, project=project["id"], rule_revision=None,
                     expected_revision=project["revision"], line=numbers[quote], quote=quote, date=self.day,
                     sources=[date], summary=quote, targets=[dict(kind="task", id=task["id"],
                                                                revision=task["revision"], summary=quote)])
        return dict(action="apply", path=path, revision=page["revision"],
                    actions=[dict(kind="context", **date), event]), attachment

    def cards(self, project, task):
        return (self.call("project_updates", dict(action="read", id=project["id"], compact=False)),
                self.call("plan_read", dict(action="task_show", task_id=task["id"], compact=False)))

    def check_reassessment(self, project, row, parent, value, reason):
        event, = row["latest"]
        source = event["sources"][0]
        request = dict(action="readiness", id=row["id"], actor="ai", kind="estimate", value=value,
                       date=self.day, reason=reason, revision=row["revision"], source=source)
        saved = self.call("task_manage", request)
        self.assertNotEqual(saved["revision"], row["revision"])
        self.assertEqual(self.call("task_manage", request), saved)
        self.assertEqual(self.call("task_manage", dict(request, revision=saved["revision"])), saved)
        history = self.call("task_manage", dict(action="readiness", id=row["id"]))
        current, previous = history["items"]
        self.assertEqual(history["revision"], saved["revision"])
        self.assertEqual(previous, row["readiness"])
        self.assertEqual(current, saved["readiness"])
        self.assertEqual(current["workEventId"], event["id"])
        self.assertLess(previous["recordedAt"], current["recordedAt"])
        self.assertEqual((current["value"], current["date"], current["kind"]), (str(value), self.day, "estimate"))
        self.assertEqual((current["actor"], current["ownerConfirmed"], current["reason"]), ("ai", False, reason))
        for key in ("id", "path", "line", "ref", "quote"):
            self.assertEqual(current["source"][key], source[key])
        unchanged, after = self.cards(project, row)
        self.assertEqual(unchanged, parent)
        self.assertEqual(after["readiness"], current)
        self.assertEqual(after["latest"], row["latest"])
        self.assertIsNone(after["completed"])
        self.assertIsNone(after.get("resolution"))
        # A fresh revision cannot make the same event new after another manual edit.
        corrected = Progress(self.root).set_readiness(
            row["id"], revision=saved["revision"], value=value - 5, kind="estimate", date=self.day,
            actor="manual", from_gantt=True, reason="Уточнение после сверки результата.",
        )
        before = self.snapshot()
        self.call("task_manage", dict(request, revision=corrected["revision"]), expect_error=True)
        self.assertEqual(self.snapshot(), before)
        journal = self.call("task_manage", dict(action="readiness", id=row["id"]))
        self.assertEqual(journal["items"], [corrected["readiness"], current, previous])
        self.assertEqual(journal["readiness"]["actor"], "manual")
        self.assertLess(current["recordedAt"], journal["readiness"]["recordedAt"])

    def test_scoped_acceptance_from_mail_chat_screenshot_and_document(self):
        cases = (
            (self.work("Переезд базы заказов", None, "Проверить восстановление базы", 50), "Письмо",
             "Заказчик в письме — принимаю восстановление из копии. Остаётся сверка заказов.",
             80, "База восстановлена, ещё нужно сверить заказы."),
            (self.work("Памятка для поездок", "Сборы в поездку", "Забрать дорожный набор", 25), "Переписка",
             "Владелец в чате — забрал весь дорожный набор вместе с запасным ключом в синем чехле.",
             100, "Набор получен полностью. Другие сборы в поездку продолжаются."),
            (self.work("Проба № 3", "Разработка аромата", "Сравнить кедровые пробы", 30), "Скриншот",
             "Участник команды в чате — сравнили кедровые пробы через два часа. Принимаю первый этап.",
             60, "Сравнение через два часа проведено, впереди суточная проверка."),
            (self.work("Памятка для поездок", "Ремонт квартиры", "Установить двери", 35), "DOCX",
             "Two interior doors installed. One door remaining.",
             65, "Установлены две двери из трёх, остаётся монтаж третьей и проверка."),
        )
        for work, channel, quote, value, reason in cases:
            with self.subTest(channel=channel):
                _, project, task = work
                neighbours = self.snapshot(project, task)
                request, attachment = self.review(work, channel, quote)
                receipt = self.call("inbox_manage", request)
                self.assertEqual(receipt["triage"], [])
                self.assertEqual(receipt["check"]["status"], "ok")
                self.assertEqual(receipt["applied"][0]["dateBasis"], "additional")
                self.assertEqual((receipt["sync"]["cards"], receipt["sync"]["needsReview"]), (2, 0))
                self.assertLess(len(json.dumps(receipt, ensure_ascii=False).encode()), 4000)
                source = receipt["source"]
                self.assertEqual(source["id"], request["revision"])
                original = self.call("inbox_read", dict(action="original", source_id=source["id"]))
                self.assertEqual(original.get("attachmentId"), attachment)
                self.assertEqual(original["path"], source["path"])
                lines = {row["n"]: row["text"] for row in original["lines"]}
                parent, row = self.cards(project, task)
                for card, field in ((parent, "events"), (row, "latest")):
                    event, = card[field]
                    self.assertEqual((event["text"], event["date"], event["author"]), (quote, self.day, "ai"))
                    self.assertEqual(card["brief"]["text"], quote)
                    self.assertEqual([s["quote"] for s in event["sources"]], [quote, self.header])
                    for ref in event["sources"]:
                        self.assertEqual((ref["id"], ref["path"]), (source["id"], source["path"]))
                        self.assertEqual(lines[ref["line"]], ref["quote"])
                self.assertIsNone(row["completed"])
                self.assertIsNone(row.get("resolution"))
                self.assertEqual(row["readiness"], task["readiness"])
                self.assertEqual((row["readiness"]["actor"], row["readiness"]["origin"]), ("manual", "gantt"))
                self.assertEqual(receipt, self.call("inbox_manage", request))
                self.assertEqual((parent, row), self.cards(project, task))
                self.check_reassessment(project, row, parent, value, reason)
                corrected = self.snapshot()
                self.assertEqual(receipt, self.call("inbox_manage", request))
                self.assertEqual(corrected, self.snapshot())
                self.assertEqual(neighbours, self.snapshot(project, task))
                record = storage.read_record(self.root / project["path"])
                self.assertEqual(record["status"], "В работе")
                self.assertIsNone(record.get("resolution"))

    def test_second_report_of_the_same_result_cannot_displace_a_newer_manual_edit(self):
        work = self.work("Проба № 3", "Сравнение проб", "Сверить образцы", 10)
        area, project, task = work
        args, _ = self.review(work, "Переписка", "Первый образец проверили на коже.")
        initial = self.call("inbox_manage", args)
        parent, row = self.cards(project, task)
        Progress(self.root).set_readiness(task["id"], revision=row["revision"], value=40, kind="estimate",
                                          date=self.day, actor="manual", from_gantt=True, reason="Учтена первая проба.")
        quote = "Подтверждаю результат кожного теста первой пробы."
        second = self.call("inbox_manage", dict(action="capture_text", title="Письмо", text=quote))
        context = dict(kind="context", line=1, quote=quote, direction=area, rule_revision=None,
                       expected_revision=parent["revision"], targets=[dict(kind="task", id=task["id"])],
                       same_as=dict(source_id=initial["source"]["id"], event_id=initial["applied"][0]["eventId"]))
        self.call("inbox_manage", dict(action="apply", path=second["path"], revision=second["revision"],
                                       actions=[context]))
        parent, updated = self.cards(project, task)
        event, = updated["latest"]
        self.assertEqual(event["id"], row["latest"][0]["id"])
        self.assertEqual(event["sources"][-1]["quote"], quote)
        self.assertEqual(len(parent["events"]), 1)
        before = self.snapshot()
        for source in (event["sources"][0], event["sources"][-1]):
            self.call("task_manage", dict(action="readiness", id=task["id"], revision=updated["revision"],
                      kind="estimate", actor="ai", date=self.day, value=45, reason="Проверена одна проба.",
                      source=source), expect_error=True)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(updated["readiness"]["value"], "40")

    def test_unsupported_date_or_disputed_interpretation_stays_in_review(self):
        work = self.work("Памятка для поездок", "Квартира", "Сверить план")
        before = self.cards(*work[1:])
        for channel, quote in (("Письмо", "Заказчик принимает только план кухни."),
                               ("Скриншот", "В чате неясно, принят ли план кухни.")):
            with self.subTest(channel=channel):
                request, _ = self.review(work, channel, quote)
                event = request["actions"][-1]
                if channel == "Письмо":
                    event["date"] = "2026-04-16"
                else:
                    request["actions"].append(dict(event, text="План кухни принят."))
                receipt = self.call("inbox_manage", request)
                self.assertEqual(receipt["applied"], [])
                self.assertEqual(len(receipt["triage"]), 1)
                self.assertEqual(before, self.cards(*work[1:]))

    def test_screenshot_transcript_revision_and_archived_image_are_checked_separately(self):
        work = self.work("Запуск кабинета поддержки", None, "Сверить отчёт")
        before = self.cards(*work[1:])
        quote = "Заказчик в чате — принимаю только первый раздел отчёта."
        request, digest = self.review(work, "Скриншот", quote)
        transcript = self.root / request["path"]
        transcript.write_text(transcript.read_text(encoding="utf-8").replace(quote, "Весь отчёт принят."),
                              encoding="utf-8")
        self.call("inbox_manage", request, expect_error=True)
        self.assertEqual(before, self.cards(*work[1:]))
        inbox = Inbox(self.root)
        image, _ = inbox.attachment(digest)
        image.write_bytes(b"replaced")
        with self.assertRaises(storage.ConflictError):
            inbox.attachment(digest)

    def assess_event(self, work, day, text, value, *, accepted, manual_after_capture=False):
        area, project, task = work
        quote = f"{day}. {text}"
        incoming = self.call("inbox_manage", dict(action="capture_text", title="Сводка", text=quote))
        service = Progress(self.root)
        if manual_after_capture:
            service.set_readiness(task["id"], actor="manual", from_gantt=True, date=self.day, reason=f"Сверка за {day}.",
                                  value=35, kind="estimate", revision=service.readiness(task["id"])["revision"])
        parent, row = self.cards(project, task)
        event = dict(kind="project_event", direction=area, project=project["id"], line=1, quote=quote,
                     date=day, expected_revision=parent["revision"], rule_revision=None,
                     targets=[dict(kind="task", id=task["id"], revision=row["revision"])])
        receipt = self.call("inbox_manage", dict(action="apply", path=incoming["path"],
                            revision=incoming["revision"], actions=[event]))
        self.assertEqual(receipt["sync"]["needsReview"], 0)
        _, row = self.cards(project, task)
        record = next(
            item for item in row["latest"]
            if item.get("sources") and item["sources"][0]["quote"] == quote
        )
        args = dict(action="readiness", id=row["id"], actor="ai", kind="estimate", value=value, date=day,
                    revision=row["revision"], reason="Проверена часть объёма, осталась сверка.",
                    source=record["sources"][0])
        before = service.readiness(task["id"])
        self.call("task_manage", args, expect_error=not accepted)
        after = service.readiness(task["id"])
        if accepted:
            self.assertEqual(after["readiness"]["value"], str(value))
            self.assertEqual(after["readiness"]["workEventId"], record["id"])
            self.assertEqual(after["items"][1:], before["items"])
        else:
            self.assertEqual(before, after)

    def test_reverse_transitions_and_new_samples_differ_from_reworded_results(self):
        work = self.work("Переезд базы заказов", None, "Перенос между регионами", 10)
        self.assess_event(work, self.day, "Перенесли данные из Москвы в Казань.", 40, accepted=True)
        # Distinct work events accept any phrasing/rewording without semantic novelty blocking.
        for value, text in (
            (50, "Данные перенесли из Москвы в Казань."),
            (60, "Выполнена миграция данных Москва — Казань."),
            (65, "Список вариантов переноса."),
            (70, "Перенесли данные из Казани в Москву."),
        ):
            with self.subTest(text=text):
                self.assess_event(work, "2026-04-16", text, value, accepted=True)
        # Structural guards still reject reusing an already-used workEventId with a different % or older date.
        _, project, task = work
        _, row = self.cards(project, task)
        used_event = row["latest"][-1]
        before = Progress(self.root).readiness(task["id"])
        self.call("task_manage", dict(
            action="readiness", id=row["id"], actor="ai", kind="estimate", value=75, date="2026-04-16",
            revision=row["revision"], reason="Повтор использованного события.",
            source=used_event["sources"][0], work_event_id=used_event["id"],
        ), expect_error=True)
        self.assertEqual(Progress(self.root).readiness(task["id"]), before)

        work = self.work("Проба № 3", "Сравнение проб", "Сверить образцы", 10)
        for value, text in (
            (20, "Проверили образец 1."), (40, "Проверили образец 2."),
            (60, "Перевели пробу из проверки в работу."), (80, "Перевели пробу из работы в проверку."),
        ):
            self.assess_event(work, self.day, text, value, accepted=True)

    def test_unsourced_manual_entry_is_still_known_work(self):
        from second_brain.planning.api import Gantt

        work = self.work("Проба № 3", "Сравнение проб", "Сверить образцы", 10)
        task = work[-1]
        quote = "Проверили образец 1 на коже."
        row = Gantt(self.root).edit(dict(id=task["id"], field="latest", actor="manual", date=self.day,
                                         revision=task["revision"], text=quote))
        Progress(self.root).set_readiness(task["id"], actor="manual", from_gantt=True, date=self.day,
                                          reason="Пересмотрено.", value=35, kind="estimate", revision=row["revision"])
        # Same-day arrival captured before manual edit or earlier dated event is blocked by manual guard;
        # later arrival succeeds regardless of wording.
        self.assess_event(work, self.day, quote, 70, accepted=False, manual_after_capture=True)
        self.assess_event(work, "2026-04-14", "Проверили образец 0 на коже.", 70, accepted=False)
        self.assess_event(work, "2026-04-16", quote, 70, accepted=True)
        self.assess_event(work, "2026-04-17", "Проверили образец 2 на коже.", 80, accepted=True)

    def test_arrival_before_manual_edit_and_legacy_dates(self):
        work = self.work("Переезд базы заказов", None, "Сверить записи", 10)
        for day in (self.day, "2026-04-16"):
            self.assess_event(work, day, f"Сверили записи группы {day[-2:]}.", 70, accepted=False,
                              manual_after_capture=True)
        task = work[-1]["id"]
        _, readings = state_store.get_domain(self.root, "task", task, "readiness")
        for item in readings:
            item.pop("recordedAt")
        state_store.write_domain(self.root, "task", task, "readiness", readings)
        self.assess_event(work, "2026-04-14", "Проверили вторую группу.", 60, accepted=False)
        self.assess_event(work, self.day, "Проверили третью группу.", 70, accepted=False)
        self.assess_event(work, "2026-04-17", "Проверили четвёртую группу.", 80, accepted=True)

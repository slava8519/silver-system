"""One real Inbox path from new work to a correction, replay and compensation."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from unittest.mock import patch
import subprocess
import sys

from second_brain.core import storage
from second_brain.inbox.api import Batch, Routing, prepare_chunk, apply_chunk
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.people.api import People
from second_brain.planning.api import Planning, Gantt
from second_brain.projects.api import read_updates, period_events, write_update
from second_brain.vault.api import history_operation

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class HistoryRecoveryTests(MCPServerFixture):
    header = "Встреча 14 декабря 2026 г."
    event = "Утвердили план испытаний."
    extra = "Решили сверить результат завтра."
    day = "2026-12-14"

    def setUp(self):
        super().setUp()
        self.select("ИТ-проекты")
        self.batch = Batch(self.root)

    def select(self, name, *, direct=False):
        self.direction = storage.read_record(storage.create(self.root, "direction", name))["id"]
        self.rule = Routing(self.root).set_rule(self.direction, "Решения по работам.", ["event", "summary"], [],
                                                direction_fields=["event", "summary"])
        self.origin = (self.direction if direct else
                       storage.read_record(storage.create(self.root, "project", name, direction=self.direction))["id"])
        origin = {"direction": self.direction} if direct else {"project": self.origin}
        self.task = Planning(self.root).create_task("Проверить " + name, **origin)
        self.target = {"id": self.task["id"], "kind": "task", "summary": self.event}

    def plan(self, name, *, new=False):
        path = "Inbox/" + name + ".txt"
        (self.root / path).write_text("\n".join((self.header, self.event, self.extra, name)), encoding="utf-8")
        item = next(i for i in self.batch.pending() if i["path"] == path)
        card = read_updates(self.root, self.origin)
        action = dict(kind=card["type"] + "_event", line=2, quote=self.event, direction=self.direction,
                      rule_revision=self.rule["revision"], expected_revision=card["revision"])
        if self.origin != self.direction:
            action.update(project=self.origin)
        if new:
            action.update(date=self.day, sources=[{"line": 1, "quote": self.header}], targets=[self.target])
        return dict(path=path, revision=item["revision"], actions=[
            dict(kind="context", line=1, quote=self.header), action, dict(kind="context", line=3, quote=self.extra),
            dict(kind="context", line=4, quote=name),
        ])

    def old(self):
        result = self.batch.apply(self.plan("Архив"))
        source = result["revision"]
        entry = read_updates(self.root, self.origin)["events"][0]
        self.assertIsNone(entry["date"])
        self.assertFalse(Gantt(self.root).detail(self.task["id"])["latest"])
        actions = [
            dict(kind="date", card_id=self.origin, entry_id=entry["entryId"], date=self.day,
                 reason="Решение принято на встрече.", sources=[dict(line=1, quote=self.header)]),
            dict(kind="fact", event_id=result["applied"][0]["eventId"], source_id=source, targets=[self.target],
                 reason="Решение относится к этой работе."),
        ]
        return entry, actions

    def files(self):
        return {p.relative_to(self.root): p.read_bytes()
                for folder in ("Tasks", "Plans", "Projects", "Directions", "Settings/State", "Sources")
                for p in (self.root / folder).rglob("*") if p.is_file() and "history_corrections" not in p.parts}

    def history(self, action, **data):
        return history_operation(self.root, {"action": "history_" + action, **data})

    def private_observation(self, source, *, after=0):
        # Model a change in People after a shared receipt. Never copy a personal card to the stage.
        visits = 0

        def facts(service, *args, **kwargs):
            nonlocal visits
            if service.root == self.root:
                visits += 1
                if visits > after:
                    yield None, {}, [{"visibility": "personal", "sourceId": source, "line": 2, "quote": self.event}]

        return patch.object(People, "fact_cards", facts)

    def test_preview_apply_and_publication_check_current_visibility(self):
        _, actions = self.old()
        source = actions[1]["source_id"]
        preview = self.history("preview", actions=actions)
        before = self.files()
        with self.private_observation(source):
            blocked = self.history("preview", actions=actions)
            self.assertFalse(blocked["applicable"])
            self.assertNotIn(self.event, str(blocked))
            with self.assertRaises(storage.ConflictError):
                self.history("apply", request_id="changed", revision=preview["revision"], actions=actions)
        with self.private_observation(source, after=1), self.assertRaises(storage.ConflictError):
            self.history("apply", request_id="racing", revision=preview["revision"], actions=actions)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.history("preview", actions=actions)["revision"], preview["revision"])

    def test_resumed_secondary_projection_honors_personal_reclassification(self):
        plan = self.plan("Перезапуск", new=True)
        with patch("second_brain.inbox.intake_history.sync_intake", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                self.batch.apply(plan)
        with self.private_observation(plan["revision"]):
            saved = self.batch.apply(plan)
        self.assertEqual(saved["sync"]["needsReview"], 1)
        self.assertNotIn(self.event, str(saved["sync"]))
        self.assertEqual(Gantt(self.root).detail(self.task["id"])["latest"], [])

    def test_three_directions_match_recovery_and_fresh_reads(self):
        for index, name in enumerate(("ИТ-проекты", "Личная жизнь", "Парфюмерия")):
            if index:
                self.select(name, direct=index == 1)
            plan = self.plan(name, new=True)
            if index == 2:
                window = prepare_chunk(self.root, path=plan["path"])
                result = apply_chunk(self.root, chunk_id=window["chunkId"], default_context=True, actions=[{
                    "kind": "project_event", "target": self.origin, "line": 2, "anchor": "Утвердили план",
                    "sources": [{"line": 1, "quote": self.header}], "date": self.day, "targets": [self.target],
                }])
            else:
                result = self.batch.apply(plan)
                self.assertEqual(self.batch.apply(plan), result)
            self.assertEqual((result["sync"]["facts"], result["sync"]["cards"]), (1, 2), result)
            task = Gantt(self.root).detail(self.task["id"])
            self.assertEqual(task["brief"]["text"], self.event)
            event, = task["latest"]
            self.assertEqual((event["text"], event["date"], event["author"]), (self.event, self.day, "ai"))
            self.assertEqual([s["line"] for s in event["sources"]], [2, 1])
            period = period_events(self.root, start=self.day, end=self.day, direction=self.direction)
            self.assertEqual(period["total"], 1)
        self.assertEqual(self.history("sources", limit=1)["nextOffset"], 1)
        self.assertEqual(self.batch.pending(), [])

    def test_mcp_revision_replay_with_a_new_key_and_undo(self):
        entry, actions = self.old()
        prior = self.files()
        call = self._call_helper(SecondBrainMCPServer(self.root))
        preview = call("inbox_read", dict(action="history_preview", actions=actions, limit=1))
        self.assertEqual(self.files(), prior)
        self.assertTrue(preview["applicable"], preview)
        self.assertTrue(preview["truncated"])
        data = dict(action="history_apply", revision=preview["revision"], request_id="first", actions=actions)
        call("inbox_read", data, expect_error=True)
        self.assertEqual(self.files(), prior)
        result = call("inbox_manage", data)
        self.assertEqual(result, call("inbox_manage", data))
        self.assertEqual(result, self.history("receipt", request_id="first"))
        call("inbox_manage", dict(data, actions=actions[:1]), expect_error=True)
        saved, = read_updates(self.root, self.origin)["events"]
        for key in ("entryId", "author", "text", "updated"):
            self.assertEqual(entry[key], saved[key])
        self.assertEqual(saved["date"], self.day)
        self.assertEqual(len(saved["sources"]), 2)
        task = Gantt(self.root).detail(self.task["id"])
        self.assertEqual([item["date"] for item in task["latest"]], [self.day])
        self.assertEqual(task["brief"]["text"], self.event)
        current = self.files()
        again = self.history("preview", actions=actions)
        self.assertEqual(again["files"], [])
        self.assertFalse(self.history("apply", request_id="second", revision=again["revision"], actions=actions)["changed"])
        self.assertEqual(current, self.files())
        rev = result["revision"]
        undone = self.history("undo", request_id="first", revision=rev)
        self.assertEqual(undone["status"], "undone")
        self.assertEqual(self.history("undo", request_id="first", revision=rev), undone)
        self.assertEqual(prior, self.files())
        self.assertEqual(call("inbox_manage", data)["status"], "undone")

    def test_concurrent_apply_stale_preview_and_later_edit(self):
        _, actions = self.old()
        rev = self.history("preview", actions=actions)["revision"]
        target = self.root / self.task["path"]
        target.write_bytes(target.read_bytes() + b"\n")
        with self.assertRaises(storage.ConflictError):
            self.history("apply", request_id="old", revision=rev, actions=actions)
        rev = self.history("preview", actions=actions)["revision"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            one, two = pool.map(lambda _: self.history("apply", request_id="same", revision=rev, actions=actions), range(2))
        self.assertEqual(one, two)
        self.assertEqual(len(Gantt(self.root).detail(self.task["id"])["latest"]), 1)
        target.write_bytes(target.read_bytes() + b"\nManual edit\n")
        current = self.files()
        with self.assertRaises(storage.ConflictError):
            self.history("undo", request_id="same", revision=one["revision"])
        self.assertEqual(current, self.files())

    def test_failed_publication_recovers_before_retry(self):
        _, actions = self.old()
        rev = self.history("preview", actions=actions)["revision"]
        prior = self.files()
        replace = storage.replace_bytes

        def fail(path, before, after):
            if self.root in path.parents and "history_corrections" in path.parts:
                raise OSError("disk full")
            return replace(path, before, after)

        with patch.object(storage, "replace_bytes", side_effect=fail), self.assertRaises(OSError):
            self.history("apply", request_id="retry", revision=rev, actions=actions)
        self.assertEqual(self.files(), prior)
        self.assertFalse((self.root / ".second-brain-forecast-pending.json").exists())
        self.assertTrue(self.history("apply", request_id="retry", revision=rev, actions=actions)["changed"])

    def test_reviewed_context_does_not_reopen_questions_or_duplicate(self):
        _, actions = self.old()
        source = actions[1]["source_id"]
        row = dict(kind="context", source_id=source, direction=self.direction, line=3, quote=self.extra,
                   targets=[{"id": self.task["id"], "kind": "task"}], reason="Проверен ранее пропущенный шаг.")
        untouched = self.files()
        for bad in (dict(row, quote="Другая строка"), dict(row, line=2, quote=self.event),
                    dict(row, targets=[dict(self.target, actor="manual")]), dict(row, direction="unknown")):
            preview = self.history("preview", actions=[actions[0], bad])
            self.assertFalse(preview["applicable"])
            with self.assertRaises(ValueError):
                self.history("apply", request_id="blocked", revision=preview["revision"], actions=[actions[0], bad])
        self.assertEqual(untouched, self.files())
        preview = self.history("preview", actions=[row])
        self.history("apply", request_id="context", revision=preview["revision"], actions=[row])
        self.assertFalse(self.history("preview", actions=[row])["changed"])
        new, = Gantt(self.root).detail(self.task["id"])["latest"]
        self.assertEqual((new["text"], new["date"]), (self.extra, None))
        self.assertEqual(self.batch.pending(), [])
        self.assertEqual(self.batch.triage(), [])

    def test_stale_link_blocks_entire_recovery_group(self):
        _, actions = self.old()
        other = Planning(self.root).create_task("Смежная работа", project=self.origin)
        actions[1]["targets"].append({"kind": "task", "id": other["id"], "revision": "stale"})
        before = self.files()
        proposal = self.history("preview", actions=actions)
        self.assertFalse(proposal["applicable"], proposal)
        with self.assertRaises(storage.ConflictError):
            self.history("apply", request_id="stale-link", revision=proposal["revision"], actions=actions)
        self.assertEqual(self.files(), before)

    def test_explicit_skip_and_personal_context_are_excluded(self):
        plan = self.plan("Исключение")
        plan["actions"][2]["skip"] = True
        result = self.batch.apply(plan)
        saved = self.history("sources", source_id=result["revision"])
        item, = [s for s in saved["items"] if s["kind"] == "project_event"]
        self.assertEqual(item["entryId"], read_updates(self.root, self.origin)["events"][0]["entryId"])
        self.assertTrue(any(row.get("skipped") for row in saved["items"]))
        for line, quote, private in ((3, self.extra, False), (4, "Исключение", True)):
            row = dict(kind="context", source_id=result["revision"], direction=self.direction,
                       line=line, quote=quote, targets=[self.target], reason="Проверка.", personal=private)
            self.assertFalse(self.history("preview", actions=[row])["applicable"])
        self.assertEqual(Gantt(self.root).detail(self.task["id"])["latest"], [])

    def test_second_original_confirms_the_same_fact(self):
        first = self.batch.apply(self.plan("Протокол", new=True))
        before = read_updates(self.root, self.origin)
        task = Gantt(self.root).detail(self.task["id"])["latest"][0]
        second = self.plan("Письмо")
        decision = second["actions"][1]
        decision.update(kind="context", same_as={"source_id": first["revision"],
                                                "event_id": first["applied"][0]["eventId"]}, targets=[self.target])
        result = self.batch.apply(second)
        self.assertEqual(self.batch.apply(second), result)
        self.assertEqual([t.get("sources_added") for t in result["sync"]["items"][0]["items"]], [1, 1], result)
        after, = read_updates(self.root, self.origin)["events"]
        self.assertEqual(before["events"][0]["entryId"], after["entryId"])
        updated, = Gantt(self.root).detail(self.task["id"])["latest"]
        self.assertEqual(task["id"], updated["id"])
        for row in (after, updated):
            self.assertEqual(len({s["id"] for s in row["sources"]}), 2)

    def _confirmation_window(self, *, explicit: bool, new_event: bool = False) -> tuple[dict, dict]:
        original = self.plan("Протокол")
        original["actions"][2] = dict(original["actions"][1], line=3, quote=self.extra)
        first = self.batch.apply(original)
        self.assertEqual(len(first["applied"]), 2)
        before = read_updates(self.root, self.origin)
        second = self.plan("Получили образцы")
        window = prepare_chunk(self.root, path=second["path"])
        actions = []
        if new_event:
            actions.append(dict(kind=before["type"] + "_event", line=4, target=self.origin))
        for step in first["applied"]:
            action = dict(kind="context", line=step["line"], direction=self.direction,
                          same_as=dict(source_id=first["revision"], event_id=step["eventId"]),
                          expected_revision=before["revision"])
            if explicit:
                action["targets"] = [dict(kind=before["type"], id=self.origin, revision=before["revision"])]
            actions.append(action)
        return before, dict(chunk_id=window["chunkId"], default_context=True, actions=actions)

    def _verify_confirmations(self, *, explicit: bool, new_event: bool = False) -> None:
        before, request = self._confirmation_window(explicit=explicit, new_event=new_event)
        result = apply_chunk(self.root, **request)
        self.assertEqual(result["triageCount"], 0, result)
        self.assertEqual(result["sync"]["needsReview"], 0, result)
        confirmed = [item for item in result["sync"]["items"] if "sameAs" in item]
        self.assertEqual([item["items"][0]["sources_added"] for item in confirmed], [1, 1])
        self.assertEqual(apply_chunk(self.root, **request), result)
        after = read_updates(self.root, self.origin)
        self.assertEqual(after["total"], 2 + int(new_event))
        by_id = {row["entryId"]: row for row in after["events"]}
        for original in before["events"]:
            event = by_id[original["entryId"]]
            self.assertEqual(event["text"], original["text"])
            prior, added = event["sources"]
            self.assertEqual(prior, original["sources"][0])
            self.assertNotEqual(prior["id"], added["id"])
            self.assertEqual((added["id"], added["line"], added["quote"]),
                             (result["source"]["id"], prior["line"], prior["quote"]))
        if new_event:
            own, = [e for e in after["events"] if e["text"] == "Получили образцы"]
            self.assertEqual([s["id"] for s in own["sources"]], [result["source"]["id"]])

    def test_same_as_two_project_events_in_one_window(self) -> None:
        self._verify_confirmations(explicit=False)

    def test_same_as_two_direction_events_accept_exact_explicit_origin(self) -> None:
        self.select("Личная жизнь", direct=True)
        self._verify_confirmations(explicit=True)

    def test_same_as_follows_new_event_in_same_window(self) -> None:
        self.select("Парфюмерия", direct=True)
        self._verify_confirmations(explicit=True, new_event=True)

    def test_same_as_does_not_replace_an_unrelated_stale_revision(self) -> None:
        before, request = self._confirmation_window(explicit=False)
        request["actions"][1]["expected_revision"] = "0" * 64
        result = apply_chunk(self.root, **request)
        self.assertEqual(result["sync"]["needsReview"], 1, result)
        self.assertEqual(result["sync"]["items"][1]["status"], "needs_review")
        after = read_updates(self.root, self.origin)
        self.assertEqual(after["total"], 2)
        self.assertEqual({e["text"]: len(e["sources"]) for e in after["events"]}, {self.event: 2, self.extra: 1})
        self.assertEqual({e["entryId"] for e in after["events"]}, {e["entryId"] for e in before["events"]})

    def test_same_as_stops_on_manual_change_between_primary_write_and_sync(self) -> None:
        _, request = self._confirmation_window(explicit=False, new_event=True)
        with patch("second_brain.inbox.intake_history.sync_intake", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                apply_chunk(self.root, **request)
        current = read_updates(self.root, self.origin)
        self.assertEqual(current["total"], 3)
        write_update(self.root, self.origin, field="brief", text="Правка владельца.", actor="manual",
                     revision=current["revision"])
        manual = read_updates(self.root, self.origin)
        result = apply_chunk(self.root, **request)
        self.assertEqual(result["sync"]["needsReview"], 2, result)
        self.assertEqual(read_updates(self.root, self.origin), manual)

    def test_same_as_rejects_different_origin_revision_or_extra_edits(self) -> None:
        before, request = self._confirmation_window(explicit=True)
        request["actions"][0]["targets"][0]["revision"] = "0" * 64
        request["actions"][1]["targets"][0]["summary"] = "Новая сводка."
        result = apply_chunk(self.root, **request)
        self.assertEqual(result["sync"]["needsReview"], 2, result)
        self.assertEqual(read_updates(self.root, self.origin), before)

    def test_late_date_updates_already_linked_event_without_duplicate(self):
        plan = self.plan("Пропуск даты")
        plan["actions"][1]["targets"] = [self.target]
        receipt = self.batch.apply(plan)
        saved, = Gantt(self.root).detail(self.task["id"])["latest"]
        entry, = read_updates(self.root, self.origin)["events"]
        edits = [dict(kind="date", card_id=self.origin, entry_id=entry["entryId"], date=self.day,
                      sources=[{"line": 1, "quote": self.header}], reason="День принятия решения."),
                 dict(kind="fact", event_id=receipt["applied"][0]["eventId"], source_id=receipt["revision"],
                      targets=[self.target], reason="Уточнение датированной записи.")]
        preview = self.history("preview", actions=edits)
        self.assertTrue(preview["applicable"], preview)
        self.history("apply", request_id="late", revision=preview["revision"], actions=edits)
        updated, = Gantt(self.root).detail(self.task["id"])["latest"]
        self.assertEqual(updated["id"], saved["id"])
        self.assertEqual(updated["date"], self.day, preview)
        self.assertEqual([s["line"] for s in updated["sources"]], [2, 1])
        self.assertFalse(self.history("preview", actions=edits)["changed"])

    def test_cli_inspects_unchanged_sources(self):
        self.old()
        proc = subprocess.run([sys.executable, "-m", "second_brain", "--vault", str(self.root), "inbox-history"],
                              input=json.dumps({"action": "history_sources"}), text=True, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["total"], 1)

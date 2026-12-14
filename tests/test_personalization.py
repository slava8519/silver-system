"""Owner lifecycle, evidence isolation, feedback and read-only workflow contracts."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import uuid

from second_brain.core import fs_ops, storage
from second_brain.personalization import api
from second_brain.personalization.repository import CONTROL, FOLDERS, load
from second_brain.personalization.transitions import create
from second_brain.vault.skills_install import install_skills

if __package__:
    from .personalization_fixture import BANK, assert_case, cases, examples
else:
    from personalization_fixture import BANK, assert_case, cases, examples


QUERY = dict(action="resolve", operation="ask", audience="owner")
RULE = dict(scope="vault", operation="ask", key="answer.detail", value="brief")
ENABLE = dict(action="configure", enabled=True, learning=True, proposals=True)
CLOCK = "second_brain.personalization.repository.now_utc"


def request_id():
    return str(uuid.uuid4())


def snapshot(root):
    return {f.relative_to(root): f.read_bytes() for folder in FOLDERS for f in (root / folder).glob("*") if f.is_file()}


def commit(root, payload):
    preview = api.owner_preview(root, payload)
    return api.owner_apply(root, payload, preview["revision"])


class PersonalizationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "A")

    def query(self, **args):
        return api.read(self.root, {**QUERY, **args})

    def owner(self, action, **args):
        return commit(self.root, dict(action=action, **args))

    def proposal(self, **args):
        data = {"audience": "owner", **RULE, **args}
        preview = api.read(self.root, dict(data, action="preview"))
        self.assertEqual(preview["status"], "preview")
        return dict(data, action="propose", request_id=request_id(), revision=preview["revision"])

    def signal(self, **args):
        return self.owner("signal", **{**RULE, "task_id": request_id(), "event_id": request_id(), **args})

    def test_exact_oracle_utc_36_no_read_side_effects(self):
        ids = []
        with patch(CLOCK, return_value=BANK["now"]):
            for name, request, expected in cases(self.root, fixed=True):
                with self.subTest(case=name):
                    before = snapshot(self.root)
                    assert_case(self, api.read(self.root, request), expected)
                    self.assertEqual(before, snapshot(self.root))
                    ids.append(name)
        self.assertEqual(len(set(ids)), 36)

    def test_default_and_per_call_opt_out_and_strict_types(self):
        before = set(self.root.rglob("*"))
        self.assertEqual(self.query()["status"], "disabled")
        self.assertEqual(api.read(self.root, dict(RULE, action="preview", audience="owner"))["status"], "disabled")
        self.assertEqual(api.check(self.root), [])
        self.assertEqual(before, set(self.root.rglob("*")))
        commit(self.root, ENABLE)
        data = self.proposal()
        for arg in ({"now": BANK["now"]}, {"verified": True}, {"operation": "update"}, {"operation": []},
                    {"direction_id": ""}, {"project_id": None}, {"without_personalization": 1},
                    {"override_keys": ["arrivals.basis"]}, {"override_keys": "answer.detail"}):
            with self.subTest(arg=arg), self.assertRaises(ValueError):
                self.query(**arg)
        with patch("second_brain.personalization.api.load", side_effect=AssertionError):
            for request in (dict(audience="third_party"), dict(audience="unknown"), dict(without_personalization=True)):
                self.assertEqual(self.query(**request)["status"], "disabled")
            self.assertEqual(api.propose(self.root, dict(data, without_personalization=True))["status"], "disabled")
        for extra in (dict(status="active"), dict(approved_at=BANK["now"]), dict(request_id="fake"),
                      dict(value="commit"), dict(value=True), dict(key="answer.detail", operation="workflow"),
                      dict(valid_until="2027-01-01"), dict(scope_id="../Vault"), dict(scope="project")):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                api.propose(self.root, {**data, **extra})
        self.assertFalse(api.owner_view(self.root)["items"])

    def test_paused_collection_rejects_chat_retry_and_new_entries_without_mutation(self):
        commit(self.root, ENABLE)
        request = self.proposal()
        entry = api.propose(self.root, request)
        commit(self.root, dict(ENABLE, enabled=False))
        before = snapshot(self.root)
        self.assertEqual(api.propose(self.root, request)["status"], "disabled")
        for payload in [dict(action="save", **RULE), dict(action="accept", id=entry["id"])]:
            with self.assertRaisesRegex(ValueError, "disabled"):
                commit(self.root, payload)
        with self.assertRaisesRegex(ValueError, "disabled"):
            self.signal()
        self.assertEqual(snapshot(self.root), before)

    def test_receipt_idempotency_unknown_outcome_duplicate_and_stale(self):
        commit(self.root, ENABLE)
        first = self.proposal()
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: api.propose(self.root, first), range(2)))
        self.assertEqual(*replies)
        fresh = self.proposal()
        self.assertEqual(api.propose(self.root, fresh)["id"], replies[0]["id"])
        self.assertEqual(api.propose(self.root, first), replies[0])
        with self.assertRaisesRegex(ValueError, "conflict"):
            api.propose(self.root, dict(first, value="standard"))
        with self.assertRaisesRegex(ValueError, "stale_revision"):
            api.propose(self.root, dict(first, request_id=request_id()))
        self.assertEqual(len(api.owner_view(self.root)["items"]), 1)
        self.assertEqual(self.query()["status"], "none")
        self.owner("accept", id=replies[0]["id"])
        self.assertEqual(self.query()["selected"][0]["value"], "brief")
        self.owner("forget", id=replies[0]["id"])
        for request in (fresh, first):
            self.assertEqual(api.propose(self.root, request), dict(status="gone"))
            self.assertEqual(api.read(self.root, dict(action="receipt", request_id=request["request_id"])), dict(status="gone"))
        with patch(CLOCK, return_value="2099-01-01T00:00:00Z"):
            with self.assertRaisesRegex(ValueError, "stale_revision"):
                api.propose(self.root, first)
            commit(self.root, ENABLE)
        remaining = b"".join(snapshot(self.root).values())
        for marker in (first["request_id"], first["revision"], "brief", replies[0]["id"]):
            self.assertNotIn(marker.encode(), remaining)

    def test_all_directions_lifecycle_and_overrides(self):
        ids = examples(self.root)
        commit(self.root, ENABLE)
        self.owner("save", **RULE)
        for key in BANK["directions"]:
            area = ids[key]
            def selected():
                return self.query(direction_id=area)["selected"][0]["value"]
            target = dict(scope="direction", scope_id=area)
            part = self.owner("save", **{**RULE, **target, "value": "detailed"})
            self.assertEqual(selected(), "detailed")
            for action in ("reject", "accept"):
                proposal = api.propose(self.root, self.proposal(**target, value="standard"))
                self.assertEqual(selected(), "detailed")
                self.owner(action, id=proposal["id"])
            self.assertEqual(selected(), "standard")
            self.assertFalse(self.query(direction_id=area, override_keys=["answer.detail"])["selected"])
            self.assertEqual(selected(), "standard")
            replacement = self.owner("save", **{**RULE, **target, "value": "detailed"}, id=proposal["id"])
            self.assertNotEqual(proposal["id"], replacement["id"])
            self.owner("pause", id=replacement["id"])
            self.assertEqual(selected(), "brief")
            self.owner("resume", id=replacement["id"])
            self.assertEqual(selected(), "detailed")
            self.owner("revoke", id=replacement["id"])
            self.assertEqual(selected(), "brief")
            restored = self.owner("restore", id=replacement["id"])
            self.assertEqual(selected(), "brief")
            self.owner("accept", id=restored["id"])
            self.assertEqual(selected(), "detailed")
            self.owner("forget", id=part["id"])
            self.assertEqual(selected(), "brief")
            self.assertEqual(len(api.owner_view(self.root)["items"]), 1)

    def test_forget_follows_scope_changes_history_signals_and_receipts(self):
        direction = examples(self.root)["d-it"]
        commit(self.root, ENABLE)
        self.signal()
        v1 = self.owner("save", **RULE)
        v2 = self.owner("save", **dict(RULE, scope="direction", scope_id=direction), id=v1["id"])
        request = self.proposal(value="standard")
        api.propose(self.root, request)
        preview = api.owner_preview(self.root, dict(action="forget", id=v2["id"]))
        self.assertEqual(len(preview["affected"]), 3)
        self.assertEqual(preview["affected_signals"], 1)
        self.owner("forget", id=v2["id"])
        self.assertEqual(api.propose(self.root, request)["status"], "gone")
        self.assertNotIn(b"answer.detail", b"".join(snapshot(self.root).values()))

    def test_edit_observed_and_reverified_without_overwriting_markdown(self):
        saved = self.owner("save", **RULE)
        identifier = saved["id"]
        path = self.root / "Settings/Preferences" / f"{identifier}.md"
        changed = path.read_text().replace('value: "brief"', 'value: "detailed"') + "\nManual edit\n"
        path.write_text(changed)
        with self.assertRaisesRegex(ValueError, "stale_revision"):
            api.owner_apply(self.root, dict(action="pause", id=identifier), saved["revision"])
        self.assertEqual(api.check(self.root), ["changed_card"])
        self.assertEqual(self.query()["status"], "partial")
        self.assertNotIn("detailed", json.dumps(self.query()))
        entry, = api.owner_view(self.root)["items"]
        self.assertEqual(entry["edited"]["value"], "detailed")
        self.owner("save", **entry["edited"], id=identifier)
        self.assertEqual(path.read_text(), changed)
        self.assertEqual(api.check(self.root), [])
        self.assertEqual(self.query()["selected"][0]["value"], "detailed")

    def test_project_rename_move_and_ambiguous_source(self):
        ids = examples(self.root)
        project = ids["p-beacon"]
        path = storage.find_record(self.root, project)
        self.owner("save", **dict(RULE, scope="project", scope_id=project))
        storage.edit(self.root, project, storage.read_record(path)["revision"], dict(title="New"))
        self.assertEqual(self.query(project_id=project)["status"], "ok")
        storage.edit(self.root, project, storage.read_record(path)["revision"], dict(direction=ids["d-home"]))
        self.assertEqual(self.query(project_id=project)["status"], "partial")
        self.assertIn("invalid_scope", api.check(self.root))
        shutil.copyfile(path, path.parent / "Duplicate.md")
        self.assertEqual(self.query(project_id=project)["status"], "invalid_scope")

    def test_missing_state_unsafe_link_schema_and_cycles_fail_closed(self):
        saved = self.owner("save", **RULE)
        with storage.write_lock(self.root):
            book = load(self.root)
            row = book.items[saved["id"]]
            row["replaces"] = saved["id"]
            book.note(row)
            book.publish()
        self.assertIn("invalid_replacement", api.check(self.root))
        self.assertEqual(self.query()["status"], "partial")
        control = self.root / CONTROL
        control.write_text(json.dumps({**json.loads(control.read_bytes()), "schema_version": True}))
        self.assertTrue(api.check(self.root))
        self.assertFalse(self.query()["selected"])
        control.unlink()
        self.assertIn("missing_control", api.check(self.root))
        self.assertEqual(self.query()["status"], "partial")
        control.symlink_to(self.root / "Home.md")
        self.assertTrue(api.check(self.root))
        self.assertEqual(self.query()["status"], "partial")

    def test_reject_special_control_before_reading_contents(self):
        commit(self.root, ENABLE)
        path = self.root / CONTROL
        if hasattr(os, "mkfifo"):
            path.unlink()
            os.mkfifo(path)
            with patch.object(storage, "read_version", side_effect=AssertionError):
                self.assertEqual(self.query()["status"], "partial")
                self.assertIn("damaged", api.check(self.root))

    def test_pending_journal_reads_previous_generation_and_recovers(self):
        original = self.owner("save", **RULE)
        before = snapshot(self.root)
        def fail(path, old, new):
            if path == self.root / CONTROL:
                raise OSError("transaction interrupted")
            fs_ops.replace_bytes(path, old, new)
        with patch.object(storage, "replace_bytes", fail), patch.object(fs_ops, "recover_files"):
            with self.assertRaises(OSError):
                self.owner("save", **dict(RULE, value="detailed"), id=original["id"])
        journal = storage.tx_journal(self.root).read_bytes()
        self.assertEqual(self.query()["selected"][0]["id"], original["id"])
        self.assertEqual(storage.tx_journal(self.root).read_bytes(), journal)
        with storage.write_lock(self.root):
            self.assertEqual(before, snapshot(self.root))
        self.assertFalse(storage.tx_journal(self.root).exists())

    def test_two_vaults_same_ids_parallel_and_reinstall(self):
        other = storage.initialize(self.root.parent / "B")
        area = examples(self.root)["d-home"]
        self.assertEqual(examples(other)["d-home"], area)
        rule = dict(RULE, action="save", scope="direction", scope_id=area)
        commit(self.root, rule)
        commit(other, dict(rule, value="detailed"))
        with ThreadPoolExecutor(max_workers=4) as pool:
            def value(r):
                return api.read(r, dict(QUERY, direction_id=area))["selected"][0]["value"]
            self.assertEqual(list(pool.map(value, [self.root, other] * 10)), ["brief", "detailed"] * 10)
        before = snapshot(self.root)
        for lang in ("ru", "en"):
            install_skills(self.root, language=lang)
            self.assertEqual(install_skills(self.root, language=lang)["filesChanged"], 0)
        moved = self.root.rename(self.root.parent / "Moved")
        self.assertEqual(before, snapshot(moved))
        self.assertEqual(value(moved), "brief")

    def test_feedback_distinct_tasks_window_contradiction_and_cleanup(self):
        with patch(CLOCK, return_value="2026-03-01T00:00:00Z"):
            self.owner("save", **dict(RULE, value="detailed"))
            with self.assertRaisesRegex(ValueError, "disabled"):
                self.signal()
            commit(self.root, ENABLE)
            one = dict(task_id=request_id(), event_id=request_id())
            self.assertEqual(self.signal(**one)["count"], 1)
            self.assertEqual(self.signal(**one)["status"], "duplicate")
            self.assertEqual(self.signal(task_id=one["task_id"])["count"], 1)
            self.assertEqual(self.signal()["status"], "proposed")
            self.assertEqual(self.query()["selected"][0]["value"], "detailed")
            self.assertEqual(self.signal(value="standard")["count"], 0)
            view = api.owner_view(self.root)
            self.assertTrue(all(s["conflict"] for s in view["signals"]))
            self.assertEqual(len(view["items"]), 1)
            before = snapshot(self.root)
        with patch(CLOCK, return_value="2026-03-31T00:00:00Z"):
            self.assertEqual(api.owner_view(self.root)["signals"], [])
            self.assertEqual(before, snapshot(self.root))
            with self.assertRaisesRegex(ValueError, "stale_revision"):
                api.owner_apply(self.root, ENABLE, view["revision"])
            self.assertEqual(self.signal()["count"], 1)
            self.assertNotIn(one["event_id"].encode(), b"".join(snapshot(self.root).values()))

    def test_feedback_reject_cooldown_and_manual_edits_are_preserved(self):
        with patch(CLOCK, return_value="2026-01-01T00:00:00Z"):
            commit(self.root, ENABLE)
            self.signal()
            result = self.signal()
            self.owner("reject", id=result["id"])
            self.assertFalse(api.owner_view(self.root)["signals"])
            self.signal()
            self.assertEqual(self.signal()["status"], "recorded")
        with patch(CLOCK, return_value="2026-02-01T00:00:00Z"):
            self.signal()
            item = self.signal()
            path = self.root / "Settings/Preferences" / (item["id"] + ".md")
            path.write_text(path.read_text() + "\nDo not overwrite\n")
            self.signal(value="standard")
            self.owner("clear_signals")
            self.assertIn("Do not overwrite", path.read_text())
            self.assertIn("needs_review", [i["status"] for i in api.owner_view(self.root)["items"]])

    def test_distinct_automatic_slots_and_queue_budget(self):
        commit(self.root, ENABLE)
        for n in range(6):
            area = storage.read_record(storage.create(self.root, "direction", f"D{n}"))["id"]
            args = dict(scope="direction", scope_id=area)
            self.signal(**args)
            self.signal(**args)
            self.signal(**args)
        proposals = api.owner_view(self.root)["items"]
        self.assertEqual(len(proposals), 5)
        self.assertEqual(len({i["scope_id"] for i in proposals}), 5)
        self.assertTrue(all(i["signal_count"] == 3 for i in proposals))
        self.owner("clear_signals")
        self.assertFalse(api.owner_view(self.root)["items"])

    def test_contract_upgrade_requires_review(self):
        ids = examples(self.root)
        request = dict(QUERY, operation="workflow", name="Test", direction_id=ids["d-it"])
        with patch("second_brain.personalization.transitions.CONTRACT", 0):
            self.owner("save", scope="direction", scope_id=ids["d-it"], operation="workflow",
                       value="Test", key="workflow.steps", steps=["scope", "search", "sources", "review"])
        result = api.read(self.root, request)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["omitted"][0]["reason"], "incompatible")
        self.assertEqual(api.check(self.root), ["incompatible"])
        self.assertEqual(api.owner_view(self.root)["items"][0]["status"], "needs_review")

    def test_named_workflow_transfers_without_permissions_and_alias_precedence(self):
        ids = examples(self.root)
        base = dict(scope="direction", scope_id=ids["d-it"])
        with self.assertRaisesRegex(ValueError, "alias_exists"):
            self.owner("save", **base, operation="glossary", key="glossary.term", term="Маяк", value="Test")
        with self.assertRaisesRegex(ValueError, "invalid_value"):
            self.owner("save", **base, operation="glossary", key="glossary.term", term="Link", value="https://example.test")
        workflow = dict(base, operation="workflow", key="workflow.steps", value="Review")
        for invalid in (["scope", "write", "review"], ["scope", "search", "review"], ["delete"], ["review", "scope"]):
            with self.assertRaises(ValueError):
                self.owner("save", **workflow, steps=invalid)
        steps = ["scope", "arrivals", "search", "sources", "review"]
        saved = self.owner("save", **workflow, steps=steps)
        for project in ("p-beacon", "p-orbit"):
            query = dict(QUERY, operation="workflow", name="REVIEW", project_id=ids[project])
            item, = api.read(self.root, query)["selected"]
            self.assertEqual(item["steps"], steps)
            self.assertEqual(item["checks"][3]["requires"], "source_lines")
            self.assertNotIn(ids["p-beacon"], json.dumps(item))
            unavailable = api.read(self.root, query, available_tools=["record_get", "vault_overview", "vault_search"])
            self.assertEqual(unavailable["status"], "partial")
            self.assertFalse(unavailable["selected"])
        self.owner("revoke", id=saved["id"])
        self.assertEqual(api.read(self.root, query)["status"], "none")

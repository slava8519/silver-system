"""Functional acceptance tests for Personalization Glossary Proposals UX (Stages 1–3)."""

from __future__ import annotations

from datetime import datetime, timezone
from http.client import HTTPConnection
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
import unittest
from unittest.mock import patch
import uuid

from second_brain.core import state_store, storage
from second_brain.interfaces.web.webserver import start_background, stop_background
from second_brain.personalization import api as personalization_api
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli_json  # type: ignore[import-not-found]
    from .glossary_fixture import build_glossary_vault  # type: ignore[import-not-found]
else:
    from cli_test_helpers import run_cli_json
    from glossary_fixture import build_glossary_vault


def _seed_legacy_p5_glossary(root: Path, *, proposed_id: str, active_id: str) -> None:
    """Write minimal sealed P5 v1 glossary records (1 proposed, 1 active) for migrate-v1 testing."""
    gl_dir = root / "Settings/Glossary"
    st_dir = root / "Settings/State/preferences"
    gl_dir.mkdir(parents=True, exist_ok=True)
    st_dir.mkdir(parents=True, exist_ok=True)

    members: dict[str, str] = {}
    specs = [
        (proposed_id, "LegacyNoiseTerm", "Draft note from P5", "proposed", "2026-09-10T10:00:00Z", None),
        (active_id, "LegacyCanonTerm", "Confirmed P5 definition", "active", "2026-09-01T08:00:00Z", "2026-09-01T08:00:00Z"),
    ]
    for rec_id, term, val, status, created_at, approved_at in specs:
        md_bytes = (
            "---\n"
            "type: preference\n"
            "schema_version: 1\n"
            f"id: {rec_id}\n"
            "operation: glossary\n"
            "key: glossary.term\n"
            f"term: {json.dumps(term)}\n"
            f"value: {json.dumps(val)}\n"
            "scope: vault\n"
            "---\n"
        ).encode("utf-8")
        (gl_dir / f"{rec_id}.md").write_bytes(md_bytes)
        md_digest = personalization_api.context_digest(md_bytes)
        st_payload: dict[str, Any] = {
            "status": status,
            "origin": "owner_entry",
            "created_at": created_at,
            "approved_at": approved_at,
            "approved_via": "owner_web" if approved_at else None,
            "digest": md_digest,
            "approved_digest": md_digest if approved_at else None,
            "rule": {
                "operation": "glossary",
                "key": "glossary.term",
                "term": term,
                "value": val,
                "scope": "vault",
                "scope_id": None,
            },
            "events": [{"action": "save" if approved_at else "propose", "at": created_at}],
        }
        raw_st = state_store.serialize("preference", rec_id, st_payload)
        (st_dir / f"{rec_id}.json").write_bytes(raw_st)
        members[rec_id] = personalization_api.context_digest(raw_st)

    ctrl_body: dict[str, Any] = {"enabled": True, "learning": False, "proposals": True, "members": members, "receipts": {}}
    ctrl_body["seal"] = personalization_api.context_digest(ctrl_body)
    (st_dir / "control.json").write_bytes(state_store.serialize("preference", "control", ctrl_body))


class GlossaryProposalsUxTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.state_home = self.base / "state_home"
        env_patch = patch.dict(os.environ, {"SECOND_BRAIN_STATE_HOME": str(self.state_home)})
        env_patch.start()
        self.addCleanup(env_patch.stop)

        fx = build_glossary_vault(self.base / "vault")
        self.root: Path = fx["root"]
        self.ids: dict[str, str] = fx["ids"]
        self.src_paths: list[str] = []
        for idx in range(1, 5):
            note_p = storage.create(self.root, "note", f"Source {idx}", f"Line {idx}.", request_id=f"ux-src-{idx}")
            self.src_paths.append(note_p.relative_to(self.root).as_posix())

        self.http, self.thread = start_background(self.root)
        self.addCleanup(stop_background, self.http, self.thread)

    def _http_json(
        self, method: str, path: str, payload: dict[str, Any] | None = None, *, expected: int = 200,
    ) -> dict[str, Any]:
        conn = HTTPConnection("127.0.0.1", self.http.server_port, timeout=10)
        try:
            headers: dict[str, str] = {
                "Cookie": self.http.owner.cookie,
                "Origin": f"http://127.0.0.1:{self.http.server_port}",
                "X-Brain-Vault": self.http.vault_binding,
            }
            raw_body = None
            if payload is not None or method == "POST":
                raw_body = json.dumps(payload if payload is not None else {}, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=raw_body, headers=headers)
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, expected, (path, resp.status, body))
            return dict(body)
        finally:
            conn.close()

    def _owner_glossary_apply(self, payload: dict[str, Any], *, now: str | None = None) -> dict[str, Any]:
        if now is not None:
            rev = vault_api.glossary_owner_view(self.root, now=now)["revision"]
            return vault_api.glossary_owner_apply(self.root, payload, rev, now=now)
        view = self._http_json("POST", "/api/glossary/view", {})
        prev = self._http_json("POST", "/api/glossary/preview", {"payload": payload, "revision": view["revision"]})
        return self._http_json(
            "POST", "/api/glossary/apply", {"payload": payload, "revision": view["revision"], "token": prev["token"]},
        )

    def _propose_term(
        self,
        term: str,
        *,
        scope: str = "vault",
        scope_id: str | None = None,
        aliases: list[str] | None = None,
        sources: list[str] | None = None,
        question: str = "Уточнить значение термина?",
        origin: str | None = None,
        now: str = "2026-12-01T10:00:00Z",
    ) -> dict[str, Any]:
        change: dict[str, Any] = {
            "action": "save_term",
            "term": term,
            "aliases": aliases or [],
            "definition": "",
            "question": question,
            "sources": sources or [],
            "scope": scope,
        }
        if scope_id is not None:
            change["scopeId"] = scope_id
        prev_req: dict[str, Any] = {"audience": "owner", "change": change}
        if origin is not None:
            prev_req["origin"] = origin
        prev = vault_api.glossary_preview(self.root, prev_req, now=now)
        prop_req: dict[str, Any] = {
            "audience": "owner",
            "revision": prev["revision"],
            "requestId": str(uuid.uuid4()),
            "change": prev["change"],
        }
        if origin is not None:
            prop_req["origin"] = origin
        return vault_api.glossary_propose(self.root, prop_req, now=now)

    def _cli_undo(self, op_id: str) -> dict[str, Any]:
        prev = run_cli_json(self.root, "ops", "undo", op_id)
        self.assertTrue(prev["canUndo"], prev)
        applied = run_cli_json(
            self.root, "ops", "undo", op_id, "--apply", prev["previewRevision"], "--request-id", f"undo-{uuid.uuid4().hex[:10]}",
        )
        self.assertTrue(applied["undone"], applied)
        return dict(applied)

    def test_visibility_threshold_dedup_autopromote_and_active_collisions(self) -> None:
        now0 = "2026-11-01T10:00:00Z"
        adp_id = self._owner_glossary_apply(
            {"action": "save", "term": "ADP", "aliases": ["АДП"], "definition": "Active ADP.", "scope": "vault"}, now=now0,
        )["id"]
        wms_id = self._owner_glossary_apply({
            "action": "save", "term": "WMS", "aliases": ["ВМС"], "definition": "Warehouse Management System.",
            "scope": "direction", "scopeId": self.ids["IT"],
        }, now=now0)["id"]
        stand_id = self._owner_glossary_apply({
            "action": "save", "term": "Release Stand", "aliases": ["РС"], "definition": "Стенд релиза P.",
            "scope": "project", "scopeId": self.ids["P"],
        }, now=now0)["id"]
        self._owner_glossary_apply({
            "action": "save", "term": "ТТ", "aliases": ["трекер тренировок"], "definition": "Беговой дневник.",
            "scope": "direction", "scopeId": self.ids["Home"],
        }, now=now0)

        # 1. Default settings: inboxMinSources=2, proposedTtlDays=45, autoArchiveExpired=True, allowAgentRejectProposed=False
        view0 = self._http_json("POST", "/api/glossary/view", {"status": "proposed"})
        self.assertEqual(view0["settings"], {
            "inboxMinSources": 2, "proposedTtlDays": 45, "autoArchiveExpired": True, "allowAgentRejectProposed": False,
        })

        # 2. Visibility rules: owner_direct -> inbox; 1-source agent -> backlog; 2-source agent -> inbox
        s1, s2 = self.src_paths[0], self.src_paths[1]
        direct = self._propose_term("ПрямойТермин", sources=[s1], origin="owner_direct", now=now0)
        one_src = self._propose_term(
            "Амброксан", scope="direction", scope_id=self.ids["Perf"],
            aliases=["амбр"], sources=[s1], origin="agent_intake", now=now0,
        )
        two_src = self._propose_term(
            "Канареечный выкат", scope="direction", scope_id=self.ids["IT"],
            sources=[s1, s2, f" {s1} "], origin="agent_proposal", now=now0,
        )

        # Legacy Q-TRM-* question (or migration event without Q-TRM- prefix, like 'Селлар' in perfQA)
        # on owner_entry is treated as legacy_migration -> backlog when <2 sources
        qtrm_prop = self._propose_term("АСРШум", sources=[s1], question="Q-TRM-019: Что значит АСРШум?", now=now0)
        mig_ev_prop = self._propose_term(
            "СелларКонтур", sources=[s1], question="Контур со старой версией; не разобран.", now=now0,
        )
        with storage.write_lock(self.root):
            g_book = personalization_api.load_glossary(self.root, now=now0, require_scopes=False, use_lock=False)
            for legacy_id in (qtrm_prop["id"], mig_ev_prop["id"]):
                st_it = g_book.items[legacy_id]
                st_it["origin"] = "owner_entry"
                st_it["events"] = [{"type": "proposed", "at": now0, "via": "migration"}]
                st_it.pop("visibility", None)
                c_it = g_book.cards[legacy_id]
                g_book.stage_state(legacy_id, st_it, c_it["scope"], c_it["scopeId"])
            g_book.publish()
        for legacy_term in ("АСРШум", "СелларКонтур"):
            sr_leg = vault_api.glossary_search(self.root, {"status": "proposed", "query": legacy_term}, now=now0)["items"][0]
            self.assertEqual(sr_leg["effectiveOrigin"], "legacy_migration", legacy_term)
            self.assertEqual(sr_leg["visibility"], "backlog", legacy_term)

        by_id = {
            row["id"]: row
            for row in vault_api.glossary_search(self.root, {"status": "proposed", "limit": 50}, now=now0)["items"]
        }
        self.assertEqual(by_id[direct["id"]]["visibility"], "inbox")
        self.assertEqual((by_id[one_src["id"]]["sourceCount"], by_id[one_src["id"]]["visibility"]), (1, "backlog"))
        self.assertEqual((by_id[two_src["id"]]["sourceCount"], by_id[two_src["id"]]["visibility"]), (2, "inbox"))

        # 3. Repeat propose on existing proposed term in same scope merges sources & aliases and auto-promotes backlog -> inbox
        now1 = "2026-11-05T15:30:00Z"
        merged = self._propose_term(
            "амбр", scope="direction", scope_id=self.ids["Perf"],
            aliases=["Ambroxan"], sources=[s2], origin="agent_intake", now=now1,
        )
        self.assertEqual(merged["id"], one_src["id"])
        self.assertTrue(merged["deduplicated"])
        self.assertTrue(merged["merged"])
        self.assertTrue(merged["promotedToInbox"])
        self.assertEqual((merged["sourceCount"], merged["visibility"]), (2, "inbox"))

        amb_row = vault_api.glossary_search(
            self.root, {"status": "proposed", "scope": "direction", "scopeId": self.ids["Perf"]}, now=now1,
        )["items"][0]
        self.assertEqual(amb_row["lastSeenAt"], now1)
        self.assertEqual(set(amb_row["sources"]), {s1, s2})
        self.assertIn("Ambroxan", amb_row["aliases"])

        # 4. Active collision hierarchy: project -> direction -> vault (no sibling or child leakage)
        c_vault = self._propose_term("adp", scope="project", scope_id=self.ids["P"], sources=[s1, s2], now=now1)
        c_dir = self._propose_term("СкладВМС", aliases=["вмс"], scope="project", scope_id=self.ids["P"], sources=[s1], now=now1)
        c_proj = self._propose_term("рс", scope="project", scope_id=self.ids["P"], sources=[s1], now=now1)
        no_sib = self._propose_term("трекер тренировок", scope="direction", scope_id=self.ids["Perf"], sources=[s1], now=now1)
        no_child = self._propose_term("РС", scope="direction", scope_id=self.ids["IT"], sources=[s1], now=now1)

        all_prop = {
            r["id"]: r
            for r in run_cli_json(self.root, "glossary", "search", "--status", "proposed", "--limit", "50")["items"]
        }
        self.assertEqual(all_prop[c_vault["id"]]["activeCollision"]["id"], adp_id)
        self.assertEqual(all_prop[c_vault["id"]]["activeCollision"]["scope"], "vault")
        self.assertEqual(all_prop[c_dir["id"]]["activeCollision"]["id"], wms_id)
        self.assertEqual(all_prop[c_dir["id"]]["activeCollision"]["scope"], "direction")
        self.assertEqual(all_prop[c_proj["id"]]["activeCollision"]["id"], stand_id)
        self.assertEqual(all_prop[c_proj["id"]]["activeCollision"]["scope"], "project")
        self.assertIsNone(all_prop[no_sib["id"]]["activeCollision"])
        self.assertIsNone(all_prop[no_child["id"]]["activeCollision"])

        # 5. CLI search filters & default sorting (active collisions first, then descending sourceCount, then lastSeenAt)
        col_only = run_cli_json(self.root, "glossary", "search", "--status", "proposed", "--has-active-collision")
        self.assertEqual({r["id"] for r in col_only["items"]}, {c_vault["id"], c_dir["id"], c_proj["id"]})
        inbox_only = run_cli_json(self.root, "glossary", "search", "--status", "proposed", "--visibility", "inbox")
        self.assertTrue(all(r["visibility"] == "inbox" for r in inbox_only["items"]))
        min2 = run_cli_json(self.root, "glossary", "search", "--status", "proposed", "--min-sources", "2")
        self.assertTrue(all(r["sourceCount"] >= 2 for r in min2["items"]))

        props_http = self._http_json("POST", "/api/glossary/proposals", {"visibility": "all", "limit": 50})
        first_three_collisions = [bool(r["activeCollision"]) for r in props_http["items"][:3]]
        self.assertEqual(first_three_collisions, [True, True, True])
        self.assertEqual(props_http["items"][0]["id"], c_vault["id"])  # collision + sourceCount=2 beats collision + sourceCount=1

    def test_migrate_v1_origin_ttl_health_check_bulk_actions_and_attention_counters(self) -> None:
        # 1. migrate-v1 sets origin="legacy_migration" on proposed entries -> lands in backlog
        mig_vault = storage.initialize(self.base / "mig_vault")
        prop_v1_id = str(uuid.uuid4())
        act_v1_id = str(uuid.uuid4())
        _seed_legacy_p5_glossary(mig_vault, proposed_id=prop_v1_id, active_id=act_v1_id)
        mig_res = run_cli_json(mig_vault, "glossary", "migrate-v1", "--apply", "--backup-dir", str(self.base / "mig_bkp"))
        self.assertEqual(mig_res["migrated"], 2)
        mig_prop = vault_api.glossary_owner_view(mig_vault, {"status": "proposed"})["items"][0]
        mig_act = vault_api.glossary_owner_view(mig_vault, {"status": "active"})["items"][0]
        self.assertEqual(mig_prop["origin"], "legacy_migration")
        self.assertEqual(mig_prop["visibility"], "backlog")
        self.assertEqual(mig_prop["lastSeenAt"], "2026-09-10T10:00:00Z")
        self.assertEqual(mig_act["origin"], "owner_entry")

        # 2. Seed expired & fresh proposed terms + 1 context skill proposal; verify separate attention counters
        old_ts = "2026-10-01T10:00:00Z"
        fresh_ts = "2026-12-20T10:00:00Z"
        now_check = "2026-12-28T12:00:00Z"
        now_dt = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)

        exp1 = self._propose_term("СтарыйШум1", sources=["Notes/Src1.md"], now=old_ts)["id"]
        exp2 = self._propose_term("СтарыйДубль2", sources=["Notes/Src1.md", "Notes/Src2.md"], now=old_ts)["id"]
        fresh_inb = self._propose_term("СвежийТермин", sources=["Notes/Src1.md", "Notes/Src2.md"], now=fresh_ts)["id"]
        fresh_bkl = self._propose_term("РазовыйСвежий", sources=["Notes/Src1.md"], now=fresh_ts)["id"]

        ctx_change = {
            "action": "save_pair",
            "skill": {"title": "Проверка сроков", "body": "Разделяй срок и прогноз."},
            "binding": {
                "target": {"kind": "direction", "id": self.ids["IT"]},
                "coverage": "self", "operations": ["analyze"], "purpose": "owner", "match": "always",
            },
        }
        ctx_prev = vault_api.context_preview(self.root, {"audience": "owner", "change": ctx_change}, now=fresh_ts)
        vault_api.context_propose(
            self.root, {"audience": "owner", "revision": ctx_prev["revision"], "requestId": str(uuid.uuid4()), "change": ctx_change},
            now=fresh_ts,
        )

        # Older-than-days filter
        older = vault_api.glossary_search(self.root, {"status": "proposed", "olderThanDays": 45}, now=now_check)
        self.assertEqual({r["id"] for r in older["items"]}, {exp1, exp2})

        att = vault_api.overview_attention(self.root)
        self.assertEqual(att["inboxQuestions"], 0)
        p_att = att["personalization"]
        self.assertEqual(p_att["contextProposals"], 1)
        self.assertEqual(p_att["glossaryInbox"], 2)  # exp2 + fresh_inb
        self.assertEqual(p_att["glossaryBacklog"], 2)  # exp1 + fresh_bkl
        self.assertGreaterEqual(p_att["glossaryStale"], 2)
        self.assertEqual(p_att["pendingGlossaryTriageDrafts"], 0)

        # 3. autoArchiveExpired = False marks stale without archiving during health-check
        self._owner_glossary_apply({"action": "configure", "autoArchiveExpired": False, "proposedTtlDays": 45})
        hc_no_arch = vault_api.schedule_run(self.root, job="health-check", now=datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(hc_no_arch.get("archivedExpiredGlossaryCount", 0), 0)
        self.assertEqual(vault_api.glossary_owner_view(self.root, {"status": "archived"}, now=now_check)["total"], 0)

        # 4. autoArchiveExpired = True: dry-run makes 0 writes, real health-check archives expired in ONE opId, ops undo restores
        self._owner_glossary_apply({"action": "configure", "autoArchiveExpired": True, "proposedTtlDays": 45})
        hc_dry = vault_api.schedule_run(self.root, job="health-check", dry_run=True, now=now_dt)
        self.assertEqual(hc_dry["plannedExpiredGlossaryCount"], 2)
        self.assertEqual(vault_api.glossary_owner_view(self.root, {"status": "archived"}, now=now_check)["total"], 0)

        hc_real = vault_api.schedule_run(self.root, job="health-check", now=now_dt)
        self.assertEqual(hc_real["archivedExpiredGlossaryCount"], 2)
        auto_op_id = hc_real.get("glossaryAutoArchiveOpId") or hc_real.get("opId")
        self.assertTrue(auto_op_id)
        arch_items = {r["id"]: r for r in vault_api.glossary_owner_view(self.root, {"status": "archived"}, now=now_check)["items"]}
        self.assertEqual(set(arch_items), {exp1, exp2})
        self.assertEqual(arch_items[exp1]["archiveReason"], "expired_unreviewed")
        self.assertEqual(vault_api.glossary_check(self.root, now=now_check)["status"], "ok")
        self.assertEqual(vault_api.overview_attention(self.root)["personalization"]["lastAutoArchive"]["opId"], auto_op_id)

        self._cli_undo(str(auto_op_id))
        self.assertEqual(vault_api.glossary_owner_view(self.root, {"status": "archived"}, now=now_check)["total"], 0)
        self.assertEqual(vault_api.glossary_owner_view(self.root, {"status": "proposed"}, now=now_check)["total"], 4)
        self.assertEqual(vault_api.glossary_check(self.root, now=now_check)["status"], "ok")

        # 5. Owner bulk actions: bulk_defer, archive_stale, bulk_archive -> single opId -> ops undo
        defer_res = self._owner_glossary_apply({"action": "bulk_defer", "ids": [fresh_inb]})
        self.assertEqual(defer_res["deferredCount"], 1)
        self.assertTrue(defer_res["opId"])
        self.assertEqual(
            next(r for r in vault_api.glossary_owner_view(self.root, {"status": "proposed"}, now=now_check)["items"] if r["id"] == fresh_inb)["visibility"],
            "backlog",
        )
        self._cli_undo(defer_res["opId"])
        self.assertEqual(
            next(r for r in vault_api.glossary_owner_view(self.root, {"status": "proposed"}, now=now_check)["items"] if r["id"] == fresh_inb)["visibility"],
            "inbox",
        )

        stale_res = self._owner_glossary_apply({"action": "archive_stale"})
        self.assertEqual(stale_res["archivedCount"], 2)
        self._cli_undo(stale_res["opId"])
        self.assertEqual(vault_api.glossary_check(self.root, now=now_check)["status"], "ok")

        bulk_arch = self._owner_glossary_apply({"action": "bulk_archive", "ids": [fresh_inb, fresh_bkl], "reason": "owner_archived"})
        self.assertEqual(bulk_arch["archivedCount"], 2)
        self.assertEqual(vault_api.glossary_owner_view(self.root, {"status": "archived"}, now=now_check)["total"], 2)
        self._cli_undo(bulk_arch["opId"])
        self.assertEqual(vault_api.glossary_owner_view(self.root, {"status": "proposed"}, now=now_check)["total"], 4)
        self.assertEqual(vault_api.glossary_check(self.root, now=now_check)["status"], "ok")

    def test_98_terms_glossary_triage_selective_commit_95_and_full_undo_plus_opt_in_reject(self) -> None:
        now = "2026-12-26T10:00:00Z"
        adp_act = self._owner_glossary_apply(
            {"action": "save", "term": "ADP", "definition": "Адаптивный конвейер данных.", "scope": "vault"}, now=now,
        )["id"]
        wms_act = self._owner_glossary_apply({
            "action": "save", "term": "WMS", "definition": "Система управления складом.",
            "scope": "direction", "scopeId": self.ids["IT"],
        }, now=now)["id"]

        s1, s2, s3 = self.src_paths[0], self.src_paths[1], self.src_paths[2]
        dot_note = storage.create(self.root, "note", "07.10.26_Summary_PerfQA-Sync", body="# Инфраструктурные тесты\nСинк.\n")
        dot_rel_no_ext = dot_note.relative_to(self.root).as_posix()[:-3]
        obsidian_src_anchor = f"{dot_rel_no_ext}#Инфраструктурные тесты"
        obsidian_src_wikilink = f"[[{dot_rel_no_ext}]]"
        # Seed 98 proposed terms (1 exact duplicate ADP, 4 merge_alias, 15 approve, 8 defer, 70 single-source reject)
        prop_adp = self._propose_term("ADP", sources=[s1], now=now)["id"]
        merge_ids = [
            self._propose_term(f"ВМС-{i}", scope="direction", scope_id=self.ids["IT"], sources=[s1, s2], now=now)["id"]
            for i in range(4)
        ]
        approve_ids = [
            self._propose_term(f"ЧастыйТермин{i:02d}", scope="direction", scope_id=self.ids["Perf"], sources=[s1, s2], now=now)["id"]
            for i in range(15)
        ]
        defer_ids = [
            self._propose_term(f"ОтложитьТермин{i:02d}", scope="direction", scope_id=self.ids["Home"], sources=[s1, s2], now=now)["id"]
            for i in range(8)
        ]
        noise_ids = [
            self._propose_term(f"РазовыйШум{i:02d}", sources=[s1], now=now)["id"]
            for i in range(70)
        ]
        self.assertEqual(1 + len(merge_ids) + len(approve_ids) + len(defer_ids) + len(noise_ids), 98)

        # Read live revisions via glossary search / owner view
        rev_by_id = {
            r["id"]: r["revision"]
            for r in vault_api.glossary_owner_view(self.root, {"status": "all", "limit": 100}, now=now)["items"]
        }
        if len(rev_by_id) < 100:
            for extra in vault_api.glossary_owner_view(self.root, {"status": "all", "limit": 100, "offset": 100}, now=now)["items"]:
                rev_by_id[extra["id"]] = extra["revision"]

        draft = run_cli_json(self.root, "draft", "create", "--scenario", "glossary-triage", "--intent", "Разбор 98 предложений")
        did = draft["draftId"]
        self.assertEqual((draft["approvalMode"], draft["generation"]), ("owner_review", 0))
        self.assertEqual(vault_api.overview_attention(self.root)["personalization"]["pendingGlossaryTriageDrafts"], 1)

        ops_all: list[dict[str, Any]] = [
            {
                "action": "reject", "proposedId": prop_adp, "proposedRevision": rev_by_id[prop_adp],
                "reasonCode": "duplicate_active", "duplicateOfActiveId": adp_act, "rationale": "Точный дубль активного ADP.",
            },
        ]
        for idx, pid in enumerate(merge_ids):
            ops_all.append({
                "action": "merge_alias", "proposedId": pid, "proposedRevision": rev_by_id[pid],
                "targetActiveId": wms_act, "targetActiveRevision": rev_by_id[wms_act],
                "aliasesToAdd": [f"ВМС-{idx}", f"WMS-Алиас-{idx}"],
                "sourcesToAdd": [obsidian_src_anchor if idx == 0 else s3],
                "rationale": "Подтверждённый вариант написания WMS.",
            })
        for idx, pid in enumerate(approve_ids):
            ops_all.append({
                "action": "approve", "proposedId": pid, "proposedRevision": rev_by_id[pid],
                "term": f"ЧастыйТермин{idx:02d}", "aliases": [f"ЧТ{idx:02d}"],
                "definition": f"Черновое определение компонента {idx:02d}.", "outputForm": f"ChastTerm-{idx:02d}",
                "scope": "direction", "scopeId": self.ids["Perf"],
                "sources": [obsidian_src_anchor, obsidian_src_wikilink] if idx == 0 else [s1, s2],
                "rationale": "Встречается в нескольких пробах.",
            })
        for pid in defer_ids:
            ops_all.append({
                "action": "defer", "proposedId": pid, "proposedRevision": rev_by_id[pid],
                "rationale": "Нужен дополнительный контекст.",
            })
        for pid in noise_ids:
            ops_all.append({
                "action": "reject", "proposedId": pid, "proposedRevision": rev_by_id[pid],
                "reasonCode": "single_source_noise", "rationale": "Разовое ASR-искажение из 1 стенограммы.",
            })
        self.assertEqual(len(ops_all), 98)

        # Stage in 2 chunks + verify requestId replay idempotency on chunk 1
        req1 = str(uuid.uuid4())
        st1 = run_cli_json(
            self.root, "glossary", "triage-stage", "--draft-id", did, "--generation", "0", "--stdin",
            data={"audience": "owner", "requestId": req1, "operations": ops_all[:50]},
        )
        self.assertEqual((st1["status"], st1["generation"], st1["stagedInCall"], st1["totalStaged"]), ("staged", 1, 50, 50))
        st1_replay = run_cli_json(
            self.root, "glossary", "triage-stage", "--draft-id", did, "--generation", "0", "--stdin",
            data={"audience": "owner", "requestId": req1, "operations": ops_all[:50]},
        )
        self.assertEqual((st1_replay["generation"], st1_replay["totalStaged"]), (1, 50))

        st2 = run_cli_json(
            self.root, "glossary", "triage-stage", "--draft-id", did, "--generation", "1", "--stdin",
            data={"audience": "owner", "requestId": str(uuid.uuid4()), "operations": ops_all[50:]},
        )
        self.assertEqual((st2["generation"], st2["totalStaged"]), (2, 98))
        self.assertEqual(st2["byAction"], {"approve": 15, "merge_alias": 4, "defer": 8, "reject": 71})

        val = run_cli_json(self.root, "draft", "validate", did)
        self.assertTrue(val["ok"])
        cli_diff = run_cli_json(self.root, "draft", "diff", did)
        self.assertEqual(cli_diff["glossaryTriage"]["totalOperations"], 98)
        self.assertEqual(set(cli_diff["glossaryTriage"]["groups"]), {"approve", "merge_alias", "defer", "reject"})

        # Selective commit in Web (#drafts): uncheck 3 contentious rows + inline edit 1 approve definition/outputForm
        unchecked = {approve_ids[-1], defer_ids[-1], noise_ids[-1]}
        selected_ids = [op["proposedId"] for op in ops_all if op["proposedId"] not in unchecked]
        self.assertEqual(len(selected_ids), 95)
        web_diff = self._http_json("GET", f"/api/drafts/diff?draftId={did}")
        committed = self._http_json("POST", "/api/drafts/commit", {
            "draftId": did,
            "reviewRevision": web_diff["reviewRevision"],
            "requestId": f"commit-triage-{uuid.uuid4().hex[:8]}",
            "selectedIds": selected_ids,
            "overrides": {
                approve_ids[0]: {
                    "definition": "Отредактированное владельцем определение компонента 00.",
                    "outputForm": "OwnerEdited-00",
                },
            },
        })
        self.assertTrue(committed["committed"])
        self.assertEqual((committed["appliedCount"], committed["skippedCount"]), (95, 3))
        triage_op_id = committed["opId"]

        # 3 unchecked remain proposed; overridden approve is active; WMS preserved definition & gained aliases
        rem_prop = {r["id"] for r in vault_api.glossary_owner_view(self.root, {"status": "proposed", "limit": 100}, now=now)["items"]}
        self.assertTrue(unchecked <= rem_prop)
        self.assertEqual(len(rem_prop), 3 + 7)  # 3 unchecked + 7 applied defers (still proposed, visibility=backlog)
        act_by_id = {r["id"]: r for r in vault_api.glossary_owner_view(self.root, {"status": "active", "limit": 100}, now=now)["items"]}
        self.assertEqual(act_by_id[approve_ids[0]]["definition"], "Отредактированное владельцем определение компонента 00.")
        self.assertEqual(act_by_id[approve_ids[0]]["outputForm"], "OwnerEdited-00")
        self.assertEqual(act_by_id[wms_act]["definition"], "Система управления складом.")
        self.assertIn("WMS-Алиас-0", act_by_id[wms_act]["aliases"])
        self.assertIn(s3, act_by_id[wms_act]["sources"])

        self.assertEqual(run_cli_json(self.root, "glossary", "check")["status"], "ok")
        self.assertEqual(run_cli_json(self.root, "check", "--snapshot", "new")["status"], "ok")

        # Undo restores all 95 records cleanly!
        self._cli_undo(triage_op_id)
        self.assertEqual(vault_api.glossary_owner_view(self.root, {"status": "proposed", "limit": 100}, now=now)["total"], 98)
        self.assertEqual(vault_api.glossary_owner_view(self.root, {"status": "active", "limit": 100}, now=now)["total"], 2)
        self.assertEqual(run_cli_json(self.root, "glossary", "check")["status"], "ok")

        # Opt-in allowAgentRejectProposed = True -> dryRun preview -> apply -> single opId -> ops undo
        self._owner_glossary_apply({"action": "configure", "allowAgentRejectProposed": True})
        rej_items = [
            {"proposedId": pid, "proposedRevision": rev_by_id[pid], "reasonCode": "single_source_noise", "rationale": "Шум ASR"}
            for pid in noise_ids[:3]
        ]
        rej_req = str(uuid.uuid4())
        dry_rej = run_cli_json(
            self.root, "glossary", "reject-proposed", "--stdin",
            data={"audience": "owner", "apply": False, "dryRun": True, "requestId": rej_req, "items": rej_items},
        )
        self.assertEqual(vault_api.glossary_owner_view(self.root, {"status": "proposed", "limit": 100}, now=now)["total"], 98)
        self.assertFalse(dry_rej.get("opId"))

        app_rej = run_cli_json(
            self.root, "glossary", "reject-proposed", "--stdin",
            data={"audience": "owner", "apply": True, "requestId": rej_req, "items": rej_items},
        )
        self.assertEqual((app_rej["status"], app_rej["archivedCount"], app_rej["canUndo"]), ("archived", 3, True))
        rej_op_id = app_rej["opId"]
        rep_rej = run_cli_json(
            self.root, "glossary", "reject-proposed", "--stdin",
            data={"audience": "owner", "apply": True, "requestId": rej_req, "items": rej_items},
        )
        self.assertEqual(rep_rej["opId"], rej_op_id)
        self.assertEqual(vault_api.overview_attention(self.root)["personalization"]["lastAgentReject"]["opId"], rej_op_id)

        self._cli_undo(rej_op_id)
        self.assertEqual(vault_api.glossary_owner_view(self.root, {"status": "proposed", "limit": 100}, now=now)["total"], 98)
        self.assertEqual(run_cli_json(self.root, "glossary", "check")["status"], "ok")


if __name__ == "__main__":
    unittest.main()

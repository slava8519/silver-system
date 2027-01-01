"""Mandatory negative security and Section 6 edge-case tests for Glossary Triage (Stages 1–3)."""

from __future__ import annotations

from http.client import HTTPConnection
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
import unittest
from unittest.mock import patch
import uuid

from second_brain.interfaces.web.webserver import start_background, stop_background
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import CLIResult, run_cli, run_cli_json  # type: ignore[import-not-found]
    from .glossary_fixture import build_glossary_vault  # type: ignore[import-not-found]
else:
    from cli_test_helpers import CLIResult, run_cli, run_cli_json
    from glossary_fixture import build_glossary_vault


class GlossaryTriageSecurityTests(unittest.TestCase):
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
        note_p = self.root / "Notes/OpenSource.md"
        note_p.parent.mkdir(parents=True, exist_ok=True)
        note_p.write_text("---\ntype: note\nid: open-1\ntitle: Open Note\n---\nSafe line.\n", encoding="utf-8")

        self.http, self.thread = start_background(self.root)
        self.addCleanup(stop_background, self.http, self.thread)

    def _snapshot_vault(self) -> dict[str, bytes]:
        return {
            p.relative_to(self.root).as_posix(): p.read_bytes()
            for p in sorted(self.root.rglob("*"))
            if p.is_file() and p.name != ".second-brain.lock" and p.parts[0] != "People" and p.as_posix() != (self.root / "Settings/Owner.md").as_posix()
        }

    def _http_raw(
        self, method: str, path: str, payload: dict[str, Any] | None = None, *, cookie: str | None = "OWNER",
    ) -> tuple[int, dict[str, Any]]:
        conn = HTTPConnection("127.0.0.1", self.http.server_port, timeout=10)
        try:
            headers: dict[str, str] = {
                "Origin": f"http://127.0.0.1:{self.http.server_port}",
                "X-Brain-Vault": self.http.vault_binding,
            }
            if cookie == "OWNER":
                headers["Cookie"] = self.http.owner.cookie
            elif cookie is not None:
                headers["Cookie"] = cookie
            raw_body = None
            if payload is not None or method == "POST":
                raw_body = json.dumps(payload if payload is not None else {}, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=raw_body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
        finally:
            conn.close()

    def _owner_configure(self, **settings: Any) -> dict[str, Any]:
        _, view = self._http_raw("POST", "/api/glossary/view", {})
        payload = {"action": "configure", **settings}
        st_p, prev = self._http_raw("POST", "/api/glossary/preview", {"payload": payload, "revision": view["revision"]})
        self.assertEqual(st_p, 200, prev)
        st_a, app = self._http_raw(
            "POST", "/api/glossary/apply", {"payload": payload, "revision": view["revision"], "token": prev["token"]},
        )
        self.assertEqual(st_a, 200, app)
        return app

    def _seed_active(self, term: str, *, scope: str = "vault", scope_id: str | None = None) -> tuple[str, str]:
        now = "2026-12-20T10:00:00Z"
        rev0 = vault_api.glossary_owner_view(self.root, now=now)["revision"]
        saved = vault_api.glossary_owner_apply(
            self.root, {"action": "save", "term": term, "definition": f"Def {term}.", "scope": scope, "scopeId": scope_id},
            rev0, now=now,
        )
        row = next(r for r in vault_api.glossary_owner_view(self.root, {"status": "all", "limit": 100}, now=now)["items"] if r["id"] == saved["id"])
        return str(saved["id"]), str(row["revision"])

    def _seed_proposed(self, term: str, *, scope: str = "vault", scope_id: str | None = None) -> tuple[str, str]:
        now = "2026-12-20T10:00:00Z"
        change: dict[str, Any] = {
            "action": "save_term", "term": term, "definition": "", "question": f"Что значит {term}?",
            "sources": ["Notes/OpenSource.md"], "scope": scope,
        }
        if scope_id is not None:
            change["scopeId"] = scope_id
        pv = vault_api.glossary_preview(self.root, {"audience": "owner", "change": change}, now=now)
        pr = vault_api.glossary_propose(
            self.root, {"audience": "owner", "revision": pv["revision"], "requestId": str(uuid.uuid4()), "change": pv["change"]},
            now=now,
        )
        row = next(r for r in vault_api.glossary_owner_view(self.root, {"status": "proposed", "limit": 100}, now=now)["items"] if r["id"] == pr["id"])
        return str(pr["id"]), str(row["revision"])

    def _assert_cli_rejected(self, res: CLIResult, expected_code: str) -> None:
        self.assertNotEqual(res.returncode, 0, f"Expected non-zero rc for {expected_code}, got stdout={res.stdout} stderr={res.stderr}")
        combined = f"{res.stdout}\n{res.stderr}"
        self.assertIn(expected_code, combined)

    def test_reject_proposed_guards_and_no_cli_settings_mutation(self) -> None:
        act_id, act_rev = self._seed_active("ActiveGuard")
        prop_id, prop_rev = self._seed_proposed("ProposedNoise")
        arch_id, _ = self._seed_proposed("AlreadyArchived")
        rev_v = vault_api.glossary_owner_view(self.root)["revision"]
        vault_api.glossary_owner_apply(self.root, {"action": "archive", "id": arch_id}, rev_v)
        arch_rev = next(r["revision"] for r in vault_api.glossary_owner_view(self.root, {"status": "archived"})["items"] if r["id"] == arch_id)

        snap_before = self._snapshot_vault()

        # 1. Default allowAgentRejectProposed = False -> agent_reject_disabled (rc != 0, zero changes)
        r_dis = run_cli(
            self.root, "glossary", "reject-proposed", "--stdin",
            stdin=json.dumps({
                "audience": "owner", "apply": True, "requestId": str(uuid.uuid4()),
                "items": [{"proposedId": prop_id, "proposedRevision": prop_rev, "reasonCode": "single_source_noise", "rationale": "Шум"}],
            }),
        )
        self._assert_cli_rejected(r_dis, "agent_reject_disabled")
        self.assertEqual(self._snapshot_vault(), snap_before)

        # 2. Zero CLI commands exist to mutate allowAgentRejectProposed / inboxMinSources / proposedTtlDays / autoArchiveExpired
        for forbidden_cmd in (
            ("glossary", "configure"),
            ("glossary", "settings"),
            ("personalization", "glossary", "configure"),
            ("personalization", "configure", "--allow-agent-reject-proposed"),
        ):
            bad_cfg = run_cli(self.root, *forbidden_cmd)
            self.assertNotEqual(bad_cfg.returncode, 0, forbidden_cmd)
        self.assertEqual(self._snapshot_vault(), snap_before)

        # 3. Enable allowAgentRejectProposed via owner Web UI, then try passing active & archived targets -> invalid_target_status
        self._owner_configure(allowAgentRejectProposed=True)
        snap_enabled = self._snapshot_vault()
        for bad_id, bad_rev in ((act_id, act_rev), (arch_id, arch_rev)):
            r_bad = run_cli(
                self.root, "glossary", "reject-proposed", "--stdin",
                stdin=json.dumps({
                    "audience": "owner", "apply": True, "requestId": str(uuid.uuid4()),
                    "items": [{"proposedId": bad_id, "proposedRevision": bad_rev, "reasonCode": "other", "rationale": "Попытка задеть не-proposed"}],
                }),
            )
            self._assert_cli_rejected(r_bad, "invalid_target_status")
            self.assertEqual(self._snapshot_vault(), snap_enabled)

        # 4. Background / scheduled execution context -> background_mode_forbidden
        if hasattr(vault_api, "glossary_reject_proposed"):
            with self.assertRaisesRegex(Exception, "background_mode_forbidden"):
                res_bg = vault_api.glossary_reject_proposed(
                    self.root,
                    {
                        "audience": "owner", "apply": True, "requestId": str(uuid.uuid4()),
                        "items": [{"proposedId": prop_id, "proposedRevision": prop_rev, "reasonCode": "stale", "rationale": "Фон"}],
                    },
                    background_mode=True,
                )
                if isinstance(res_bg, dict) and res_bg.get("errorCode") == "background_mode_forbidden":
                    raise ValueError("background_mode_forbidden")
        with patch.dict(os.environ, {"SECOND_BRAIN_BACKGROUND_MODE": "1"}):
            r_bg_cli = run_cli(
                self.root, "glossary", "reject-proposed", "--stdin",
                stdin=json.dumps({
                    "audience": "owner", "apply": True, "requestId": str(uuid.uuid4()),
                    "items": [{"proposedId": prop_id, "proposedRevision": prop_rev, "reasonCode": "stale", "rationale": "Фон"}],
                }),
            )
            self._assert_cli_rejected(r_bg_cli, "background_mode_forbidden")
        self.assertEqual(self._snapshot_vault(), snap_enabled)

    def test_strict_owner_review_forbids_interactive_draft_and_cli_commit(self) -> None:
        prop_id, prop_rev = self._seed_proposed("InteractiveBlock")

        # 1. Interactive mode forbidden even when Settings/Drafts.md explicitly sets allow_interactive: true!
        r_no_cfg = run_cli(self.root, "draft", "create", "--scenario", "glossary-triage", "--approval-mode", "interactive")
        self._assert_cli_rejected(r_no_cfg, "owner_review_required")

        (self.root / "Settings/Drafts.md").write_text("---\ntype: settings\nallow_interactive: true\n---\n", encoding="utf-8")
        r_with_cfg = run_cli(self.root, "draft", "create", "--scenario", "glossary-triage", "--approval-mode", "interactive")
        self._assert_cli_rejected(r_with_cfg, "owner_review_required")

        # 2. Create valid owner_review draft, stage + validate, then verify CLI `draft commit --confirm` & unauth HTTP fail
        created = run_cli_json(self.root, "draft", "create", "--scenario", "glossary-triage", "--intent", "Проверка блока CLI")
        did = created["draftId"]
        run_cli_json(
            self.root, "glossary", "triage-stage", "--draft-id", did, "--generation", "0", "--stdin",
            data={
                "audience": "owner", "requestId": str(uuid.uuid4()),
                "operations": [{
                    "action": "approve", "proposedId": prop_id, "proposedRevision": prop_rev,
                    "term": "InteractiveBlock", "definition": "Безопасное определение.", "scope": "vault",
                    "rationale": "Тест запрета коммита из CLI.",
                }],
            },
        )
        val = run_cli_json(self.root, "draft", "validate", did)
        self.assertTrue(val["ok"])
        diff = run_cli_json(self.root, "draft", "diff", did)
        snap_before_commit = self._snapshot_vault()

        r_cli_commit = run_cli(
            self.root, "draft", "commit", did,
            "--review-revision", diff["reviewRevision"], "--request-id", "cli-attempt-1", "--confirm",
        )
        self._assert_cli_rejected(r_cli_commit, "owner_review_required")

        st_unauth, _ = self._http_raw(
            "POST", "/api/drafts/commit",
            {"draftId": did, "reviewRevision": diff["reviewRevision"], "requestId": "unauth-web-1"},
            cookie=None,
        )
        self.assertEqual(st_unauth, 403)
        self.assertEqual(self._snapshot_vault(), snap_before_commit)

    def test_triage_stage_target_validation_active_immutability_and_restricted_sources(self) -> None:
        act_id, act_rev = self._seed_active("ImmutableActive")
        prop_id, prop_rev = self._seed_proposed("CandidateAlias")

        # Create a personalization context proposal ID and a person via CLI (never reading People/*.md!)
        ctx_change = {
            "action": "save_pair",
            "skill": {"title": "Навык контекста", "body": "Краткое правило."},
            "binding": {"target": {"kind": "vault"}, "coverage": "self", "operations": ["analyze"], "purpose": "owner", "match": "always"},
        }
        c_prev = vault_api.context_preview(self.root, {"audience": "owner", "change": ctx_change})
        c_prop = vault_api.context_propose(
            self.root, {"audience": "owner", "revision": c_prev["revision"], "requestId": str(uuid.uuid4()), "change": ctx_change},
        )
        ctx_prop_id = c_prop["proposalId"]
        run_cli_json(self.root, "person-create", "Закрытый Сотрудник", "--request-id", "sec-person-1")

        did = run_cli_json(self.root, "draft", "create", "--scenario", "glossary-triage")["draftId"]

        # 1. Context proposal ID or active glossary ID passed as proposedId -> rejected, generation stays 0
        for bad_target in (ctx_prop_id, act_id):
            res_bad_id = run_cli(
                self.root, "glossary", "triage-stage", "--draft-id", did, "--generation", "0", "--stdin",
                stdin=json.dumps({
                    "audience": "owner", "requestId": str(uuid.uuid4()),
                    "operations": [{
                        "action": "reject", "proposedId": bad_target, "proposedRevision": act_rev,
                        "reasonCode": "other", "rationale": "Чужой ID",
                    }],
                }),
            )
            self.assertNotEqual(res_bad_id.returncode, 0, bad_target)
        self.assertEqual(run_cli_json(self.root, "draft", "show", did)["generation"], 0)

        # 2. Attempting to mutate definition / term / outputForm of an active term via merge_alias -> rejected
        for forbidden_extra in (
            {"definition": "Подменённое определение!"},
            {"term": "HackedTerm"},
            {"outputForm": "HackedOut"},
        ):
            res_mut = run_cli(
                self.root, "glossary", "triage-stage", "--draft-id", did, "--generation", "0", "--stdin",
                stdin=json.dumps({
                    "audience": "owner", "requestId": str(uuid.uuid4()),
                    "operations": [{
                        "action": "merge_alias", "proposedId": prop_id, "proposedRevision": prop_rev,
                        "targetActiveId": act_id, "targetActiveRevision": act_rev,
                        "aliasesToAdd": ["Кандидат"], "rationale": "Попытка подмены", **forbidden_extra,
                    }],
                }),
            )
            self.assertNotEqual(res_mut.returncode, 0, forbidden_extra)
        self.assertEqual(run_cli_json(self.root, "draft", "show", did)["generation"], 0)

        # 3. Restricted / private paths in sources[] (approve) and sourcesToAdd[] (merge_alias) -> restricted_source, 0 leak
        restricted_paths = (
            "People/Закрытый Сотрудник.md",
            "People/anyone.md",
            "[[People/Закрытый Сотрудник]]",
            "Archive/People/old.md",
            "Settings/Owner.md",
            "Settings/Owner",
            "Archive/Settings/Owner",
            "[[Settings/Owner]]",
            f"Settings/Glossary/{act_id}.md",
            f"Settings/Glossary/{act_id}",
            "Settings/Workflows/secret.md",
            "Settings/State/preferences/control.json",
            "Notes/../Settings/Owner.md",
            "Notes/../Settings/Owner",
        )
        for bad_src in restricted_paths:
            res_app_src = run_cli(
                self.root, "glossary", "triage-stage", "--draft-id", did, "--generation", "0", "--stdin",
                stdin=json.dumps({
                    "audience": "owner", "requestId": str(uuid.uuid4()),
                    "operations": [{
                        "action": "approve", "proposedId": prop_id, "proposedRevision": prop_rev,
                        "term": "CandidateAlias", "definition": "Описание.", "scope": "vault",
                        "sources": [bad_src], "rationale": "Проверка приватного пути",
                    }],
                }),
            )
            self._assert_cli_rejected(res_app_src, "restricted_source")
            self.assertNotIn("Закрытый Сотрудник", res_app_src.stdout)

            res_mrg_src = run_cli(
                self.root, "glossary", "triage-stage", "--draft-id", did, "--generation", "0", "--stdin",
                stdin=json.dumps({
                    "audience": "owner", "requestId": str(uuid.uuid4()),
                    "operations": [{
                        "action": "merge_alias", "proposedId": prop_id, "proposedRevision": prop_rev,
                        "targetActiveId": act_id, "targetActiveRevision": act_rev,
                        "aliasesToAdd": ["Кандидат"], "sourcesToAdd": [bad_src], "rationale": "Проверка приватного пути",
                    }],
                }),
            )
            self._assert_cli_rejected(res_mrg_src, "restricted_source")

    def test_edge_cases_conflicts_size_limit_scope_widening_stale_revision_and_undo_conflict(self) -> None:
        act_id, act_rev = self._seed_active("TargetActive", scope="direction", scope_id=self.ids["IT"])
        p1_id, p1_rev = self._seed_proposed("TermOne", scope="project", scope_id=self.ids["P"])
        p2_id, p2_rev = self._seed_proposed("TermTwo", scope="direction", scope_id=self.ids["IT"])
        p3_id, p3_rev = self._seed_proposed("TermThree", scope="vault")

        did = run_cli_json(self.root, "draft", "create", "--scenario", "glossary-triage")["draftId"]

        # 1. Duplicate proposedId in same call -> duplicate_target (generation stays 0)
        dup_res = run_cli(
            self.root, "glossary", "triage-stage", "--draft-id", did, "--generation", "0", "--stdin",
            stdin=json.dumps({
                "audience": "owner", "requestId": str(uuid.uuid4()),
                "operations": [
                    {"action": "defer", "proposedId": p1_id, "proposedRevision": p1_rev, "rationale": "1"},
                    {"action": "reject", "proposedId": p1_id, "proposedRevision": p1_rev, "reasonCode": "other", "rationale": "2"},
                ],
            }),
        )
        self._assert_cli_rejected(dup_res, "duplicate_target")
        self.assertEqual(run_cli_json(self.root, "draft", "show", did)["generation"], 0)

        # 2. Intra-draft approve collision (two approves creating same normalized term/alias in same scope) -> intra_draft_conflict
        col_res = run_cli(
            self.root, "glossary", "triage-stage", "--draft-id", did, "--generation", "0", "--stdin",
            stdin=json.dumps({
                "audience": "owner", "requestId": str(uuid.uuid4()),
                "operations": [
                    {"action": "approve", "proposedId": p1_id, "proposedRevision": p1_rev, "term": "SameTerm", "definition": "D1", "scope": "vault", "rationale": "1"},
                    {"action": "approve", "proposedId": p3_id, "proposedRevision": p3_rev, "term": "sameterm", "definition": "D2", "scope": "vault", "rationale": "2"},
                ],
            }),
        )
        self._assert_cli_rejected(col_res, "intra_draft_conflict")

        # 3. >200 operations -> draft_size_limit_exceeded
        huge_ops = [
            {"action": "defer", "proposedId": str(uuid.uuid4()), "proposedRevision": p1_rev, "rationale": "Много"}
            for _ in range(201)
        ]
        huge_res = run_cli(
            self.root, "glossary", "triage-stage", "--draft-id", did, "--generation", "0", "--stdin",
            stdin=json.dumps({"audience": "owner", "requestId": str(uuid.uuid4()), "operations": huge_ops}),
        )
        self._assert_cli_rejected(huge_res, "draft_size_limit_exceeded")

        # 4. Stage valid generation 1 with scope widening on p1 (project -> vault), test request_id_conflict & cross-gen duplicate_target
        req_ok = str(uuid.uuid4())
        run_cli_json(
            self.root, "glossary", "triage-stage", "--draft-id", did, "--generation", "0", "--stdin",
            data={
                "audience": "owner", "requestId": req_ok,
                "operations": [
                    {
                        "action": "approve", "proposedId": p1_id, "proposedRevision": p1_rev,
                        "term": "TermOne", "definition": "Расширенная область.", "scope": "vault",
                        "rationale": "Общий термин.",
                    },
                    {
                        "action": "merge_alias", "proposedId": p2_id, "proposedRevision": p2_rev,
                        "targetActiveId": act_id, "targetActiveRevision": act_rev,
                        "aliasesToAdd": ["TermTwo"], "rationale": "Алиас к TargetActive.",
                    },
                ],
            },
        )
        req_mismatch = run_cli(
            self.root, "glossary", "triage-stage", "--draft-id", did, "--generation", "0", "--stdin",
            stdin=json.dumps({
                "audience": "owner", "requestId": req_ok,
                "operations": [{"action": "defer", "proposedId": p3_id, "proposedRevision": p3_rev, "rationale": "Другой payload"}],
            }),
        )
        self._assert_cli_rejected(req_mismatch, "request_id_conflict")

        dup_gen2 = run_cli(
            self.root, "glossary", "triage-stage", "--draft-id", did, "--generation", "1", "--stdin",
            stdin=json.dumps({
                "audience": "owner", "requestId": str(uuid.uuid4()),
                "operations": [{"action": "defer", "proposedId": p1_id, "proposedRevision": p1_rev, "rationale": "Повтор p1"}],
            }),
        )
        self._assert_cli_rejected(dup_gen2, "duplicate_target")
        self.assertEqual(run_cli_json(self.root, "draft", "show", did)["generation"], 1)

        # Stage p3 in generation 2 and verify scopeWidened: true + defaultSelected: false on p1
        run_cli_json(
            self.root, "glossary", "triage-stage", "--draft-id", did, "--generation", "1", "--stdin",
            data={
                "audience": "owner", "requestId": str(uuid.uuid4()),
                "operations": [{
                    "action": "approve", "proposedId": p3_id, "proposedRevision": p3_rev,
                    "term": "TermThree", "definition": "Чистое определение p3.", "scope": "vault",
                    "rationale": "Валидный термин.",
                }],
            },
        )
        run_cli_json(self.root, "draft", "validate", did)
        _, diff1 = self._http_raw("GET", f"/api/drafts/diff?draftId={did}")
        p1_row = next(r for r in diff1["glossaryTriage"]["groups"]["approve"] if r["proposedId"] == p1_id)
        self.assertTrue(p1_row["scopeWidened"])
        self.assertFalse(p1_row["defaultSelected"])
        self.assertEqual(p1_row["rowStatus"], "valid")
        self.assertEqual(p1_row["currentScope"], "project")
        mrg_row1 = next(r for r in diff1["glossaryTriage"]["groups"]["merge_alias"] if r["proposedId"] == p2_id)
        self.assertEqual(mrg_row1["targetActiveTerm"], "TargetActive")
        self.assertEqual(mrg_row1["targetActiveDefinition"], "Def TargetActive.")
        self.assertIsInstance(mrg_row1["targetActiveAliases"], list)

        # 5. Tamper target active card externally before commit -> committing p2 fails with stale_revision (409),
        #    while committing ONLY valid [p1, p3] succeeds!
        act_card = self.root / f"Settings/Glossary/{act_id}.md"
        orig_act_bytes = act_card.read_bytes()
        act_card.write_bytes(orig_act_bytes + b"\n<!-- external edit -->\n")

        st_stale, body_stale = self._http_raw("POST", "/api/drafts/commit", {
            "draftId": did, "reviewRevision": diff1["reviewRevision"],
            "requestId": "commit-with-stale", "selectedIds": [p1_id, p2_id, p3_id],
        })
        self.assertEqual(st_stale, 409, body_stale)

        # Restore clean active card, then update active card legitimately via owner save so its revision advances!
        act_card.write_bytes(orig_act_bytes)
        rev_cur = vault_api.glossary_owner_view(self.root)["revision"]
        vault_api.glossary_owner_apply(self.root, {
            "action": "save", "id": act_id, "term": "TargetActive", "definition": "Обновлено владельцем до коммита.",
            "scope": "direction", "scopeId": self.ids["IT"],
        }, rev_cur)

        _, diff2 = self._http_raw("GET", f"/api/drafts/diff?draftId={did}")
        p2_row = next(r for r in diff2["glossaryTriage"]["groups"]["merge_alias"] if r["proposedId"] == p2_id)
        self.assertEqual(p2_row["rowStatus"], "stale_revision")
        self.assertTrue(isinstance(p2_row["conflicts"], list) and len(p2_row["conflicts"]) >= 1)

        st_sel_bad, _ = self._http_raw("POST", "/api/drafts/commit", {
            "draftId": did, "reviewRevision": diff2["reviewRevision"],
            "requestId": "commit-still-selected-stale", "selectedIds": [p2_id, p3_id],
        })
        self.assertEqual(st_sel_bad, 409)

        # Uncheck stale p2_id -> selective commit of [p1_id, p3_id] succeeds cleanly!
        st_ok, committed = self._http_raw("POST", "/api/drafts/commit", {
            "draftId": did, "reviewRevision": diff2["reviewRevision"],
            "requestId": "commit-valid-subset", "selectedIds": [p1_id, p3_id],
        })
        self.assertEqual(st_ok, 200, committed)
        self.assertEqual(committed["appliedCount"], 2)
        op_id = committed["opId"]

        # 6. CLI `ops show --diff` redacts raw glossary markdown when personal=False
        op_detail_cli = run_cli_json(self.root, "ops", "show", op_id, "--diff")
        self.assertNotIn("Чистое определение p3", json.dumps(op_detail_cli, ensure_ascii=False))

        # 7. Owner manually edits p3 post-commit -> `ops undo <opId>` reports canUndo: false with conflicts[]
        rev_after = vault_api.glossary_owner_view(self.root)["revision"]
        vault_api.glossary_owner_apply(self.root, {
            "action": "save", "id": p3_id, "term": "TermThree",
            "definition": "Ручная правка владельца после коммита.", "scope": "vault",
        }, rev_after)
        undo_prev = run_cli_json(self.root, "ops", "undo", op_id)
        self.assertFalse(undo_prev["canUndo"])
        self.assertTrue(len(undo_prev["conflicts"]) >= 1)


if __name__ == "__main__":
    unittest.main()

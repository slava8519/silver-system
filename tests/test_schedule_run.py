from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from examples import working_vault
from second_brain.core import draft_store, op_log, op_log_db, schedule_store, storage
from second_brain.planning.api import Cycles, Planning
from second_brain.interfaces.web import webserver
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli, run_cli_json
else:
    from cli_test_helpers import run_cli, run_cli_json


class ScheduleRunTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = storage.initialize(self.base / "vault")
        self.state_home = self.base / "state_home"
        env_patch = patch.dict(os.environ, {"SECOND_BRAIN_STATE_HOME": str(self.state_home)})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.planning = Planning(self.root)
        self.cycles = Cycles(self.root)

    def _close_plan(self, title: str, day: int = 16) -> str:
        task = self.planning.create_task(f"Задача {title}", due="2026-11-20")
        plan = self.planning.create_plan(title)
        self.planning.add_task(plan["id"], task["id"])
        stamp = datetime(2026, 11, day, 10, tzinfo=timezone.utc)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return stamp.astimezone(tz)

        with patch("second_brain.planning.cycles.datetime", Clock):
            self.cycles.close(plan["id"], self.cycles.preview(plan["id"])["revision"])
        return str(plan["id"])

    def _snapshot_tree(self, root: Path) -> dict[str, bytes]:
        snap: dict[str, bytes] = {}
        for path in sorted(root.rglob("*")):
            if path.is_file() and path.name != ".second-brain.lock":
                snap[path.relative_to(root).as_posix()] = path.read_bytes()
        return snap

    def _http(
        self, server: webserver.VaultHTTPServer, method: str, path: str,
        payload: dict | None = None, *, cookie: str | None = None,
    ) -> tuple[int, dict[str, str], dict]:
        conn = HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
        try:
            headers: dict[str, str] = {}
            body = None
            if cookie is not None:
                headers["Cookie"] = cookie
            if payload is not None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
                headers["Origin"] = f"http://127.0.0.1:{server.server_port}"
                headers["X-Brain-Vault"] = server.vault_binding
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, json.loads(raw)
        finally:
            conn.close()

    def test_dry_run_performs_zero_disk_or_db_mutations(self) -> None:
        self._close_plan("План dry-run", 16)
        (self.root / "Inbox/dry.md").write_text("# Заметка\nТест dry-run.\n", encoding="utf-8")
        before = self._snapshot_tree(self.root)
        db_path = op_log_db.resolve_op_log_db_path(self.root)

        for job in ("health-check", "weekly-review", "nightly-inbox"):
            res = vault_api.schedule_run(self.root, job=job, dry_run=True)
            self.assertEqual(res["status"], "dry_run")
            self.assertTrue(res["dryRun"])
        self.assertFalse(db_path.exists())
        self.assertEqual(self._snapshot_tree(self.root), before)
        self.assertEqual(vault_api.list_schedule_runs(self.root)["total"], 0)

    def test_job_key_timezone_dst_transitions_and_no_timeout_override(self) -> None:
        vault_api.write_schedule_policy(self.root, {
            "schema_version": 1, "type": "schedule_policy", "policy_version": 1,
            "egress_mode": "local_only", "timezone": "America/New_York",
        })

        # Spring forward (2026-03-08, 23h local day) & Fall back (2026-11-01, 25h local day)
        # 2026-11-02T04:30Z is still 2026-11-01 23:30 EST in America/New_York!
        spring_utc = datetime(2026, 3, 8, 12, 0, tzinfo=timezone.utc)
        fall_morning_utc = datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc)
        fall_late_utc = datetime(2026, 11, 2, 4, 30, tzinfo=timezone.utc)

        r_spring = vault_api.schedule_run(self.root, job="health-check", now=spring_utc)
        self.assertEqual((r_spring["periodStart"], r_spring["periodEnd"]), ("2026-03-08", "2026-03-08"))
        self.assertTrue(r_spring["dstTransition"])
        self.assertEqual(r_spring["diagnosticReason"], "dst_transition")

        r_fall_1 = vault_api.schedule_run(self.root, job="health-check", now=fall_morning_utc)
        self.assertEqual((r_fall_1["periodStart"], r_fall_1["periodEnd"]), ("2026-11-01", "2026-11-01"))
        self.assertTrue(r_fall_1["dstTransition"])
        self.assertEqual(r_fall_1["diagnosticReason"], "dst_transition")

        # Same local DST day at 04:30Z produces exact same job_key and returns already_handled
        r_fall_2 = vault_api.schedule_run(self.root, job="health-check", now=fall_late_utc)
        self.assertEqual(r_fall_2["jobKey"], r_fall_1["jobKey"])
        self.assertEqual(r_fall_2["status"], "already_handled")
        self.assertEqual(r_fall_2["diagnosticReason"], "already_handled")
        self.assertTrue(r_fall_2["skipped"])

        # Atomic reservation & NO timeout override even if 'running' started 48h ago
        binding, _, _ = op_log_db.compute_directory_binding(self.root)
        stale_day = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
        stale_jkey = f"{binding}:health-check:2026-11-10:2026-11-10:America/New_York"
        reserved = schedule_store.reserve_schedule_run(
            self.root, job_key=stale_jkey, job="health-check", tz_name="America/New_York",
            period_start="2026-11-10", period_end="2026-11-10",
        )
        self.assertTrue(reserved["reserved"])
        dup_reserve = schedule_store.reserve_schedule_run(
            self.root, job_key=stale_jkey, job="health-check", tz_name="America/New_York",
            period_start="2026-11-10", period_end="2026-11-10",
        )
        self.assertFalse(dup_reserve["reserved"])

        db_path = op_log_db.resolve_op_log_db_path(self.root)
        old_ts = (stale_day - timedelta(hours=48)).isoformat(timespec="seconds")
        with op_log_db.write_tx(self.root) as (conn, _, _):
            conn.execute("UPDATE schedule_runs SET started_at=? WHERE job_key=?", (old_ts, stale_jkey))

        blocked = vault_api.schedule_run(self.root, job="health-check", now=stale_day)
        self.assertEqual(blocked["status"], "already_running")
        self.assertEqual(blocked["diagnosticReason"], "already_running")
        self.assertTrue(blocked["skipped"])
        self.assertEqual(schedule_store.get_schedule_run(self.root, stale_jkey)["status"], "running")

    def test_already_handled_and_linkage_survive_draft_prune_and_ops_gc(self) -> None:
        plan_id = self._close_plan("Переживший GC", 16)
        run1 = vault_api.schedule_run(self.root, job="weekly-review", plan_id=plan_id)
        self.assertEqual(run1["status"], "draft_created")
        self.assertEqual(run1["approvalMode"], "owner_review")
        did = run1["draftId"]
        jkey = run1["jobKey"]

        # Owner rejects draft, then draft_prune + ops_gc run -> schedule_runs preserves linkage & blocks re-creation
        diff = vault_api.diff_draft(self.root, did, personal=True, session_scope="s-own")
        vault_api.discard_draft(
            self.root, did, review_revision=diff["reviewRevision"],
            owner_session="s-own", interface="web", actor="manual", reason="not needed",
        )
        future_now = datetime.now(timezone.utc) + timedelta(days=20)
        p_plan = draft_store.prune_drafts(self.root, older_than_days=14, now=future_now)
        self.assertIn(did, p_plan["candidateDraftIds"])
        draft_store.prune_drafts(self.root, older_than_days=14, apply_revision=p_plan["previewRevision"], now=future_now)
        self.assertIsNone(draft_store.get_draft(self.root, did))

        gc_plan = op_log.plan_gc(self.root, keep_count=0, keep_days=1, max_operations=1)
        if gc_plan["pruneCount"] > 0:
            op_log.apply_gc(self.root, apply_revision=gc_plan["previewRevision"], keep_count=0, keep_days=1, max_operations=1)

        kept = schedule_store.get_schedule_run(self.root, jkey)
        self.assertIsNotNone(kept)
        self.assertEqual(kept["status"], "rejected")
        self.assertEqual(kept["decisionStatus"], "rejected")
        self.assertEqual(kept["discardReason"], "not needed")
        self.assertTrue(kept["summary"].get("prunedDraft"))

        rerun = vault_api.schedule_run(self.root, job="weekly-review", plan_id=plan_id)
        self.assertEqual(rerun["status"], "already_handled")
        self.assertTrue(rerun["skipped"])
        self.assertEqual(rerun["decisionStatus"], "rejected")

    def test_health_check_snapshot_warning_issues_incomplete_and_weekly_selection(self) -> None:
        # 1. health-check ok + --links
        ok_res = vault_api.schedule_run(self.root, job="health-check", include_links=True, now=datetime(2026, 11, 1, 12, tzinfo=timezone.utc))
        self.assertEqual((ok_res["status"], ok_res["exitCode"]), ("ok", 0))
        self.assertTrue(ok_res["snapshot"])
        self.assertIn("links", ok_res)

        # 2. snapshotWarning reported separately on snapshot persistence error
        with patch("second_brain.vault.check_snapshots.save", side_effect=OSError("disk full")):
            warn_res = vault_api.schedule_run(self.root, job="health-check", now=datetime(2026, 11, 2, 12, tzinfo=timezone.utc))
        self.assertIsNone(warn_res["snapshot"])
        self.assertIn("snapshotWarning", warn_res)

        # 3. issues -> exitCode 1 (CLI exits 1)
        (self.root / "Settings/Schedule.md").write_text(
            "---\ntype: schedule_policy\nschema_version: 1\negress_mode: bad_mode\n---\n", encoding="utf-8"
        )
        cli_iss = run_cli(self.root, "schedule-run", "--job", "health-check")
        self.assertEqual(cli_iss.returncode, 1)
        self.assertEqual(json.loads(cli_iss.stdout)["status"], "issues")

        # 4. incomplete (PENDING_JOURNAL present) -> exitCode 1
        (self.root / ".second-brain-forecast-pending.json").write_text("{corrupt", encoding="utf-8")
        inc_res = vault_api.schedule_run(self.root, job="health-check", now=datetime(2026, 11, 4, 12, tzinfo=timezone.utc))
        self.assertEqual((inc_res["status"], inc_res["exitCode"]), ("incomplete", 1))
        (self.root / ".second-brain-forecast-pending.json").unlink()
        (self.root / "Settings/Schedule.md").unlink()

        # 5. weekly-review: multiple closed plans -> needs_selection; open plan refused; replay after publish
        p1 = self._close_plan("Закрытый 1", 16)
        p2 = self._close_plan("Закрытый 2", 17)
        open_plan = self.planning.create_plan("Открытый")
        needs = vault_api.schedule_run(self.root, job="weekly-review")
        self.assertEqual((needs["status"], needs["diagnosticReason"]), ("needs_selection", "needs_selection"))
        self.assertEqual({c["id"] for c in needs["candidates"]}, {p1, p2})

        with self.assertRaises(ValueError):
            vault_api.schedule_run(self.root, job="weekly-review", plan_id=open_plan["id"])
        self.assertEqual(self.planning.view(open_plan["id"])["status"], "active")

        # Stage via schedule-run, commit via OwnerSession, then check replay on fresh job_key
        staged = vault_api.schedule_run(self.root, job="weekly-review", plan_id=p1)
        self.assertEqual(staged["status"], "draft_created")
        diff1 = vault_api.diff_draft(self.root, staged["draftId"], personal=True, session_scope="w1")
        vault_api.validate_draft(self.root, staged["draftId"], 1, persist=True)
        vault_api.commit_draft(
            self.root, staged["draftId"], review_revision=diff1["reviewRevision"],
            request_id="sched-wr-1", owner_session="w1", interface="web", actor="manual",
        )
        # Clear schedule_runs row to verify weekly-review replay path when report already exists on disk
        with op_log_db.write_tx(self.root) as (conn, _, _):
            conn.execute("DELETE FROM schedule_runs WHERE job_key=?", (staged["jobKey"],))
        rep = vault_api.schedule_run(self.root, job="weekly-review", plan_id=p1)
        self.assertEqual(rep["status"], "completed")
        self.assertTrue(rep["replayed"])

    def test_nightly_inbox_no_work_skip_reasons_synthetic_and_cli_web(self) -> None:
        # 1. Empty Inbox -> no_work
        empty = vault_api.schedule_run(self.root, job="nightly-inbox")
        self.assertEqual((empty["status"], empty["diagnosticReason"]), ("no_work", "no_work"))

        # 2. Synthetic 3-directions vault: unsupported + symlink + valid note
        syn_root = working_vault.generate(self.base / "synthetic")
        (syn_root / "Inbox/shot.png").write_bytes(b"\x89PNG\r\n")
        outside = self.base / "outside.md"
        outside.write_text("# secret\n", encoding="utf-8")
        (syn_root / "Inbox/link.md").symlink_to(outside)

        syn_res = vault_api.schedule_run(syn_root, job="nightly-inbox")
        self.assertEqual(syn_res["status"], "completed")
        self.assertEqual(syn_res["bytesOutbound"], 0)
        reasons = {s["path"]: s["reason"] for s in syn_res["skipped"]}
        self.assertEqual(reasons["Inbox/shot.png"], "unsupported_material")
        self.assertEqual(reasons["Inbox/link.md"], "unknown_visibility")
        self.assertEqual(vault_api.check_vault(syn_root)["status"], "ok")

        # 3. CLI rejects --allow-egress, exits 1 on refused_egress
        bad_flag = run_cli(self.root, "schedule-run", "--job", "nightly-inbox", "--allow-egress")
        self.assertNotEqual(bad_flag.returncode, 0)
        (self.root / "Inbox/one.md").write_text("# Item\nSimple text.\n", encoding="utf-8")
        vault_api.write_schedule_policy(self.root, {
            "schema_version": 1, "type": "schedule_policy", "policy_version": 1,
            "egress_mode": "opt_in", "timezone": "UTC", "allow_general_inbox": False,
            "tagged_sources": [], "opt_in_recipients": ["local-ai"],
            "jobs": {"nightly-inbox": {"allow_external": True}},
        })
        cli_refused = run_cli(self.root, "schedule-run", "--job", "nightly-inbox")
        self.assertEqual(cli_refused.returncode, 1)
        self.assertEqual(json.loads(cli_refused.stdout)["status"], "refused_egress")

        # 4. Web API: OwnerSession gating, stale_revision 409, schedule-runs & egress-audit + EN parity
        httpd, thread = webserver.start_background(self.root, port=0, language="en")
        self.addCleanup(webserver.stop_background, httpd, thread)
        cookie = httpd.owner.cookie

        for m, p, b in (
            ("GET", "/api/ops/schedule-runs", None),
            ("GET", "/api/ops/egress-audit", None),
            ("POST", "/api/personalization/schedule", {"action": "read"}),
        ):
            st, hdrs, _ = self._http(httpd, m, p, b, cookie=None)
            self.assertEqual(st, 403, f"{m} {p}")
            self.assertEqual(hdrs.get("cache-control"), "no-store")

        st_r, _, pol = self._http(httpd, "POST", "/api/personalization/schedule", {"action": "read"}, cookie=cookie)
        self.assertEqual(st_r, 200)
        st_stale, _, err_stale = self._http(
            httpd, "POST", "/api/personalization/schedule",
            {"expectedRevision": "0" * 64, "egress_mode": "local_only"}, cookie=cookie,
        )
        self.assertEqual(st_stale, 409)
        self.assertEqual(err_stale["error"], "stale_revision")

        st_w, _, written = self._http(
            httpd, "POST", "/api/personalization/schedule",
            {"expectedRevision": pol["revision"], "schema_version": 1, "type": "schedule_policy",
             "egress_mode": "opt_in", "timezone": "UTC", "allow_general_inbox": True,
             "opt_in_recipients": ["codex"], "jobs": {"nightly-inbox": {"allow_external": True, "recipient": "codex"}}},
            cookie=cookie,
        )
        self.assertEqual(st_w, 200)
        self.assertEqual(written["egress_mode"], "opt_in")

        # Run opt_in nightly-inbox -> 1 draft, 1 audit entry, check GET /api/ops/schedule-runs & egress-audit
        opt_res = vault_api.schedule_run(self.root, job="nightly-inbox")
        self.assertEqual(opt_res["status"], "draft_created")
        st_sr, h_sr, sr_body = self._http(httpd, "GET", "/api/ops/schedule-runs?lang=en", cookie=cookie)
        self.assertEqual(st_sr, 200)
        self.assertEqual(h_sr.get("cache-control"), "no-store")
        self.assertGreaterEqual(sr_body["total"], 1)

        st_ea, h_ea, ea_body = self._http(httpd, "GET", "/api/ops/egress-audit?lang=en", cookie=cookie)
        self.assertEqual(st_ea, 200)
        self.assertEqual(h_ea.get("cache-control"), "no-store")
        self.assertEqual(ea_body["total"], 1)


if __name__ == "__main__":
    unittest.main()

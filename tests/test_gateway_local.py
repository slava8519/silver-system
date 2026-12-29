"""Local gateway admission, telemetry, human approval and recovery on disposable vaults."""

from __future__ import annotations

import importlib
import json
import os
import sqlite3
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import TestCase
from unittest.mock import Mock, patch

from second_brain.core.api import ConflictError
from second_brain.gateway import api, catalog

REV = "a" * 64
FINGERPRINT = "f" * 64
APPROVAL = "c" * 64
MANIFEST = {
    "version": 2, "profile": "sample", "revision": REV, "groups": [], "sources": [],
    "local": {"modes": ["daily", "investigation"], "tools": sorted(catalog.LOCAL_TOOLS)},
}


class LocalGatewayTests(TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.home = base / "Private gateway"
        self.root = base / "Учебный пример"
        self.root.mkdir()
        self.now = 1800000000.0
        clock = SimpleNamespace(time=lambda: self.now)
        for module in ("dashboard", "local", "ledger", "group_policy"):
            patched = patch(f"second_brain.gateway.{module}.time", clock)
            patched.start()
            self.addCleanup(patched.stop)
        api.publish(self.home, self.root, MANIFEST, expected="")
        self.session = api.local_open(self.home, REV, "daily")

    def snapshot(self) -> dict[str, Any]:
        return api.status(self.home, self.root)

    def test_session_diagnosis_is_read_only_and_distinguishes_expiry_switch_and_rollback(self) -> None:
        def issue() -> str | None:
            return api.local_session_issue(self.home, self.root, REV, self.session, "daily")

        self.assertIsNone(issue())
        self.now += 89
        self.assertIsNone(issue())
        self.now += 1
        database = self.home / "gateway.sqlite3"
        before = (database.stat().st_mtime_ns, database.read_bytes())
        self.assertEqual(issue(), "session_ended")
        self.assertEqual(before, (database.stat().st_mtime_ns, database.read_bytes()))
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            api.local_heartbeat(self.home, self.session)
        self.session = api.local_open(self.home, REV, "daily")
        changed = dict(MANIFEST, revision="b" * 64)
        api.publish(self.home, self.root, changed, expected=REV)
        self.assertEqual(issue(), "profile_changed")
        api.publish(self.home, self.root, MANIFEST, expected=changed["revision"])
        self.assertEqual(issue(), "session_ended")
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            self.send()

    def test_session_diagnosis_requires_same_path_enabled_mode_and_unpaused_profile(self) -> None:
        other = self.root.parent / "alias"
        other.symlink_to(self.root, target_is_directory=True)
        changed = dict(MANIFEST, revision="b" * 64, local=dict(MANIFEST["local"], modes=["daily"]))
        api.publish(self.home, self.root, changed, expected=REV)
        self.assertIsNone(api.local_session_issue(self.home, other, REV, self.session, "daily"))
        self.assertIsNone(api.local_session_issue(self.home, self.root, REV, self.session, "investigation"))
        api.pause(self.home, self.root, "@local", True, self.snapshot()["revision"])
        self.assertIsNone(api.local_session_issue(self.home, self.root, REV, self.session, "daily"))

    def send(self, **args: str) -> str:
        api.local_check(self.home, self.session, "record_write", "write")
        return api.local_send(self.home, self.session, "record_write", "write", **args)

    def pending(self) -> str:
        with self.assertRaisesRegex(ValueError, "^confirmation_required:[a-f0-9]{24}$") as result:
            self.send(confirmation=APPROVAL)
        return str(result.exception).split(":")[1]

    def test_binding_reads_can_coexist_with_a_reserved_writer(self) -> None:
        with closing(sqlite3.connect(self.home / "gateway.sqlite3")) as writer:
            writer.execute("BEGIN IMMEDIATE")
            self.assertEqual(api.local_root(self.home, REV, session=self.session), self.root)
            self.assertEqual(api.active_revision(self.home), REV)
            self.assertEqual(self.snapshot()["local"]["sessions"], {"daily": 1})
            self.assertIn("project", api.project_checks(self.home, self.root))

    def test_worker_binding_rechecked_at_admission_and_before_send(self) -> None:
        for gate in (api.local_check, api.local_send):
            for wrong in ((self.root.parent, REV), (self.root, "b" * 64)):
                with self.assertRaisesRegex(ValueError, "stale_profile"):
                    gate(self.home, self.session, "record_write", "write", binding=wrong)
        self.assertFalse(self.snapshot()["local"]["operations"])
        binding = (self.root, REV)
        api.local_check(self.home, self.session, "record_write", "write", binding=binding)
        moved = self.root.rename(self.root.with_name("moved"))
        self.root.mkdir()
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            api.local_send(self.home, self.session, "record_write", "write", binding=binding)
        self.root.rmdir()
        moved.rename(self.root)
        self.assertEqual(self.snapshot()["local"]["operations"][0]["sent"], 0)

    def test_successes_only_define_the_percentile_and_unknown_requires_review(self) -> None:
        for _ in range(19):
            api.local_finish(self.home, self.send(), "ok")
        api.local_finish(self.home, self.send(), "refused", "conflict")
        api.local_check(self.home, self.session, "record_get", "read")
        pending = self.send()
        by_tool = {r["tool"]: r for r in self.snapshot()["local"]["operations"]}
        self.assertEqual(by_tool["record_get"]["sent"], 0)
        self.assertIsNone(by_tool["record_write"]["p95Ms"])
        self.assertEqual(by_tool["record_write"]["pending"], 1)
        self.now += .1
        api.local_finish(self.home, pending, "ok")
        operation = self.send()
        self.now += 90
        row = next(r for r in self.snapshot()["local"]["operations"] if r["tool"] == "record_write")
        self.assertEqual((row["completed"], row["p95Ms"], row["unknown"]), (20, 0, 1))
        reviewed = api.review(self.home, self.root, self.snapshot()["revision"], operation)
        row = next(r for r in reviewed["local"]["operations"] if r["tool"] == "record_write")
        self.assertEqual((row["unknown"], row["reviewed"]), (0, 1))
        self.now += 86400
        self.assertFalse(self.snapshot()["local"]["operations"])

    def test_gateway_home_must_stay_private_after_activation(self) -> None:
        if os.name == "posix":
            self.home.chmod(0o755)
            with self.assertRaises(PermissionError):
                api.local_root(self.home, REV, session=self.session)
            self.home.chmod(0o700)
        self.assertEqual(api.local_root(self.home, REV, session=self.session), self.root)

    def test_confirmations_are_bounded_without_displacing_existing_requests(self) -> None:
        sessions = [self.session] + [api.local_open(self.home, REV, "daily") for _ in range(3)]
        token = self.pending()
        for index, session in enumerate(sessions[:3]):
            for number in range(int(index == 0), 10):
                with self.assertRaisesRegex(ValueError, "confirmation_required"):
                    api.local_send(self.home, session, "record_write", "write", confirmation=f"{number:064x}")
            with self.assertRaisesRegex(ValueError, "queue_full"):
                api.local_send(self.home, session, "record_write", "write", confirmation=FINGERPRINT)
        with self.assertRaisesRegex(ValueError, "queue_full"):
            api.local_send(self.home, sessions[-1], "record_write", "write", confirmation=APPROVAL)
        self.assertEqual(token, self.pending())
        state = self.snapshot()
        self.assertEqual(len(state["local"]["pending"]), 30)
        api.review(self.home, self.root, state["revision"], token, confirmation=APPROVAL)
        api.local_finish(self.home, self.send(confirmation=APPROVAL), "ok")
        with self.assertRaisesRegex(ValueError, "confirmation_required"):
            api.local_send(self.home, sessions[-1], "record_write", "write", confirmation=APPROVAL)
        self.assertEqual(len(self.snapshot()["local"]["pending"]), 30)

    def test_readback_on_read_error_cannot_expand_investigation_grant(self) -> None:
        scoped = api.local_open(self.home, REV, "investigation")
        operation = api.local_send(self.home, scoped, "record_get", "read")
        with self.assertRaisesRegex(ValueError, "scope"):
            api.local_readback(self.home, scoped, operation)

    def test_strict_separation_of_legacy_and_versioned_profiles(self) -> None:
        local = MANIFEST["local"]
        for patch_data in (
            {"version": True}, {"version": 2.0}, {"version": 3},
            {"local": dict(local, modes=["unknown"])}, {"local": dict(local, tools=sorted(catalog.LOCAL_TOOLS)[1:])},
            {"local": dict(local, command="no")}, {"trusted": True}, {"sources": ["brain"]},
        ):
            with self.assertRaisesRegex(ValueError, "invalid_manifest"):
                api.publish(self.home, self.root, {**MANIFEST, **patch_data}, expected=REV)
        legacy_rev = "b" * 64
        legacy = {
            "profile": "daily", "revision": legacy_rev,
            "groups": [{"id": "test", "concurrency": 1, "perMinute": 1, "unitsPerMinute": 1}],
            "sources": [{"id": "brain", "group": "test", "tools": [
                {"name": "record_get", "cost": 1, "timeout": 1, "maxWindow": 0, "maxRows": 1},
            ]}],
        }
        api.publish(self.home, self.root, legacy, expected=REV)
        with self.assertRaisesRegex(ValueError, "scope"):
            api.local_open(self.home, legacy_rev, "daily")
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            api.local_root(self.home, legacy_rev)
        token = api.reserve(self.home, legacy_rev, "brain", "record_get", FINGERPRINT)
        api.finish(self.home, token, "ok")
        api.pause(self.home, self.root, "brain", True, self.snapshot()["revision"])
        api.publish(self.home, self.root, MANIFEST, expected=legacy_rev)
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            api.local_heartbeat(self.home, self.session)
        self.session = api.local_open(self.home, REV, "daily")
        api.local_finish(self.home, self.send(), "ok")
        api.publish(self.home, self.root, legacy, expected=REV)
        state = self.snapshot()
        self.assertTrue(state["sources"][0]["paused"])
        self.assertEqual(state["groups"][0]["units"], 1)

    def test_matching_publish_checks_lock_without_rewriting_state_or_revoking_session(self) -> None:
        # Byte and mtime checks also catch writes which do not change the state revision.
        self.pending()
        self.now += 60
        prepare = Mock()
        database = self.home / "gateway.sqlite3"
        before = (database.stat().st_mtime_ns, database.read_bytes())
        api.publish(self.home, self.root, MANIFEST, expected=REV, prepare=prepare)
        prepare.assert_called_once_with()
        self.assertEqual(before, (database.stat().st_mtime_ns, database.read_bytes()))
        api.local_heartbeat(self.home, self.session)
        self.assertTrue(self.snapshot()["local"]["pending"])

    def test_external_reservation_requires_a_live_investigation_in_the_same_transaction(self) -> None:
        mixed = {
            **MANIFEST, "revision": "b" * 64,
            "groups": [{"id": "test", "concurrency": 1, "perMinute": 10, "unitsPerMinute": 10}],
            "sources": [{"id": "brain", "group": "test", "tools": [
                {"name": "lookup", "cost": 1, "timeout": 1, "maxWindow": 0, "maxRows": 1},
            ]}],
        }
        api.publish(self.home, self.root, mixed, expected=REV)
        daily = api.local_open(self.home, mixed["revision"], "daily")
        investigation = api.local_open(self.home, mixed["revision"], "investigation")
        args = (self.home, mixed["revision"], "brain", "lookup", FINGERPRINT)
        for session in (None, daily):
            with self.assertRaisesRegex(ValueError, "scope"):
                api.reserve(*args, local_session=session)
        ticket = api.reserve(*args, local_session=investigation)
        api.finish(self.home, ticket, "ok")
        api.publish(self.home, self.root, MANIFEST, expected=mixed["revision"])
        api.publish(self.home, self.root, mixed, expected=REV)
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            api.reserve(*args, local_session=investigation)
        self.assertEqual(self.snapshot()["groups"][0]["calls"], 1)
        reopened = api.local_open(self.home, mixed["revision"], "investigation")
        self.now += 90
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            api.reserve(*args, local_session=reopened)

    def test_scoped_profile_and_pause_rechecked_at_send(self) -> None:
        scoped = api.local_open(self.home, REV, "investigation")
        self.assertEqual(api.local_root(self.home, REV, session=scoped), self.root)
        for tool, effect in (("open_web", "web"), ("record_write", "write"), ("record_get", "write"),
                             ("initialize", "extension"), ("vault_search", "read"), ("resources/read", "extension")):
            for gate in (api.local_check, api.local_send):
                with self.assertRaisesRegex(ValueError, "scope"):
                    gate(self.home, scoped, tool, effect)
        api.local_check(self.home, scoped, "record_get", "read")
        revision = self.snapshot()["revision"]
        paused = api.pause(self.home, self.root, "@local", True, revision)
        self.assertTrue(paused["local"]["paused"])
        self.assertEqual(paused["local"]["sessions"], {"daily": 1, "investigation": 1})
        api.local_heartbeat(self.home, scoped)
        with self.assertRaisesRegex(ValueError, "paused"):
            api.local_send(self.home, scoped, "record_get", "read")
        with self.assertRaises(ConflictError):
            api.pause(self.home, self.root, "@local", False, revision)
        api.pause(self.home, self.root, "@local", False, paused["revision"])
        token = api.local_send(self.home, scoped, "record_get", "read")
        api.local_finish(self.home, token, "ok")
        with self.assertRaisesRegex(ValueError, "invalid_operation"):
            api.local_finish(self.home, token, "ok")

    def test_readback_revokes_pending_approvals_and_enforces_both_gates(self) -> None:
        self.pending()
        operation = self.send(fingerprint=FINGERPRINT)
        other = api.local_open(self.home, REV, "daily")
        with self.assertRaisesRegex(ValueError, "invalid_operation"):
            api.local_readback(self.home, other, operation)
        fresh = api.local_readback(self.home, self.session, operation)
        self.assertNotEqual(fresh, self.session)
        state = self.snapshot()["local"]
        self.assertFalse(state["pending"])
        self.assertEqual([r["id"] for r in state["unknown"]], [operation])
        for gate in (api.local_check, api.local_send):
            with self.assertRaisesRegex(ValueError, "stale_profile"):
                gate(self.home, self.session, "record_get", "read")
            for name, effect in (("record_write", "write"), ("open_web", "web"), ("resources/read", "extension")):
                with self.assertRaisesRegex(ValueError, "scope"):
                    gate(self.home, fresh, name, effect)
        api.local_check(self.home, fresh, "record_get", "read")
        api.local_finish(self.home, api.local_send(self.home, fresh, "record_get", "read"), "ok")
        self.assertEqual(self.snapshot()["local"]["unresolved"], 1)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            api.local_send(self.home, other, "record_write", "write", fingerprint=FINGERPRINT)
        api.pause(self.home, self.root, "@local", True, self.snapshot()["revision"])
        with self.assertRaisesRegex(ValueError, "paused"):
            api.local_send(self.home, fresh, "record_get", "read")
        api.local_close(self.home, fresh)
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            api.local_check(self.home, fresh, "record_get", "read")

    def test_readback_cannot_reopen_revoked_or_completed_sessions(self) -> None:
        finished = self.send()
        api.local_finish(self.home, finished, "ok")
        with self.assertRaisesRegex(ValueError, "invalid_operation"):
            api.local_readback(self.home, self.session, finished)
        operation = self.send()
        newer = "b" * 64
        api.publish(self.home, self.root, dict(MANIFEST, revision=newer), expected=REV)
        api.publish(self.home, self.root, MANIFEST, expected=newer)
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            api.local_readback(self.home, self.session, operation)
        self.assertFalse(self.snapshot()["local"]["sessions"])

    def test_retargeted_symlink_and_detached_root_block_existing_sessions(self) -> None:
        link = self.root.with_name("symlink")
        link.symlink_to(self.root, target_is_directory=True)
        api.publish(self.home, link, MANIFEST, expected=REV)
        self.assertEqual(api.local_root(self.home, REV), link)
        link.unlink()
        other = self.root.with_name("Replacement")
        other.mkdir()
        link.symlink_to(other, target_is_directory=True)
        self.assertEqual(api.status(self.home, self.root, include_binding=True), {"configured": False, "bindingRequired": True})
        self.assertEqual(api.status(self.home, other, include_binding=True), {"configured": False})
        for check in (
            lambda: api.local_root(self.home, REV), lambda: api.local_heartbeat(self.home, self.session),
            lambda: self.send(), lambda: api.local_open(self.home, REV, "daily"),
        ):
            with self.assertRaisesRegex(ValueError, "stale_profile"):
                check()

    def test_model_cannot_approve_or_reuse_an_exact_intent(self) -> None:
        token = self.pending()
        self.assertEqual(token, self.pending())
        state = self.snapshot()
        self.assertNotIn(APPROVAL, json.dumps(state))
        for change in ({"confirmation": FINGERPRINT}, {"revision": "d" * 64}, {"root": self.root.parent}):
            args = dict(home=self.home, root=self.root, revision=state["revision"], operation=token, confirmation=APPROVAL)
            with self.assertRaises(ConflictError):
                api.review(**{**args, **change})
        confirmed = api.review(self.home, self.root, state["revision"], token, confirmation=APPROVAL)
        self.assertTrue(confirmed["local"]["pending"][0]["approved"])
        another = api.local_open(self.home, REV, "daily")
        with self.assertRaisesRegex(ValueError, "confirmation_required"):
            api.local_send(self.home, another, "record_write", "write", confirmation=APPROVAL)
        with self.assertRaisesRegex(ValueError, "confirmation_required"):
            self.send(confirmation=FINGERPRINT)
        api.local_finish(self.home, self.send(confirmation=APPROVAL), "refused", "conflict")
        self.assertNotEqual(token, self.pending())

    def test_approval_expires_and_is_cancelled_by_pause(self) -> None:
        token = self.pending()
        api.review(self.home, self.root, self.snapshot()["revision"], token, confirmation=APPROVAL)
        for _ in range(5):
            self.now += 60
            api.local_heartbeat(self.home, self.session)
        self.assertNotEqual(token, self.pending())
        state = api.pause(self.home, self.root, "@local", True, self.snapshot()["revision"])
        self.assertFalse(state["local"]["pending"])

    def test_abandoned_write_blocks_identical_attempt_until_review_even_after_a_day(self) -> None:
        operation = self.send(fingerprint=FINGERPRINT)
        self.now += 90
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            api.local_heartbeat(self.home, self.session)
        self.assertEqual(self.snapshot()["local"]["sessions"], {})
        self.now += 90000
        self.session = api.local_open(self.home, REV, "daily")
        state = self.snapshot()
        self.assertEqual(state["local"]["unknown"][0]["id"], operation)
        self.assertFalse(state["local"]["events"])
        self.assertFalse(state["local"]["operations"])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.send(fingerprint=FINGERPRINT)
        reviewed = api.review(self.home, self.root, state["revision"], operation)
        self.assertEqual(reviewed["local"]["unresolved"], 0)
        api.local_finish(self.home, self.send(fingerprint=FINGERPRINT), "error", "timeout")
        self.assertEqual(self.snapshot()["local"]["unresolved"], 1)

    def test_finish_failure_keeps_receipt_and_crash_recovery_does_not_repeat_write(self) -> None:
        operation = self.send()
        with patch("second_brain.gateway.local.transaction", side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                api.local_finish(self.home, operation, "ok")
        api.local_close(self.home, self.session)
        status = self.snapshot()["local"]
        self.assertEqual(status["unresolved"], 1)
        self.assertEqual(status["unknown"][0]["id"], operation)

    def test_admission_one_send_and_timing_window_without_private_data_or_breaker_for_conflicts(self) -> None:
        secret = "never-emit-diagnostic"
        api.local_reject(self.home, self.session, secret, secret, secret)
        for _ in range(3):
            api.local_finish(self.home, self.send(fingerprint=FINGERPRINT), "refused", "conflict")
        for index in range(1, 21):
            token = self.send(fingerprint=FINGERPRINT)
            self.now += index / 1000
            api.local_finish(self.home, token, "ok", secret)
        api.local_check(self.home, self.session, "record_write", "write")
        api.local_reject(self.home, self.session, "record_write", "write", "queue_timeout")
        status = self.snapshot()["local"]
        counters = next(item for item in status["operations"] if item["tool"] == "record_write")
        self.assertEqual((counters["allowed"], counters["sent"], counters["completed"]), (24, 23, 20))
        self.assertEqual((counters["denied"], counters["refused"], counters["p95Ms"]), (1, 3, 19))
        for value in (secret, self.session, FINGERPRINT, str(self.root), REV):
            self.assertNotIn(value, json.dumps(status, ensure_ascii=False))
        self.assertNotIn(secret.encode(), (self.home / "gateway.sqlite3").read_bytes())
        self.now += 86400
        self.assertFalse(self.snapshot()["local"]["operations"])
        with closing(sqlite3.connect(self.home / "gateway.sqlite3")) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_concurrent_sessions_and_retry_limit(self) -> None:
        def compete(session: str) -> str:
            try:
                return api.local_send(self.home, session, "record_write", "write", fingerprint=FINGERPRINT)
            except ValueError as exc:
                return str(exc)

        sessions = [api.local_open(self.home, REV, "daily") for _ in range(8)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(compete, sessions))
        self.assertEqual(outcomes.count("duplicate"), 7)
        api.local_finish(self.home, next(item for item in outcomes if item != "duplicate"), "ok")
        for _ in range(2):
            token = api.local_send(self.home, self.session, "record_get", "read", fingerprint=FINGERPRINT)
            api.local_finish(self.home, token, "error", "timeout")
        with self.assertRaisesRegex(ValueError, "retry_limit"):
            api.local_send(self.home, self.session, "record_get", "read", fingerprint=FINGERPRINT)

    def test_project_file_hints_never_echo_credentials_or_follow_links(self) -> None:
        codex = self.root / ".codex"
        codex.mkdir()
        (codex / "config.toml").write_text(
            '[mcp_servers.second-brain-gateway]\ncommand="python"\nargs=["--revision","' + REV + '"]\n'
            '[mcp_servers.second-brain]\nenabled=false\ncommand="second-brain-mcp"\n',
            encoding="utf-8",
        )
        claude = self.root / ".mcp.json"
        payload = json.dumps({"mcpServers": {"other": {
            "command": "python", "args": ["-I", "-m", "second_brain.mcp_server"],
            "env": {"PASSWORD": "do-not-export"},
        }}})
        claude.write_text(payload, encoding="utf-8")
        agents = self.root / ".agents"
        agents.mkdir()
        (agents / "mcp_config.json").write_text(json.dumps({
            "mcpServers": {"second-brain-gateway": {"args": ["--revision", FINGERPRINT]}},
        }), encoding="utf-8")
        state = api.project_checks(self.home, self.root)
        self.assertEqual(state["project"], {
            "Codex": "unchecked",
            "Claude Code": "direct", "Antigravity": "unchecked",
        })
        for value in (str(self.root), "PASSWORD", "do-not-export", FINGERPRINT, REV):
            self.assertNotIn(value, json.dumps(state))
        claude.rename(self.root.parent / "outside.json")
        claude.symlink_to(self.root.parent / "outside.json")
        self.assertEqual(api.project_checks(self.home, self.root)["project"]["Claude Code"], "unchecked")

    def test_project_hints_handle_launcher_and_revision_syntax(self) -> None:
        path = self.root / ".mcp.json"
        for args, expected in (
            (["run", "second-brain-gateway", "--revision=" + REV], "unchecked"),
            (["run", "second-brain-gateway", "serve", "--vault=/old", "--revision=" + REV], "legacy"),
            (["run", "second-brain-gateway", "--revision=" + REV, "--revision", REV], "unchecked"),
            (["run", "second-brain-gateway", "--revision=" + APPROVAL], "unchecked"),
            (["tool", "run", "second-brain-mcp"], "direct"),
            (["run", "second-brain", "mcp"], "direct"),
        ):
            path.write_text(json.dumps({"mcpServers": {"custom": {"command": "uv", "args": args}}}))
            self.assertEqual(api.project_checks(self.home, self.root)["project"]["Claude Code"], expected)

    def test_external_profile_distinguishes_old_launch_from_current_client(self) -> None:
        rev = "b" * 64
        api.publish(self.home, self.root, {
            "profile": "external", "revision": rev,
            "groups": [{"id": "test", "concurrency": 2, "perMinute": 20, "unitsPerMinute": 40}],
            "sources": [{"id": "logs", "group": "test", "tools": [
                {"name": "read", "cost": 2, "maxWindow": 600, "maxRows": 30, "timeout": 12}
            ]}],
        }, expected=REV)
        path = self.root / ".mcp.json"
        for flags, expected in (([], "gateway"), (["--vault", "/old"], "legacy")):
            args = [
                "-I", "-m", "second_brain_gateway", "serve",
                "--home", str(self.home), "--revision", rev, "--environment", "demo", *flags,
            ]
            path.write_text(json.dumps({"mcpServers": {"second-brain-gateway": {"command": sys.executable, "args": args}}}))
            self.assertEqual(api.project_checks(self.home, self.root)["project"]["Claude Code"], expected)

    def test_project_file_hints_parse_toml_without_tomllib(self) -> None:
        codex = self.root / ".codex"
        codex.mkdir()
        config = codex / "config.toml"
        config.write_text(
            '# Codex config\n'
            'model = "gpt-5"\n'
            '[features]\n'
            'shell_snapshot = true\n'
            '[[rules]]\n'
            'name = "example"\n'
            '[mcp_servers.second-brain-gateway]\n'
            'command = "python3"\n'
            'args = [\n'
            '  "-m",\n'
            '  "second_brain_gateway",\n'
            '  "--revision", # inline comment\n'
            f'  "{REV}",\n'
            ']\n'
            'env = { TOKEN = "do-not-leak" }\n'
            '[mcp_servers."second-brain.disabled"]\n'
            'disabled = true\n'
            'command = "second-brain-mcp"\n',
            encoding="utf-8",
        )
        real_import = importlib.import_module

        def without_tomllib(name: str, package: str | None = None) -> Any:
            if name == "tomllib":
                raise ModuleNotFoundError("No module named 'tomllib'")
            return real_import(name, package)

        with patch.object(importlib, "import_module", side_effect=without_tomllib):
            state = api.project_checks(self.home, self.root)
            self.assertEqual(state["project"]["Codex"], "unchecked")
            self.assertNotIn("do-not-leak", json.dumps(state))
            config.write_text(
                '[mcp_servers.second-brain-gateway]\n'
                'command = "python3"\n'
                f'args = ["-m", "second_brain_gateway", "serve", "--vault", "/old", "--revision", "{REV}"]\n',
                encoding="utf-8",
            )
            self.assertEqual(api.project_checks(self.home, self.root)["project"]["Codex"], "legacy")
            config.write_text('[mcp_servers.broken\ncommand = "python"\n', encoding="utf-8")
            self.assertEqual(api.project_checks(self.home, self.root)["project"]["Codex"], "unchecked")

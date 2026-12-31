"""Wave 2 regression tests for core primitives, personalization, search, and vault deduplication."""

from __future__ import annotations

import ast
from datetime import date, datetime, timezone
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import uuid

from second_brain.core import (
    api as core_api,
    archive_reader,
    calendar_phrases,
    citations,
    entry_matcher,
    evidence,
    fs_ops,
    link_sections,
    op_log,
    op_log_db,
    plan_transaction,
    primitives as core_primitives,
    schedule_store,
    source_lines,
    storage,
)
from second_brain.inbox import inbox_activity
from second_brain.interfaces.web import context_skills_web, glossary_web, personalization_web
from second_brain.personalization import api as pers_api, primitives as pers_primitives, repo_fs
from second_brain.reports import weekly_report
from second_brain.search import line_reader
from second_brain.vault import (
    api as vault_api,
    attention,
    context_bundle,
    context_state_sync,
    context_targets,
    egress_policy,
    history_archive,
    ops_common,
    ops_recovery,
    ops_visibility,
    scheduler,
    state_sync,
)
from second_brain.vault.lifecycle import gantt_links, okr_lifecycle

REPO_ROOT = Path(__file__).resolve().parent.parent


def _internal_imports(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "second_brain" or alias.name.startswith("second_brain."):
                    found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                if node.module:
                    found.add("." * node.level + node.module)
                else:
                    for alias in node.names:
                        found.add("." * node.level + alias.name)
            elif node.module and (node.module == "second_brain" or node.module.startswith("second_brain.")):
                found.add(node.module)
    return found


class Wave2CorePrimitivesTests(unittest.TestCase):
    """Verify Layer-0 core/primitives, entry_dates, IO/parsing, SQLite, and plan_transaction helpers."""

    def test_layer_zero_and_layer_one_import_boundaries(self) -> None:
        self.assertEqual(_internal_imports(REPO_ROOT / "second_brain/core/primitives.py"), set())
        self.assertLessEqual(
            _internal_imports(REPO_ROOT / "second_brain/core/storage.py"),
            {".fs_ops", ".types"},
        )
        self.assertLessEqual(
            _internal_imports(REPO_ROOT / "second_brain/core/plan_transaction.py"),
            {".storage", ".types"},
        )

    def test_primitives_and_core_api_exports(self) -> None:
        self.assertTrue(core_api.is_hex64("a" * 64))
        self.assertFalse(core_api.is_hex64("A" * 64))
        self.assertFalse(core_api.is_hex64("a" * 63))
        uid4 = str(uuid.uuid4())
        self.assertEqual(uid4, core_api.validate_uuidv4(uid4))
        req_uid = core_api.derive_request_uuid("scope:test", "req-1")
        self.assertEqual(req_uid, core_api.derive_request_uuid("scope:test", "req-1"))
        self.assertNotEqual(req_uid, core_api.derive_request_uuid("scope:test", "req-2"))
        with self.assertRaises(ValueError):
            core_api.validate_uuidv4("not-a-uuid")

        self.assertEqual(core_api.sha256_bytes(b"abc"), hashlib.sha256(b"abc").hexdigest())
        self.assertEqual(core_api.compact_json({"b": 1, "a": 2}), '{"a":2,"b":1}')
        self.assertEqual(core_api.sha256_json({"b": 1, "a": 2}), core_api.sha256_bytes(b'{"a":2,"b":1}'))

        now_s = core_api.now_utc_strict()
        self.assertIsNotNone(core_api.STRICT_UTC_RE.fullmatch(now_s))
        dt = core_api.parse_strict_utc("2026-06-15T12:34:56Z")
        self.assertEqual(dt, datetime(2026, 6, 15, 12, 34, 56, tzinfo=timezone.utc))
        with self.assertRaises(ValueError):
            core_api.parse_strict_utc("2026-06-15T12:34:56+00:00")

        self.assertEqual(core_api.loads_strict_json('{"k": 1}'), {"k": 1})
        with self.assertRaises(ValueError):
            core_api.loads_strict_json('{"k": 1, "k": 2}')
        with self.assertRaises(ValueError):
            core_api.loads_strict_json('{"k": NaN}')

        self.assertTrue(core_api.is_single_line("clean text"))
        self.assertFalse(core_api.is_single_line("line1\nline2"))
        self.assertFalse(core_api.is_single_line("bad\x00char"))
        self.assertIsNone(core_api.validate_request_id(None))
        self.assertEqual(core_api.validate_request_id("req-42", required=True), "req-42")
        with self.assertRaises(ValueError):
            core_api.validate_request_id(None, required=True)
        with self.assertRaises(ValueError):
            core_api.validate_request_id("a\nb")
        self.assertIsNotNone(core_api.UNSET)

    def test_quarter_date_helpers_and_russian_months_dedup(self) -> None:
        self.assertEqual(core_api.parse_quarter_period("2026-Q2"), (2026, 2))
        self.assertEqual(core_api.parse_quarter_period("2026-Q4"), (2026, 4))
        self.assertIsNone(core_api.parse_quarter_period("2026-Q5"))
        self.assertEqual(core_api.quarter_of_date(date(2026, 1, 1)), "2026-Q1")
        self.assertEqual(core_api.quarter_of_date(date(2026, 10, 31)), "2026-Q4")
        self.assertEqual(core_api.quarter_months_for(2026, 2), ["2026-04", "2026-05", "2026-06"])
        with self.assertRaises(ValueError):
            core_api.quarter_months_for(2026, 5)
        self.assertIs(core_api.RUSSIAN_MONTHS, calendar_phrases.RUSSIAN_MONTHS)
        self.assertIs(evidence.RUSSIAN_MONTHS, calendar_phrases.RUSSIAN_MONTHS)
        self.assertFalse(hasattr(inbox_activity, "_MONTHS"))
        self.assertIs(weekly_report.RUSSIAN_MONTHS, calendar_phrases.RUSSIAN_MONTHS)

    def test_parsing_io_archive_and_citation_helpers(self) -> None:
        self.assertIs(core_api.INLINE_CODE_RE, entry_matcher.INLINE_CODE_RE)
        self.assertIs(core_api.MD_LINK_RE, entry_matcher.MD_LINK_RE)
        self.assertIs(core_api.THEMATIC_BREAK, source_lines.THEMATIC_BREAK)
        self.assertEqual(core_api.id_marker_prefix("task"), "<!-- task-id:")
        self.assertEqual(link_sections.id_marker_prefix("project"), "<!-- project-id:")
        self.assertEqual(core_api.match_original_digest(f"Sources/Originals/{'f' * 64}.md"), "f" * 64)
        self.assertIsNone(core_api.match_original_digest("Notes/other.md"))

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ok_file = root / "note.md"
            ok_file.write_bytes(b"\xef\xbb\xbfhello\nworld\n")
            text, raw = core_api.read_regular_utf8_file(ok_file)
            self.assertEqual(text, "hello\nworld\n")
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            link = root / "sym.md"
            link.symlink_to(ok_file)
            with self.assertRaises(ValueError):
                core_api.read_regular_utf8_file(link)
            bin_file = root / "bin.md"
            bin_file.write_bytes(b"abc\x00def")
            with self.assertRaises(ValueError):
                core_api.read_regular_utf8_file(bin_file)
            with self.assertRaises(ValueError):
                core_api.read_regular_utf8_file(ok_file, max_bytes=4)

        lines = ["# Archive\n", "Line one\n", "Line two\n"]
        span_sha = core_api.sha256_bytes(b"Line one\nLine two\n")
        origin = {"ranges": [{"start": 1, "end": 2, "archiveStart": 2, "sha256": span_sha}]}
        archive_reader.verify_archive_origin_ranges(lines, origin, source_lines=["Line one\n", "Line two\n"])
        with self.assertRaises(ValueError):
            archive_reader.verify_archive_origin_ranges(lines, origin, source_lines=["Other\n", "Line two\n"])

        rec_id, line_no, ref, plan, sec = citations.validate_citation_shape({
            "id": "p1", "line": 3, "ref": "b" * 64, "archivePlan": "c" * 64, "section": f"{'d' * 64}.{'e' * 64}",
        })
        self.assertEqual((rec_id, line_no, ref, plan, sec), ("p1", 3, "b" * 64, "c" * 64, f"{'d' * 64}.{'e' * 64}"))
        with self.assertRaises(ValueError):
            citations.validate_citation_shape({"id": "p1", "line": 0, "ref": "b" * 64})

    def test_op_log_db_batch_gc_recovery_snapshot_and_plan_tx_builders(self) -> None:
        self.assertIs(op_log_db.sync_parent, fs_ops.sync_parent)
        self.assertIs(ops_recovery.sync_dir_path, fs_ops.sync_parent)
        self.assertEqual(core_api.VALID_JOBS, schedule_store.VALID_JOBS)

        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "vault"
            state_home = Path(tmp) / "state"
            storage.initialize(root)
            snap0 = core_api.read_recovery_snapshot(root, state_home=state_home)
            self.assertFalse(snap0["exists"])
            self.assertEqual(snap0["ops"], [])

            db_path = op_log.resolve_op_log_db_path(root, state_home=state_home)
            binding, _, _ = op_log.compute_directory_binding(root)
            conn = op_log_db.connect_op_log(db_path, readonly=False, expected_binding=binding)
            try:
                now_s = op_log_db.utc_now()
                # Insert 520 unreferenced blobs to exercise >500-item batched blob GC.
                for i in range(520):
                    op_log_db.store_blob_in_tx(conn, f"blob-{i}".encode("utf-8"), now_s)
                conn.commit()
                removed = op_log_db.gc_unreferenced_blobs(conn, set())
                conn.commit()
                self.assertEqual(removed, 520)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM blobs").fetchone()[0], 0)
            finally:
                conn.close()

            entry_snake = core_api.build_tx_entry(root, root / "Notes/a.md", None, b"hello", record_kind="note", record_id="n1")
            entry_camel = core_api.build_camel_tx_entry(root, (root / "Notes/b.md", b"old", None), record_kind="note", record_id="n2")
            self.assertEqual(entry_snake["action"], "create")
            self.assertEqual(entry_camel["action"], "delete")
            guards_all = core_api.build_file_guards([entry_snake, entry_camel])
            self.assertEqual([g["guard_type"] for g in guards_all], ["file_sha256", "file_absent"])
            guards_only_present = core_api.build_file_guards([entry_snake, entry_camel], include_absent=False)
            self.assertEqual(len(guards_only_present), 1)


class Wave2PersonalizationAndWebTests(unittest.TestCase):
    """Verify personalization primitives, context_repo size ceiling, PendingTokenStore, and direct vault_api calls."""

    def test_context_repo_shrunk_below_600_lines_and_api_exports(self) -> None:
        line_count = len((REPO_ROOT / "second_brain/personalization/context_repo.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(line_count, 600)
        for name in (
            "validate_target_shape", "target_key", "card_path_for", "version_path",
            "snapshot_card", "pick_alias_key", "CARD_FIELD_KEYS", "OPERATION_SET",
        ):
            self.assertTrue(hasattr(pers_api, name), f"Missing personalization.api.{name}")

        self.assertEqual(pers_api.validate_target_shape({"kind": "vault"}), {"kind": "vault"})
        self.assertEqual(pers_api.target_key({"kind": "source", "id": "env1", "sourceKey": "jira"}), ("source", "env1", "jira"))
        self.assertEqual(
            pers_api.pick_alias_key({"maxChars": 4000, "maxBytes": None}, "maxBytes", "max_bytes", extra_keys=("maxChars",), ignore_none=True),
            4000,
        )
        with self.assertRaises(ValueError):
            pers_api.pick_alias_key({"maxBytes": 3000, "max_bytes": 4000}, "maxBytes", "max_bytes")

    def test_repo_fs_safe_paths_and_sealed_publish(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "vault"
            storage.initialize(root)
            outside = Path(tmp) / "outside.txt"
            outside.write_text("secret", encoding="utf-8")
            link = root / "Settings/evil.json"
            link.symlink_to(outside)
            with self.assertRaises(repo_fs.ContextUnreadableError):
                repo_fs.safe_inside_vault(root, "Settings/evil.json")
            ctrl = {"schemaVersion": 1, "enabled": True, "generation": "g0", "seal": "0" * 64}
            updates = repo_fs.prepare_sealed_publish(
                root, ctrl, "Settings/State/preferences/context/control.json",
                {root / "Settings/State/preferences/context/a.json": b"{}\n"}, {}, fatal=False,
            )
            self.assertEqual(len(updates), 2)
            self.assertTrue(pers_primitives.HEX64_RE.fullmatch(ctrl["seal"]))

    def test_pending_token_store_domain_isolation_ttl_cap_and_hmac(self) -> None:
        store = personalization_web.PendingTokenStore(ttl_seconds=300.0, max_entries=3)
        digest_a = hashlib.sha256(b"payload-a").digest()
        digest_b = hashlib.sha256(b"payload-b").digest()
        with patch("second_brain.interfaces.web.personalization_web.monotonic", return_value=10.0):
            tok_ctx = store.issue("context", digest_a, ({"skillId": "u1"}, "fp1"))
            tok_gl = store.issue("glossary", digest_a, None)
            # Cross-domain consumption must fail without consuming the original token.
            with self.assertRaises(ValueError):
                store.consume("glossary", tok_ctx, digest_a)
            with self.assertRaises(ValueError):
                store.consume("context", tok_gl, digest_a)
            # Wrong digest must not consume.
            with self.assertRaises(ValueError):
                store.consume("context", tok_ctx, digest_b)
            # Correct domain succeeds once, replay fails.
            reserved, fp = store.consume("context", tok_ctx, digest_a)
            self.assertEqual((reserved, fp), ({"skillId": "u1"}, "fp1"))
            with self.assertRaises(ValueError):
                store.consume("context", tok_ctx, digest_a)

        # TTL expiry
        with patch("second_brain.interfaces.web.personalization_web.monotonic", return_value=400.0):
            with self.assertRaises(ValueError):
                store.consume("glossary", tok_gl, digest_a)

        # Cap eviction is per-domain
        with patch("second_brain.interfaces.web.personalization_web.monotonic", return_value=500.0):
            t1 = store.issue("context", digest_a, "m1")
            store.issue("context", digest_a, "m2")
            store.issue("context", digest_a, "m3")
            t4 = store.issue("context", digest_a, "m4")
            with self.assertRaises(ValueError):
                store.consume("context", t1, digest_a)
            self.assertEqual(store.consume("context", t4, digest_a), "m4")

        panel = personalization_web.OwnerPanel()
        self.assertIsInstance(panel.pending, personalization_web.PendingTokenStore)
        self.assertFalse(hasattr(panel, "context_pending"))
        self.assertFalse(hasattr(panel, "glossary_pending"))

    def test_web_envelopes_and_no_dynamic_getattr_in_glossary_adapters(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertNotEqual(
                context_skills_web.token_digest(root, {"action": "configure"}, "r1", domain="context"),
                context_skills_web.token_digest(root, {"action": "configure"}, "r1", domain="glossary"),
            )
        self.assertEqual(
            context_skills_web.parse_preview_envelope({"payload": {"action": "configure"}, "revision": "r1"}),
            ({"action": "configure"}, "r1"),
        )
        self.assertEqual(
            context_skills_web.parse_apply_envelope({"payload": {"action": "configure"}, "revision": "r1", "token": "t1"}),
            ({"action": "configure"}, "r1", "t1"),
        )
        self.assertEqual(
            context_skills_web.format_error_payload("stale_revision", {"stale_revision": "stale"})["error"],
            "stale_revision",
        )
        self.assertIs(glossary_web.format_error_payload, context_skills_web.format_error_payload)

        for rel in ("second_brain/interfaces/web/glossary_web.py", "second_brain/interfaces/cli/glossary_cli.py"):
            tree = ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr":
                    if node.args and isinstance(node.args[0], ast.Name) and node.args[0].id == "vault_api":
                        self.fail(f"Found dynamic getattr(vault_api, ...) in {rel}")


class Wave2SearchAndVaultTests(unittest.TestCase):
    """Verify search, ops_common, context target session, visibility, lifecycle, and scheduler dedup."""

    def test_ops_common_diff_utf8_chunk_guards_and_replay(self) -> None:
        # Cyrillic multi-byte UTF-8 boundary must never split a code point.
        raw = "Привет мир 🚀".encode("utf-8")
        first = ops_common.utf8_chunk(raw, offset=0, limit=5)
        second = ops_common.utf8_chunk(raw, offset=first["nextOffset"], limit=64)
        self.assertEqual(first["text"] + second["text"], "Привет мир 🚀")
        self.assertTrue(first["truncated"])
        self.assertFalse(second["truncated"])

        suppressed = ops_common.build_unified_diff_payload([("a.md", b"1\n", b"2\n")], offset=0, limit=100, suppressed=True)
        self.assertTrue(suppressed["suppressed"])
        self.assertEqual(suppressed["text"], "")
        shown = ops_common.build_unified_diff_payload([("a.md", b"old\n", b"new\n")], offset=0, limit=500, suppressed=False)
        self.assertFalse(shown["suppressed"])
        self.assertIn("-old", shown["text"])
        self.assertIn("+new", shown["text"])

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            note = root / "Notes/doc.md"
            note.parent.mkdir(parents=True)
            note.write_bytes(b"v1")
            ops_common.verify_exact_case_paths(root, ["Notes/doc.md"])
            with self.assertRaises(op_log.OpLogConflictError):
                ops_common.verify_exact_case_paths(root, ["Notes/doc.md", "Notes/doc.md"])
            conflicts: list[dict[str, object]] = []
            ops_common.verify_source_revision_guard(
                root, {"path": "Notes/doc.md", "sha256": core_api.sha256_bytes(b"v1")}, conflicts,
            )
            self.assertEqual(conflicts, [])
            ops_common.verify_source_revision_guard(
                root, {"path": "Notes/doc.md", "sha256": core_api.sha256_bytes(b"v2")}, conflicts,
            )
            self.assertEqual(conflicts[0]["code"], "source_changed")

        replayed = ops_common.replay_simple_receipt(
            {"outcome": "COMMITTED", "receipt": {"ok": True}, "replayUntil": "2027-01-01T00:00:00Z"},
            incomplete_msg="inc", aborted_msg="ab",
        )
        self.assertTrue(replayed["replayed"])
        with self.assertRaises(ops_recovery.OpLogOutcomeUnknownError):
            ops_common.replay_simple_receipt({"outcome": "INCOMPLETE"}, incomplete_msg="inc", aborted_msg="ab")
        with self.assertRaises(op_log.OpLogConflictError):
            ops_common.replay_simple_receipt({"outcome": "ABORTED"}, incomplete_msg="inc", aborted_msg="ab")

        priv_rec = ops_common.compact_receipt(
            "close_with_cascade", {"secret": "hidden"},
            op_id="op1", seq=1, request_id="r1", entry_count=1, preview_confirmed=True, private=True,
        )
        self.assertTrue(priv_rec["redacted"])
        self.assertNotIn("secret", priv_rec)

    def test_visibility_lifecycle_scheduler_and_state_sync_dedup(self) -> None:
        self.assertEqual(ops_visibility.norm_rel("./People\\a.md"), "People/a.md")
        self.assertTrue(ops_visibility.is_private_path("People/alice.md"))
        self.assertTrue(ops_visibility.PRIVATE_LINK_RE.search("See Settings/Owner.md"))
        self.assertFalse(hasattr(egress_policy, "_HEX64_RE"))
        self.assertFalse(hasattr(egress_policy, "_DEFAULT_TAGGED_PREFIXES"))
        self.assertFalse(hasattr(egress_policy, "_PRIVATE_REF_RE"))

        comment_line = 'Event <!-- brain-project-entry: {"sources":[{"id":"n1","path":"Notes/n1.md"}]} -->'
        self.assertEqual(ops_visibility.extract_comment_sources(comment_line), [{"id": "n1", "path": "Notes/n1.md"}])

        self.assertTrue(gantt_links.has_frozen_reference({"nested": [{"ownerKey": "result/kr1"}]}, "kr1"))
        self.assertFalse(gantt_links.has_frozen_reference({"text": "kr1"}, "kr1"))
        self.assertFalse(hasattr(okr_lifecycle, "delete_okr_card"))
        self.assertFalse(hasattr(okr_lifecycle, "archive_okr_card"))
        self.assertTrue(callable(vault_api.delete_okr_card))
        self.assertTrue(callable(vault_api.archive_okr_card))

        self.assertEqual((history_archive.DIRECTION_KEEP_DAYS, history_archive.DIRECTION_MIN_KEPT, history_archive.DIRECTION_MAX_LIVE), (14, 5, 12))
        self.assertIs(scheduler.SUPPORTED_JOBS, core_api.VALID_JOBS)
        self.assertIs(state_sync.emit_finding, context_state_sync.emit_finding)
        self.assertIs(context_targets.TARGET_KINDS, pers_api.TARGET_KINDS)

        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "vault"
            storage.initialize(root)
            (root / "Inbox/a.md").write_text("# Note A\n", encoding="utf-8")
            (root / "Inbox/raw.pdf").write_bytes(b"%PDF-1.4")
            (root / "Inbox/.hidden.md").write_text("hidden\n", encoding="utf-8")
            (root / "Inbox/Transcripts").mkdir(parents=True, exist_ok=True)
            (root / "Inbox/Transcripts/t.md").write_text("skip\n", encoding="utf-8")
            scanned = scheduler.scan_nightly_inbox_files(root, check_utf8=True, include_raw=True)
            by_path = {row["path"]: row for row in scanned}
            self.assertEqual(set(by_path.keys()), {"Inbox/a.md", "Inbox/raw.pdf"})
            self.assertEqual(by_path["Inbox/a.md"]["kind"], "candidate")
            self.assertEqual(by_path["Inbox/raw.pdf"]["kind"], "unsupported_material")
            self.assertTrue(callable(line_reader.read_shared_person_line))
            self.assertTrue(callable(context_bundle.build_context_bundle))
            self.assertTrue(callable(attention.overview_attention))


if __name__ == "__main__":
    unittest.main()

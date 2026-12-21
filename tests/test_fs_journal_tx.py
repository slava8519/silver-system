from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain.core import fs_ops, storage


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FsJournalTxTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name).resolve() / "vault")

    def test_legacy_pre_1a4_pending_journal_parses_and_recovers_identically(self) -> None:
        project_rel = "Projects/P1.md"
        state_rel = "Settings/State/projects/p1.json"
        processed_rel = f"Sources/Processed/{'a' * 64}.md"
        receipt_rel = f"Settings/State/receipts/{'a' * 64}.json"

        p_path = self.root / project_rel
        s_path = self.root / state_rel
        proc_path = self.root / processed_rel
        rec_path = self.root / receipt_rel

        before_proj = b"before-proj\n"
        after_proj = b"after-proj\n"
        before_state = b'{"v":1}\n'
        after_state = b'{"v":2}\n'
        after_proc = b"# Processed\n"
        after_rec = b'{"r":1}\n'
        after_orig = b"# Original\n"
        orig_rel = f"Sources/Originals/{_sha256(after_orig)}.md"
        orig_path = self.root / orig_rel
        for path in (p_path, s_path, proc_path, rec_path, orig_path):
            path.parent.mkdir(parents=True, exist_ok=True)

        p_path.write_bytes(after_proj)
        s_path.write_bytes(after_state)
        proc_path.write_bytes(after_proc)
        rec_path.write_bytes(after_rec)
        orig_path.write_bytes(after_orig)

        # Legacy list-only PENDING_JOURNAL without reason/opKind fields
        legacy_entries = [
            {"path": project_rel, "before": before_proj.decode("utf-8"), "afterHash": _sha256(after_proj)},
            {"path": state_rel, "before": before_state.decode("utf-8"), "afterHash": _sha256(after_state), "pairedPath": project_rel},
            {"path": processed_rel, "before": None, "afterHash": _sha256(after_proc)},
            {"path": receipt_rel, "before": None, "afterHash": _sha256(after_rec), "pairedPath": processed_rel},
            {"path": orig_rel, "before": None, "afterHash": _sha256(after_orig)},
        ]
        fs_ops.tx_journal(self.root).write_bytes(json.dumps(legacy_entries).encode("utf-8"))

        versions, paired = fs_ops.tx_read_journal(self.root)
        self.assertEqual(versions[p_path], (before_proj, _sha256(after_proj)))
        self.assertEqual(paired[s_path], p_path)
        self.assertEqual(paired[rec_path], proc_path)
        self.assertEqual(fs_ops.visible_version(p_path, after_proj, versions), before_proj)
        self.assertIsNone(fs_ops.visible_version(proc_path, after_proc, versions))

        # External edit on project card blocks overwrite while still rolling back untouched files
        external_proj = b"external-owner-edit\n"
        p_path.write_bytes(external_proj)
        with self.assertRaises(fs_ops.ConflictError):
            fs_ops.recover_files(self.root, fs_ops.replace_bytes)
        self.assertEqual(p_path.read_bytes(), external_proj)
        # Paired state was NOT reverted because paired project card was externally edited
        self.assertEqual(s_path.read_bytes(), after_state)
        self.assertFalse(proc_path.exists())
        self.assertFalse(rec_path.exists())
        self.assertFalse(orig_path.exists())
        self.assertFalse(fs_ops.tx_journal(self.root).exists())

    def test_explicit_reason_matrix_and_fail_closed_validation(self) -> None:
        raw_inbox = b"# Meeting\nNotes from sync.\n"
        digest = _sha256(raw_inbox)
        arr_rel = f"Sources/Arrivals/{digest}.md"
        orig_rel = f"Sources/Originals/{digest}.md"
        proc_rel = f"Sources/Processed/{digest}.md"
        rec_rel = f"Settings/State/receipts/{digest}.json"
        hist_rel = f"Settings/State/history_links/{'c' * 64}.json"

        # 1. tx_allowed_path matrix
        self.assertFalse(fs_ops.tx_allowed_path(Path("Inbox/Note.md"), reason=None, action="delete"))
        self.assertTrue(fs_ops.tx_allowed_path(Path("Inbox/Note.md"), reason="inbox_archive_move", action="delete"))
        self.assertFalse(fs_ops.tx_allowed_path(Path("Inbox/Note.md"), reason="inbox_consume_original_verified", original_hash=None, action="delete"))
        self.assertTrue(fs_ops.tx_allowed_path(Path("Inbox/Note.md"), reason="inbox_consume_original_verified", original_hash=digest, action="delete"))
        self.assertTrue(fs_ops.tx_allowed_path(Path("Inbox/Note.md"), reason="undo_inbox_consume", action="create"))

        for ext in (".md", ".txt", ".png", ".pdf"):
            self.assertTrue(fs_ops.tx_allowed_path(Path(f"Archive/Inbox/item{ext}"), reason="inbox_archive_move", action="create"))
            self.assertTrue(fs_ops.tx_allowed_path(Path(f"Archive/Inbox/item{ext}"), reason="undo_inbox_consume", action="delete"))
            self.assertFalse(fs_ops.tx_allowed_path(Path(f"Archive/Inbox/item{ext}"), reason=None, action="create"))

        self.assertTrue(fs_ops.tx_allowed_path(Path(arr_rel), reason="inbox_arrival", action="create"))
        self.assertTrue(fs_ops.tx_allowed_path(Path(arr_rel), reason="undo_inbox_consume", action="delete"))
        self.assertFalse(fs_ops.tx_allowed_path(Path("Sources/Arrivals/not-hex.md"), reason="inbox_arrival", action="create"))
        self.assertFalse(fs_ops.tx_allowed_path(Path("Notes/Bad.md"), reason="inbox_arrival", action="create"))

        self.assertTrue(fs_ops.tx_allowed_path(Path(orig_rel), original_hash=digest, action="create"))
        self.assertFalse(fs_ops.tx_allowed_path(Path(orig_rel), original_hash=digest, action="update"))
        self.assertFalse(fs_ops.tx_allowed_path(Path(orig_rel), original_hash=digest, action="delete"))
        self.assertFalse(fs_ops.tx_allowed_path(Path(f"Sources/Originals/{digest}.png"), original_hash=digest, action="create"))

        for state_rel in (proc_rel, rec_rel, hist_rel):
            self.assertTrue(fs_ops.tx_allowed_path(Path(state_rel), action="create"))
            self.assertTrue(fs_ops.tx_allowed_path(Path(state_rel), reason="undo_inbox_consume", action="delete"))
            self.assertFalse(fs_ops.tx_allowed_path(Path(state_rel), reason=None, action="delete"))

        # 2. Invalid/malformed reasons or missing original fail closed with ConflictError
        inbox_p = self.root / "Inbox/Note.md"
        inbox_p.write_bytes(raw_inbox)
        with self.assertRaises(fs_ops.ConflictError):
            fs_ops.publish_files(self.root, [(inbox_p, raw_inbox, None)], fs_ops.replace_bytes, reason="bad_reason")
        with self.assertRaises(fs_ops.ConflictError):
            fs_ops.publish_files(self.root, [(inbox_p, raw_inbox, None)], fs_ops.replace_bytes, reason="inbox_consume_original_verified")
        with self.assertRaises(fs_ops.ConflictError):
            fs_ops.publish_files(
                self.root, [(inbox_p, raw_inbox, None)], fs_ops.replace_bytes,
                reason="inbox_consume_original_verified", original_hash="a" * 64,
            )

        # Malformed journal reasons / conflicting reason vs opKind fail closed
        for bad_doc in (
            {"reason": "bogus", "entries": [{"path": "Notes/A.md", "before": None, "afterHash": digest}]},
            {"reason": "inbox_archive_move", "opKind": "undo_inbox_consume", "entries": [{"path": "Notes/A.md", "before": None, "afterHash": digest}]},
            [{"path": "Inbox/Note.md", "before": "x", "afterHash": None, "reason": "inbox_consume_original_verified"}],
        ):
            fs_ops.tx_journal(self.root).write_bytes(json.dumps(bad_doc).encode("utf-8"))
            with self.assertRaises(fs_ops.ConflictError):
                fs_ops.tx_read_journal(self.root)
        fs_ops.tx_journal(self.root).unlink()

        # 3. Full forward publish with per-entry reasons + created original, then undo_inbox_consume publish
        orig_p = self.root / orig_rel
        arr_p = self.root / arr_rel
        arch_p = self.root / "Archive/Inbox/Note.md"
        proc_p = self.root / proc_rel
        rec_p = self.root / rec_rel
        hist_p = self.root / hist_rel

        arr_b = b"---\ntype: inbox_arrival\n---\n"
        proc_b = b"# Processed\n"
        rec_b = b'{"receipt":1}\n'
        hist_b = b'{"link":1}\n'
        forward_changes = [
            (orig_p, None, raw_inbox),
            (arr_p, None, arr_b, None, "inbox_arrival"),
            (arch_p, None, raw_inbox, None, "inbox_archive_move"),
            (inbox_p, raw_inbox, None, None, "inbox_archive_move"),
            (proc_p, None, proc_b),
            (rec_p, None, rec_b, proc_p),
            (hist_p, None, hist_b),
        ]
        fs_ops.publish_files(self.root, forward_changes, fs_ops.replace_bytes)
        self.assertFalse(inbox_p.exists())
        self.assertTrue(orig_p.is_file() and arch_p.is_file() and arr_p.is_file() and hist_p.is_file())

        undo_changes = [
            (inbox_p, None, raw_inbox, None, "undo_inbox_consume"),
            (arch_p, raw_inbox, None, None, "undo_inbox_consume"),
            (arr_p, arr_b, None, None, "undo_inbox_consume"),
            (rec_p, rec_b, None, proc_p, "undo_inbox_consume"),
            (proc_p, proc_b, None, None, "undo_inbox_consume"),
            (hist_p, hist_b, None, None, "undo_inbox_consume"),
        ]
        fs_ops.publish_files(self.root, undo_changes, fs_ops.replace_bytes, original_hash=digest)
        self.assertEqual(inbox_p.read_bytes(), raw_inbox)
        self.assertTrue(orig_p.is_file())
        for removed in (arch_p, arr_p, proc_p, rec_p, hist_p):
            self.assertFalse(removed.exists())

    def test_inbox_consume_original_verified_deletion_and_attachment_archive(self) -> None:
        raw_txt = b"Verified consume text\n"
        digest = _sha256(raw_txt)
        inbox_p = self.root / "Inbox/Consume.md"
        orig_p = self.root / f"Sources/Originals/{digest}.md"
        inbox_p.write_bytes(raw_txt)

        # Creating original in same transaction satisfies inbox_consume_original_verified
        fs_ops.publish_files(
            self.root,
            [(orig_p, None, raw_txt), (inbox_p, raw_txt, None, None, "inbox_consume_original_verified")],
            fs_ops.replace_bytes,
        )
        self.assertFalse(inbox_p.exists())
        self.assertTrue(orig_p.is_file())

        # Attachment copy in Archive/Inbox/*.png + rollback on conflict
        img = self.root / "Archive/Inbox/photo.png"
        conflict_target = self.root / "Notes/Conflict.md"
        conflict_target.write_bytes(b"already-here")
        with self.assertRaises(fs_ops.ConflictError):
            fs_ops.publish_files(
                self.root,
                [(img, None, b"\x89PNG\r\n", None, "inbox_archive_move"), (conflict_target, None, b"new")],
                fs_ops.replace_bytes,
            )
        self.assertFalse(img.exists())

    def test_nested_inbox_subdirs_case_insensitive_md_and_reject_transcripts(self) -> None:
        raw_a = b"# Nested sync\n"
        raw_b = b"# Uppercase MD\n"
        raw_r = b"# Pending recover\n"
        digest_a, digest_b, digest_r = _sha256(raw_a), _sha256(raw_b), _sha256(raw_r)

        for rel, dig in (("Inbox/Approved/sync.md", digest_a), ("Inbox/Team/Sub/NOTE.MD", digest_b)):
            self.assertTrue(fs_ops.tx_allowed_path(Path(rel), reason="inbox_archive_move", action="delete"))
            self.assertTrue(fs_ops.tx_allowed_path(Path(rel), reason="inbox_consume_original_verified", original_hash=dig, action="delete"))
            self.assertTrue(fs_ops.tx_allowed_path(Path(rel), reason="undo_inbox_consume", action="create"))
        for bad in ("Inbox/Transcripts/call.md", "Inbox/Transcripts/sub/call.MD", "Inbox/Approved/img.png"):
            self.assertFalse(fs_ops.tx_allowed_path(Path(bad), reason="inbox_archive_move", action="delete"))
            self.assertFalse(fs_ops.tx_allowed_path(Path(bad), reason="undo_inbox_consume", action="create"))

        nested_a = self.root / "Inbox/Approved/sync.md"
        nested_b = self.root / "Inbox/Team/NOTE.MD"
        nested_a.parent.mkdir(parents=True, exist_ok=True)
        nested_b.parent.mkdir(parents=True, exist_ok=True)
        nested_a.write_bytes(raw_a)
        nested_b.write_bytes(raw_b)
        arch_a = self.root / "Archive/Inbox/Approved/sync.md"
        orig_b = self.root / f"Sources/Originals/{digest_b}.md"
        fs_ops.publish_files(
            self.root,
            [
                (arch_a, None, raw_a, None, "inbox_archive_move"),
                (nested_a, raw_a, None, None, "inbox_archive_move"),
                (orig_b, None, raw_b),
                (nested_b, raw_b, None, None, "inbox_consume_original_verified"),
            ],
            fs_ops.replace_bytes,
            original_hash=digest_b,
        )
        self.assertFalse(nested_a.exists() or nested_b.exists())
        self.assertTrue(arch_a.is_file() and orig_b.is_file())

        # Pending journal recovery on nested Inbox/<subdir>/<name>.MD succeeds (rolls back cleanly)
        rec_inbox = self.root / "Inbox/Approved/recover.MD"
        rec_arch = self.root / "Archive/Inbox/Approved/recover.MD"
        rec_arch.parent.mkdir(parents=True, exist_ok=True)
        rec_arch.write_bytes(raw_r)
        journal_path = fs_ops.tx_journal(self.root)
        journal_path.write_text(
            json.dumps({
                "reason": "inbox_archive_move",
                "originalHash": digest_r,
                "entries": [
                    {"path": "Archive/Inbox/Approved/recover.MD", "before": None, "afterHash": digest_r},
                    {"path": "Inbox/Approved/recover.MD", "before": raw_r.decode("utf-8"), "afterHash": None},
                ],
            }),
            encoding="utf-8",
        )
        fs_ops.recover_files(self.root, fs_ops.replace_bytes)
        self.assertEqual(rec_inbox.read_bytes(), raw_r)
        self.assertFalse(rec_arch.exists())
        self.assertFalse(journal_path.exists())


if __name__ == "__main__":
    unittest.main()

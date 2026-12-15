"""Preserve edits and source identity across extraction outside the write lock."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from second_brain.core import storage
from second_brain.inbox.api import extract_inbox_text


class ExtractionIntegrityTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault")
        self.rel = "Inbox/scan.png"
        self.path = self.root / self.rel
        self.path.write_bytes(b"synthetic-image")
        self.digest = sha256(self.path.read_bytes()).hexdigest()

    @staticmethod
    def extracted(path: Path, *, max_pages: int) -> dict:
        return {"extractor": "fake", "pages": [{"page": 1, "text": "Test extraction."}]}

    def test_extraction_never_overwrites_occupied_names_or_matching_body_text(self) -> None:
        primary = self.root / "Inbox/scan.ocr.md"
        fallback = self.root / f"Inbox/scan-{self.digest[:8]}.ocr.md"
        primary.write_text(f'User text.\nsource_sha256: "{self.digest}"\n', encoding="utf-8")
        fallback.write_text("Another manual note.", encoding="utf-8")
        before = {path: path.read_bytes() for path in (primary, fallback)}
        saved = extract_inbox_text(self.root, self.rel, force=True, extractor_fn=self.extracted)
        self.assertNotIn(self.root / saved["path"], before)
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        self.assertTrue(extract_inbox_text(self.root, self.rel, extractor_fn=self.extracted)["reused"])

    def test_source_change_during_extraction_does_not_publish_stale_attribution(self) -> None:
        def change(path: Path, *, max_pages: int) -> dict:
            path.write_bytes(b"different-image")
            return self.extracted(path, max_pages=max_pages)

        with self.assertRaises(storage.ConflictError):
            extract_inbox_text(self.root, self.rel, extractor_fn=change)
        self.assertFalse(list((self.root / "Inbox").glob("*.ocr.md")))

    def test_force_respects_an_intervening_owner_edit(self) -> None:
        saved = extract_inbox_text(self.root, self.rel, extractor_fn=self.extracted)
        sidecar = self.root / saved["path"]
        manual = sidecar.read_bytes() + b"\nOwner correction.\n"

        def change(path: Path, *, max_pages: int) -> dict:
            sidecar.write_bytes(manual)
            return self.extracted(path, max_pages=max_pages)

        with self.assertRaises(storage.ConflictError):
            extract_inbox_text(self.root, self.rel, force=True, extractor_fn=change)
        self.assertEqual(sidecar.read_bytes(), manual)

    def test_concurrent_extraction_of_one_version_reuses_the_committed_result(self) -> None:
        barrier = Barrier(2, timeout=5)

        def extract(path: Path, *, max_pages: int) -> dict:
            barrier.wait()
            return self.extracted(path, max_pages=max_pages)

        with ThreadPoolExecutor(max_workers=2) as pool:
            rows = list(pool.map(lambda _: extract_inbox_text(self.root, self.rel, extractor_fn=extract), range(2)))
        self.assertEqual(sorted(row["reused"] for row in rows), [False, True])
        self.assertEqual(rows[0]["path"], rows[1]["path"])
        self.assertEqual(len(list((self.root / "Inbox").glob("*.ocr.md"))), 1)

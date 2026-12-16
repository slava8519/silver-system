"""Private OCR cache tests use a compiler stub and disposable directories."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from second_brain.inbox import extract_macos as ocr


class LocalHelperTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.cache = self.root / "xdg"
        for patch in (mock.patch.dict(os.environ, XDG_CACHE_HOME=str(self.cache)),
                      mock.patch.object(ocr.tempfile, "gettempdir", return_value=str(self.root))):
            patch.start()
            self.addCleanup(patch.stop)

    def test_rejects_unsafe_cache_including_fallback(self) -> None:
        if os.name != "posix":
            return
        self.cache.mkdir()
        (self.cache / "second-brain").symlink_to(self.root, target_is_directory=True)
        fallback = self.root / f"second-brain-ocr-{os.getuid()}"
        self.assertEqual(ocr._cache_dir(), fallback)
        fallback.chmod(0o755)
        with self.assertRaises(OSError):
            ocr._cache_dir()

    def test_only_reuses_an_exclusive_private_executable(self) -> None:
        if os.name != "posix":
            return

        def compile_stub(argv, **kwargs):
            Path(argv[-1]).write_bytes(b"compiled")
            return subprocess.CompletedProcess(argv, 0)

        with mock.patch.object(ocr.sys, "platform", "darwin"), mock.patch.object(
                ocr.shutil, "which", return_value="swiftc"), mock.patch.object(
                ocr.subprocess, "run", side_effect=compile_stub) as compiler:
            binary = ocr._ensure_macos_helper()
            self.assertEqual(binary, ocr._ensure_macos_helper())
            self.assertEqual(compiler.call_count, 1)
            other = self.root / "existing"
            other.write_bytes(b"untrusted")
            other.chmod(0o700)
            for alias in (binary.symlink_to, lambda src: os.link(src, binary)):
                binary.unlink()
                alias(other)
                self.assertEqual(ocr._ensure_macos_helper().read_bytes(), b"compiled")
                self.assertEqual(other.read_bytes(), b"untrusted")
            binary.chmod(0o755)
            self.assertEqual(ocr._ensure_macos_helper().stat().st_mode & 0o777, 0o700)
            self.assertEqual(compiler.call_count, 4)

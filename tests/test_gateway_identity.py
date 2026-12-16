"""Reboots must not break Apple volume bindings or authorize replacement directories."""
from __future__ import annotations

import ctypes
import errno
import hashlib
import os
import struct
import sys
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from second_brain.gateway import api, identity

REV = "a" * 64
NEXT = "b" * 64


def manifest(revision: str) -> dict:
    group = {"id": "test", "concurrency": 2, "perMinute": 4, "unitsPerMinute": 10}
    rule = {"name": "lookup", "cost": 1, "timeout": 5, "maxWindow": 60, "maxRows": 1}
    source = {"id": "logs", "group": "test", "tools": [rule]}
    return {"profile": "sample", "revision": revision, "groups": [group], "sources": [source]}


class VolumeQueryTests(TestCase):
    def test_native_query_is_stable_for_the_same_directory(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            uuid = identity.volume_uuid(root, root.stat())
            self.assertEqual(identity.volume_uuid(root, root.stat()), uuid)
            if uuid is not None:
                self.assertEqual(sys.platform, "darwin")
                self.assertEqual(len(uuid), 16)
                self.assertTrue(any(uuid))

    def test_missing_attribute_falls_back_but_invalid_buffers_and_io_errors_do_not(self) -> None:
        def query(fd, attributes, result, size, flags):
            result.raw = struct.pack("=I16s", length, b"u" * 16)
            return int(bool(code))

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            info = root.stat()
            legacy = hashlib.sha256(os.fsencode(root) + f":{info.st_dev}:{info.st_ino}".encode()).hexdigest()
            with patch.object(sys, "platform", "darwin"), patch.object(identity, "_volume_query", return_value=query), \
                    patch.object(ctypes, "get_errno", side_effect=lambda: code):
                for code, length in ((errno.EOPNOTSUPP, 0), (errno.ENOTSUP, 0), (0, 4)):
                    self.assertEqual(identity.vault_key(root), legacy)
                length = 8
                with self.assertRaisesRegex(ValueError, "invalid_vault"):
                    identity.vault_key(root)
                code = errno.EIO
                with self.assertRaises(OSError) as exc:
                    identity.vault_key(root)
                self.assertEqual(exc.exception.errno, errno.EIO)


class DirectoryIdentityTests(TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.home = base / "private"
        self.root = base / "vault"
        self.root.mkdir()
        self.info = self.root.stat()
        patcher = patch.object(identity, "volume_uuid", return_value=b"a" * 16)
        self.volume = patcher.start()
        self.addCleanup(patcher.stop)

    def test_device_renumbering_keeps_access_only_on_the_original_volume(self) -> None:
        api.publish(self.home, self.root, manifest(REV), expected="")
        key = api.vault_key(self.root)
        renamed = os.stat_result((*self.info[:2], self.info.st_dev + 3, *self.info[3:]))
        with patch.object(Path, "stat", return_value=renamed):
            self.assertEqual(api.vault_key(self.root), key)
        self.volume.return_value = b"b" * 16
        self.assertNotEqual(api.vault_key(self.root), key)
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            api.active_revision(self.home)
        with self.assertRaisesRegex(ValueError, "different_vault"):
            api.publish(self.home, self.root, manifest(NEXT), expected=REV, previous_device=self.info.st_dev)
        self.volume.return_value = None
        self.assertFalse(api.status(self.home, self.root, include_active=True)["configured"])

    def test_standard_upgrade_preserves_pause_and_traffic_on_the_same_device(self) -> None:
        self.volume.return_value = None
        legacy = os.fsencode(self.root) + f":{self.info.st_dev}:{self.info.st_ino}".encode("ascii")
        self.assertEqual(api.vault_key(self.root), hashlib.sha256(legacy).hexdigest())
        api.publish(self.home, self.root, manifest(REV), expected="")
        token = api.reserve(self.home, REV, "logs", "lookup", "9" * 64)
        api.finish(self.home, token, "ok")
        api.pause(self.home, self.root, "logs", True, api.status(self.home, self.root)["revision"])
        self.volume.return_value = b"a" * 16
        self.assertFalse(api.status(self.home, self.root)["configured"])
        self.assertTrue(api.status(self.home, self.root, include_active=True)["bindingRequired"])
        with self.assertRaisesRegex(ValueError, "different_vault"):
            api.publish(self.home, self.root, manifest(NEXT))
        api.publish(self.home, self.root, manifest(NEXT), expected=REV)
        self.assertEqual(api.active_revision(self.home), NEXT)
        source = api.status(self.home, self.root)["sources"][0]
        self.assertTrue(source["paused"])
        self.assertEqual(source["allowed"], 1)

    def test_upgrade_rejects_an_alias_and_a_replaced_directory(self) -> None:
        self.volume.return_value = None
        api.publish(self.home, self.root, manifest(REV), expected="")
        self.volume.return_value = b"a" * 16
        alias = self.root.with_name("alias")
        alias.symlink_to(self.root, target_is_directory=True)
        for directory in (alias, self.root):
            if directory == self.root:
                self.root.rename(self.root.with_name("old"))
                self.root.mkdir()
            with self.subTest(root=directory):
                self.assertFalse(api.status(self.home, directory, include_active=True,
                                            previous_device=self.info.st_dev)["configured"])
                with self.assertRaisesRegex(ValueError, "different_vault"):
                    api.publish(self.home, directory, manifest(NEXT), expected=REV, previous_device=self.info.st_dev)

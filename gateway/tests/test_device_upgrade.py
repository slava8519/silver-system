"""Migrate an external lock after a macOS volume receives a new device number."""
from __future__ import annotations

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from second_brain.gateway import api
from second_brain_gateway.bundle import read, write_new
from test_binding import profile
from second_brain_gateway.cli import execute, parser


class DeviceUpgradeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.vault, self.home = base / "vault", base / "private"
        self.vault.mkdir()
        self.lock = base / "external.lock"
        self.next = profile("new")
        write_new(self.lock, self.next.data)
        self.device = self.vault.stat().st_dev + 1
        volume = patch("second_brain.gateway.identity.volume_uuid", return_value=b"v" * 16)
        volume.start()
        self.addCleanup(volume.stop)

    def install_legacy(self) -> str:
        original_stat = Path.stat

        def before_reboot(path: Path, **kwargs: bool) -> os.stat_result:
            info = original_stat(path, **kwargs)
            if path == self.vault:
                return os.stat_result((*info[:2], self.device, *info[3:]))
            return info

        with patch("second_brain.gateway.identity.volume_uuid", return_value=None), patch.object(Path, "stat", before_reboot):
            old = profile("prior")
            old.install(self.home, self.vault, "")
        return old.revision

    async def command(self, *args: object) -> dict:
        result = await execute(parser().parse_args([*map(str, args), "--home", str(self.home)]))
        assert result is not None
        return result

    async def test_device_number_cannot_create_a_new_binding(self) -> None:
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            await self.command("activate", "--vault", self.vault, "--lock", self.lock, "--revision", self.next.revision,
                               "--previous-device", self.device)
        self.assertFalse(self.home.exists())

    async def test_explicit_migration_requires_both_old_device_and_revision(self) -> None:
        old = self.install_legacy()
        vault = ["--vault", self.vault]
        device = ["--previous-device", self.device]
        wrong = ["--previous-device", self.device + 1]
        for flags in ([], wrong):
            self.assertFalse((await self.command("status", *vault, *flags))["configured"])
        state = await self.command("status", *vault, *device)
        self.assertTrue(state["bindingRequired"])
        self.assertEqual(state["active"], old)
        new = self.next.revision
        activate = ["activate", *vault, "--lock", self.lock, "--revision", new]
        for flags in ([], wrong):
            with self.assertRaisesRegex(ValueError, "different_vault"):
                await self.command(*activate, "--previous", old, *flags)
        for flags in ([], ["--previous", "0" * 64]):
            with self.assertRaisesRegex(ValueError, "stale_profile"):
                await self.command(*activate, *device, *flags)
        self.assertFalse((self.home / (new + ".json")).exists())
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            api.active_revision(self.home)

        await self.command(*activate, *device, "--previous", old)
        current = await self.command("status", *vault)
        self.assertEqual(current["active"], new)
        self.assertFalse(current.get("bindingRequired"))
        client = self.lock.with_name("client.json")
        request = ["client", "--environment", "sample", "--replace", "--out", client]
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            await self.command(*request, "--revision", old)
        result = await self.command(*request, "--revision", new)
        self.assertEqual(result["tools"], 1)
        args = read(client)["changes"][0]["args"]
        self.assertEqual(args[args.index("--revision") + 1], new)
        self.assertNotIn("--vault", args)
        self.assertNotIn("--previous-device", args)

"""Public and private formats, installation parity and explicit migration."""
from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

from second_brain.gateway import api, catalog
from second_brain_gateway.bundle import Bundle, installed, prepare, read, write_new
from second_brain_gateway.cli import execute, parser
from second_brain_gateway.effects import requires_approval, reviewed_catalog
from second_brain_gateway.policy import digest


class DailyInstallation(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.vault, self.home = self.root / "vault", self.root / "state"
        self.vault.mkdir()
        self.lock = self.root / "daily.lock"

    async def command(self, *args: object) -> dict:
        result = await execute(parser().parse_args([*map(str, args), "--home", str(self.home)]))
        assert result is not None
        return result

    async def test_no_external_endpoints_peer_pinning_idempotence_and_rollback(self) -> None:
        args = ["prepare", "--vault", self.vault, "--core-python", sys.executable, "--out", self.lock]
        initial = await self.command(*args)
        self.assertFalse(self.home.exists())
        self.assertEqual(initial["modes"], ["daily"])
        self.assertEqual(len(initial["added"]), 23)
        self.assertFalse(initial["externalAdded"])
        self.assertNotIn(str(self.vault), self.lock.read_text())
        activate = ["activate", "--vault", self.vault, "--lock", self.lock, "--revision", initial["revision"]]
        await self.command(*activate)
        request = ["client", "--environment", "daily", "--revision", initial["revision"], "--out", self.root / "client"]
        await self.command(*request)
        expected = [file for file in self.root.rglob("*") if file.is_file()]
        before = {file: file.stat().st_mtime_ns for file in expected}
        again = await self.command(*args)
        await self.command(*activate, "--previous", initial["revision"])
        await self.command(*request)
        self.assertEqual(before, {file: file.stat().st_mtime_ns for file in expected})
        self.assertTrue(again["unchanged"])
        self.assertFalse(again["added"])
        self.assertEqual(again["previous"], initial["revision"])
        second_lock = self.root / "restricted"
        update = await self.command(*args[:-1], second_lock, "--investigation", "env", "metrics")
        self.assertTrue(update["contextChanged"])
        self.assertEqual(update["investigationTools"], ["record_get"])
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            await self.command(*activate[:4], second_lock, "--revision", update["revision"])
        await self.command(*activate[:4], second_lock, "--revision", update["revision"], "--previous", initial["revision"])
        self.assertNotIn("metrics", json.dumps(api.status(self.home, self.vault)))
        await self.command(*activate, "--previous", update["revision"])
        self.assertEqual(installed(self.home, initial["revision"]).revision, initial["revision"])

    def test_cannot_inject_commands_rebind_or_publish_drift(self) -> None:
        lock = prepare(self.vault)
        lock.install(self.home, self.vault, "")
        for key, value in (("command", sys.executable), ("trusted", True), ("webPort", True), ("lang", "other"),
                           ("build", {}), ("pair", ["any", "../other"])):
            with self.subTest(field=key), self.assertRaises(ValueError):
                data = deepcopy(lock.data)
                data["local"][key] = value
                Bundle(data)
        other = self.root / "other"
        other.mkdir()
        with self.assertRaisesRegex(ValueError, "different_vault"):
            lock.install(self.root / "other-home", other, "")
        self.assertEqual(api.active_revision(self.home), lock.revision)
        self.assertEqual(digest(read(self.home / (lock.revision + ".json"))), lock.revision)

    async def test_upgrade_the_21_tool_profile_without_granting_new_tools_to_the_old_session(self) -> None:
        previous = prepare(self.vault, pair=["env", "metrics"])
        data = deepcopy(previous.data)
        data["local"]["build"]["contract"] = "3f1cd848a458604411618f52afb1cc33bd2fb7db4e5803a8584def3ab1f0913e"
        old = digest(data)
        manifest = previous.manifest()
        manifest["revision"] = old
        additions = {"personalization_read", "personalization_manage"}
        legacy = catalog.LOCAL_TOOLS - additions
        manifest["local"]["tools"] = sorted(legacy)
        with patch.object(catalog, "LOCAL_TOOLS", legacy):
            api.publish(self.home, self.vault, manifest, expected="")
            write_new(self.home / (old + ".json"), data)
            session = api.local_open(self.home, old, "daily")
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            api.local_check(self.home, session, "personalization_read", "read")
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            api.local_open(self.home, old, "daily")
        with self.assertRaisesRegex(ValueError, "invalid_manifest"):
            api.publish(self.home, self.vault, manifest, expected=old)
        result = await self.command("prepare", "--vault", self.vault, "--out", self.lock,
                                    "--investigation", "env", "metrics")
        self.assertEqual(result["added"], sorted(additions))
        self.assertEqual(result["previous"], old)
        self.assertEqual(result["investigationTools"], ["record_get"])
        self.assertFalse(result["removed"] or result["externalPolicyChanged"] or result["contextChanged"])
        args = ["activate", "--vault", self.vault, "--lock", self.lock, "--revision", result["revision"]]
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            await self.command(*args)
        await self.command(*args, "--previous", old)
        self.assertEqual(api.active_revision(self.home), result["revision"])

    def test_legacy_read_hint_cannot_broaden_investigation_scope(self) -> None:
        for tool in ("open_web", "people_read", "record_get", "inbox_read", "personalization_read"):
            entry = next(t for t in reviewed_catalog() if t["name"] == tool)
            values = {"open_web": {"view": ["overview"]}, "people_read": {"action": ["owner_context"]},
                      "record_get": {"id": ["other"]}, "inbox_read": {"action": ["prepare_chunk"]},
                      "personalization_read": {"action": ["resolve"], "operation": ["ask"], "audience": ["owner"]}}
            rule = dict(description="legacy", cost=1, target=tool, values=values[tool])
            config = dict(profile="legacy", groups={"g": dict(concurrency=1, perMinute=5, unitsPerMinute=5)},
                          sources={"brain": dict(group="g", server={"url": "https://example.test/mcp"},
                                                 tools={"alias": rule})}, environments={"old": ["brain__alias"]})
            data = dict(config=config, catalog={"brain__alias": entry})
            if tool in ("inbox_read", "open_web"):
                with self.assertRaisesRegex(ValueError, "read_only_conflict"):
                    Bundle(data)
                # A legacy catalog still advertises these as safe reads.
                entry["annotations"]["readOnlyHint"] = True
            old = Bundle(data)
            self.assertEqual(old.revision, digest(data))
            self.assertIsNone(old.local)
            with self.assertRaisesRegex(ValueError, "scope"):
                prepare(self.vault, pair=["env", "metrics"], external=old, scope="old")
            if tool == "record_get":
                rule["values"] = {"id": ["env"], "source_key": ["metrics"]}
                valid = prepare(self.vault, pair=["env", "metrics"], external=Bundle(data), scope="old")
                self.assertEqual(list(valid.routes["investigation"]), ["record_get", "brain__alias"])
            entry["inputSchema"]["description"] = "another revision"
            with self.subTest(tool=tool), self.assertRaisesRegex(ValueError, "scope"):
                prepare(self.vault, pair=["env", "metrics"], external=Bundle(data), scope="old")

    def test_blank_revision_cannot_request_approval(self) -> None:
        for action in ("close_with_cascade", "close_apply", "criterion_resolve", "set_resolution"):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "revision_required"):
                requires_approval("plan_gantt", {"action": action, "revision": "  \t"})

    def test_snapshot_operations_do_not_require_posix_symbols_elsewhere(self) -> None:
        lock = prepare(self.vault)
        portable = SimpleNamespace(name="nt", open=os.open, fsync=os.fsync)
        with patch("second_brain_gateway.bundle.os", portable):
            lock.install(self.home, self.vault, "")
        self.assertEqual(installed(self.home, lock.revision).revision, lock.revision)

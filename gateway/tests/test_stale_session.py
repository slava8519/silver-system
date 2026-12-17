"""A live stdio client cannot carry writes across a profile or vault change."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from daily_harness import Json, Stdio
from second_brain.core.api import initialize
from second_brain.gateway import api
from second_brain_gateway.bundle import Bundle, prepare
from second_brain_gateway.policy import compact


class StaleSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.vault = initialize(self.base / "PrivateVault173", language="ru")
        self.home = self.base / "PrivateState173"
        self.first = prepare(self.vault, lang="ru")
        self.first.install(self.home, self.vault, "")
        self.client = await self.connect(self.first)

    async def connect(self, snapshot: Bundle) -> Stdio:
        client = Stdio()
        self.addAsyncCleanup(client.close)
        # With a snapshot, the CLI supplies --vault. Keep cwd outside the
        # directory so the replacement test can rename it on Windows too.
        await client.start(self.base, self.home, snapshot)
        return client

    def assert_stale(self, reply: Json, action: str, *private: str) -> str:
        self.assertTrue(reply["isError"])
        detail = reply["_meta"]["second-brain/gateway"]
        self.assertEqual(detail["code"], "stale_profile")
        self.assertEqual(detail["action"], action)
        text = reply["content"][0]["text"]
        self.assertIn("gateway/stale_profile", text)
        self.assertIn(f"action={action}", text)
        public = compact(reply)
        for marker in (self.base.name, self.home.name, self.vault.name, self.first.revision, "Traceback", *private):
            self.assertNotIn(marker, public)
        self.assertNotRegex(public, r"[a-f0-9]{32,}")
        return text

    async def test_changed_profile_requires_a_new_session_without_replaying_writes(self) -> None:
        original = "PrivateInitialBody173"
        created = await self.client.invoke("record_write", {
            "action": "create", "type": "note", "title": "PrivateNote173", "body": original,
        })
        self.assertFalse(created["isError"])
        note = created["structuredContent"]
        second = prepare(self.vault, lang="en")
        self.assertNotEqual(second.revision, self.first.revision)
        second.install(self.home, self.vault, self.first.revision)

        edit = dict(action="edit", id=note["id"], revision=note["revision"], body="PrivateEdit173")
        for _ in range(2):
            reply = await self.client.invoke("record_write", edit)
            text = self.assert_stale(reply, "restart_session", second.revision, note["id"], note["revision"],
                                     original, edit["body"])
            self.assertEqual(reply["_meta"]["second-brain/gateway"], {
                "code": "stale_profile", "reason": "profile_changed", "action": "restart_session",
            })
            self.assertIn("reason=profile_changed", text)
            self.assertIn("new chat", text.lower())

        fresh = await self.connect(second)
        result = await fresh.invoke("record_get", {"id": note["id"]})
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["revision"], note["revision"])
        self.assertEqual(result["structuredContent"]["body"], original)
        rows = api.status(self.home, self.vault)["local"]["operations"]
        self.assertEqual(sum(row["sent"] for row in rows if row["effect"] == "write"), 1)

    async def test_replaced_vault_requires_checking_connections(self) -> None:
        original = self.vault.rename(self.base / "OriginalVault173")
        initialize(self.vault, language="en")
        title = "PrivateReplacement173"
        reply = await self.client.invoke("record_write", {"action": "create", "type": "note", "title": title})
        text = self.assert_stale(reply, "check_connections", title, original.name)
        self.assertNotIn("restart_session", compact(reply))
        self.assertNotIn("profile_changed", compact(reply))
        self.assertNotIn("new chat", text.lower())
        for root in (original, self.vault):
            self.assertFalse(list((root / "Notes").glob("*.md")))

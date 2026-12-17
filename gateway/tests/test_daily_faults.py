"""Inject faults on both sides of the actual durable send boundary."""
from __future__ import annotations

import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mcp import ClientSession
from second_brain.core import api as core
from second_brain.gateway import api
from second_brain_gateway import local
from second_brain_gateway.bundle import Bundle, prepare
from second_brain_gateway.daily import Daily
from second_brain_gateway.runtime import Runtime


class DailyFaults(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.vault = core.initialize(base / "notes", language="ru")
        self.home = base / "state"
        self.bundle = prepare(self.vault)
        self.bundle.install(self.home, self.vault, "")
        self.create = dict(action="create", title="PrivateMarkerXYZ", type="note", request_id="stable-marker")

    def state(self) -> dict:
        state = api.status(self.home, self.vault)
        self.assertNotIn(self.create["title"], json.dumps(state))
        self.assertNotIn(str(self.vault), json.dumps(state))
        return state["local"]

    def session(self) -> Daily:
        return Daily(self.home, self.bundle, "daily")

    async def test_revoked_grant_requires_a_new_chat_without_reopening_the_session(self) -> None:
        async with self.session().open() as session:
            grant = session.session
            api.local_close(self.home, grant)
            with patch.object(api, "local_open") as open_session, patch.object(api, "local_send") as send:
                reply = await session.invoke("record_write", self.create)
                self.assertEqual(reply["_meta"]["second-brain/gateway"], {
                    "code": "stale_profile", "reason": "session_ended", "action": "restart_session",
                })
                self.assertIn("new chat", reply["content"][0]["text"])
                self.assertNotIn(grant, str(reply))
                self.assertNotIn(self.create["title"], str(reply))
                open_session.assert_not_called()
                send.assert_not_called()
            self.assertFalse(self.state()["sessions"])

    async def test_failed_checks_never_recommend_restarting_or_disclose_the_cause(self) -> None:
        async with self.session().open() as session:
            api.local_close(self.home, session.session)
            for target, attribute in ((api, "local_session_issue"), (session.installation, "check")):
                with self.subTest(check=attribute), patch.object(target, attribute, side_effect=OSError("private")):
                    reply = await session.invoke("record_write", self.create)
                    self.assertEqual(reply["_meta"]["second-brain/gateway"], {
                        "code": "stale_profile", "reason": "stale_profile", "action": "check_connections",
                    })
                    self.assertNotIn("private", str(reply))
                    self.assertNotIn("new chat", str(reply))

    async def test_revocation_after_send_preserves_unknown_write_and_reconciliation(self) -> None:
        async with self.session().open() as session:
            async def interrupted(*args: object, **kwargs: object) -> None:
                api.local_close(self.home, session.session)
                raise ValueError("stale_profile")

            with patch.object(ClientSession, "call_tool", side_effect=interrupted) as call:
                reply = await session.invoke("record_write", self.create)
                call.assert_awaited_once()
            self.assertEqual(reply["_meta"]["second-brain/gateway"]["action"], "reconcile")
            self.assertIn("gateway/unknown", str(reply))
            self.assertNotIn("restart_session", str(reply))
            self.assertEqual(self.state()["unresolved"], 1)

    async def test_unavailable_before_commit_forwards_nothing(self) -> None:
        async with self.session().open() as session:
            with patch.object(api, "local_send", side_effect=OSError("sensitive")), \
                    patch.object(ClientSession, "call_tool") as call:
                result = await session.invoke("record_write", self.create)
                call.assert_not_awaited()
            self.assertIn("gateway/unavailable", str(result))
            self.assertNotIn("sensitive", str(result))
            self.assertEqual(self.state()["unresolved"], 0)

    async def test_oversize_after_real_commit_is_not_replayed_even_after_restart(self) -> None:
        async with self.session().open() as session:
            with patch.object(local, "MAX_REPLY", 10):
                result = await session.invoke("record_write", self.create)
            self.assertIn("gateway/unknown", str(result))
            self.assertIn("object ID and full revision", str(result))
            self.assertIn("Accounting still needs review", str(result))
        async with self.session().open() as fresh:
            unknown, = self.state()["unknown"]
            self.assertIn(unknown["id"], str(result))
            self.assertEqual(unknown["reason"], "response_size")
            with patch.object(ClientSession, "call_tool") as call:
                duplicate = await fresh.invoke("record_write", self.create)
                call.assert_not_awaited()
            self.assertIn("gateway/duplicate", str(duplicate))
            found = await fresh.invoke("record_get", {"type": "note", "match": self.create["title"]})
            self.assertEqual(found["structuredContent"]["total"], 1)
            api.review(self.home, self.vault, api.status(self.home, self.vault)["revision"], unknown["id"])
            self.assertFalse(self.state()["unresolved"])
            self.assertEqual(len(list((self.vault / "Notes").glob("*.md"))), 1)

    async def test_finish_failure_keeps_receipt_and_blocks_replay(self) -> None:
        async with self.session().open() as session:
            original = session.session
            with patch.object(api, "local_finish", side_effect=OSError("sensitive")):
                reply = await session.invoke("record_write", self.create)
            self.assertFalse(reply["isError"])
            item = reply["structuredContent"]
            self.assertEqual(json.loads(reply["content"][0]["text"]), item)
            self.assertIn("accounting_failed", reply["content"][1]["text"])
            incident, = self.state()["unknown"]
            self.assertEqual(reply["_meta"]["second-brain/gateway"], {
                "code": "accounting_failed", "reason": "accounting_failed",
                "action": "reconcile", "operation": incident["id"], "accounting": "failed",
            })
            self.assertIn(incident["id"], reply["content"][1]["text"])
            self.assertNotIn("sensitive", str(reply))
            self.assertEqual(self.state()["unresolved"], 1)
            self.assertNotEqual(session.session, original)
            with self.assertRaisesRegex(ValueError, "stale_profile"):
                api.local_root(self.home, self.bundle.revision, session=original)
            record = await session.invoke("record_get", {"id": item["id"]})
            self.assertEqual(record["structuredContent"]["revision"], item["revision"])
            with patch.object(ClientSession, "call_tool") as call:
                blocked = await session.invoke("record_write", dict(self.create, request_id="other"))
                self.assertIn("gateway/read_only", str(blocked))
                self.assertIn("gateway/read_only", str(await session.invoke("open_web", {})))
                api.pause(self.home, self.vault, "@local", True, api.status(self.home, self.vault)["revision"])
                self.assertIn("gateway/paused", str(await session.invoke("record_get", {"id": item["id"]})))
                api.pause(self.home, self.vault, "@local", False, api.status(self.home, self.vault)["revision"])
                call.assert_not_awaited()
            self.assertEqual(self.state()["unresolved"], 1)
        self.assertFalse(self.state()["sessions"])
        async with self.session().open() as fresh:
            record = await fresh.invoke("record_get", {"id": item["id"]})
            self.assertEqual(record["structuredContent"]["revision"], item["revision"])
            self.assertIn("gateway/duplicate", str(await fresh.invoke("record_write", self.create)))

    async def test_unknown_outcome_and_failed_accounting_are_both_reported(self) -> None:
        async with self.session().open() as session:
            with patch.object(local, "MAX_REPLY", 10), patch.object(api, "local_finish", side_effect=OSError("private")):
                reply = await session.invoke("record_write", self.create)
            incident, = self.state()["unknown"]
            self.assertEqual(reply["_meta"]["second-brain/gateway"], {
                "code": "unknown", "reason": "unknown", "action": "reconcile", "operation": incident["id"],
                "accounting": "failed",
            })
            self.assertIn("gateway/unknown", reply["content"][0]["text"])
            self.assertIn("gateway/accounting_failed", reply["content"][1]["text"])
            self.assertNotIn("private", str(reply))

    async def test_no_readback_without_a_live_ledger(self) -> None:
        async with self.session().open() as session:
            with patch.object(api, "local_finish", side_effect=OSError("private")), \
                    patch.object(api, "local_readback", side_effect=OSError("private")), \
                    patch.object(api, "local_close", side_effect=OSError("private")):
                result = await session.invoke("record_write", self.create)
            self.assertIn("gateway/accounting_failed", str(result))
            item = result["structuredContent"]
            with patch.object(ClientSession, "call_tool") as call:
                check = await session.invoke("record_get", {"id": item["id"]})
                self.assertIn("gateway/stale_profile", str(check))
                self.assertEqual(check["_meta"]["second-brain/gateway"]["action"], "check_connections")
                call.assert_not_awaited()
        self.assertEqual(self.state()["unresolved"], 1)

    async def test_failed_read_accounting_preserves_only_read_access(self) -> None:
        async with self.session().open() as session:
            original = session.session
            with patch.object(api, "local_finish", side_effect=OSError("sensitive")):
                reply = await session.invoke("vault_overview", {})
            self.assertIn("accounting_failed", str(reply))
            self.assertNotEqual(session.session, original)
            self.assertIn("structuredContent", await session.invoke("vault_overview", {}))
            self.assertIn("read_only", str(await session.invoke("record_write", self.create)))
            self.assertEqual(self.state()["unresolved"], 0)

    async def test_cancellation_after_send_leaves_an_unknown_for_review(self) -> None:
        called = asyncio.Event()
        release = asyncio.Event()
        original = ClientSession.call_tool

        async def hold(client: ClientSession, name: str, args: dict) -> object:
            result = await original(client, name, args)
            called.set()
            await release.wait()
            return result

        async with self.session().open() as session:
            with patch.object(ClientSession, "call_tool", hold):
                task = asyncio.create_task(session.invoke("record_write", self.create))
                await asyncio.wait_for(called.wait(), 10)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                release.set()
        self.assertEqual(self.state()["unknown"][0]["reason"], "cancelled")
        self.assertEqual(len(list((self.vault / "Notes").glob("*.md"))), 1)

    async def test_external_budget_is_independent_and_reactivation_revokes_old_process(self) -> None:
        env = core.create(self.vault, "note", "Synthetic", "## Источники\n- mcp: metrics\n",
                          aliases=["environment/v1"])
        pair = [core.read_record(env)["id"], "metrics"]
        rule = {"description": "one read", "noArguments": True, "cost": 1}
        source = {"server": {"url": "https://example.test/mcp"}, "group": "g", "tools": {"get": rule}}
        config = dict(profile="demo", sources={"brain": source}, groups={"g": dict(concurrency=1, perMinute=5,
                      unitsPerMinute=5)}, environments={"lab": ["brain__get"]}, sessionUnits=1)
        external = Bundle({"config": config, "catalog": {"brain__get": {"name": "get", "inputSchema": {"type": "object"}}}})
        combo = prepare(self.vault, pair=pair, external=external, scope="lab")
        combo.install(self.home, self.vault, self.bundle.revision)
        self.assertNotIn("brain__get", combo.routes["daily"])
        runtime = Runtime(self.home, combo, "investigation")
        async with Daily(self.home, combo, "investigation").open() as session:
            runtime.daily = session
            with patch("second_brain_gateway.wire.call", return_value={"structuredContent": {"value": 1}}) as call:
                self.assertIn("structuredContent", await runtime.invoke("brain__get", {}))
                self.assertIn("session_budget", str(await runtime.invoke("brain__get", {})))
                for _ in range(4):
                    self.assertIn("structuredContent", await runtime.invoke("record_get", {"id": pair[0], "source_key": pair[1]}))
                self.bundle.install(self.home, self.vault, combo.revision)
                combo.install(self.home, self.vault, self.bundle.revision)
                reply = await runtime.invoke("brain__get", {})
                self.assertEqual(reply["_meta"]["second-brain/gateway"], {
                    "code": "stale_profile", "reason": "session_ended", "action": "restart_session",
                })
                call.assert_awaited_once()

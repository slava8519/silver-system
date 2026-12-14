"""Verify the paired installation over JSON-RPC with isolated disposable profiles."""

from __future__ import annotations

import asyncio
from pathlib import Path
import runpy
import shutil
import uuid

from daily_harness import DailyHarness, Stdio
from second_brain.gateway import api as gateway
from second_brain.personalization import api
from second_brain_gateway.bundle import prepare
from second_brain_gateway.effects import ACTIONS
from second_brain_gateway.policy import compact


READ = "personalization_read"
WRITE = "personalization_manage"


def owner(vault: Path, action: str, **fields: object) -> dict:
    payload = dict(action=action, **fields)
    review = api.owner_preview(vault, payload)
    return api.owner_apply(vault, payload, review["revision"])


class DailyPersonalization(DailyHarness):
    async def test_reference_cases_over_both_stdio_transports(self) -> None:
        # Load the shared synthetic data without putting the checkout on the
        # import path. The implementations must come from the installed wheels.
        fixture = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tests/personalization_fixture.py"))
        direct = Stdio()
        await direct.start(self.vault, self.home)
        self.addAsyncCleanup(direct.close)
        names = set()
        for name, payload, expected in fixture["cases"](self.vault):
            names.add(name)
            with self.subTest(case=name):
                result = await self.call(READ, **payload)
                fixture["assert_case"](self, result, expected)
                remote = await direct.invoke(READ, payload)
                self.assertEqual(remote["structuredContent"], result)
        self.assertEqual(len(names), 36)

    async def test_preview_propose_receipt_review_read_and_forget(self) -> None:
        query = dict(operation="arrivals", audience="owner")
        request = dict(query, action="resolve")
        rule = dict(query, key="arrivals.basis", value="meeting_first", scope="vault")
        self.assertEqual((await self.call(READ, **request))["status"], "disabled")
        self.assertEqual((await self.call(READ, action="preview", **rule))["status"], "disabled")
        self.assertFalse((self.vault / "Settings/State/preferences").exists())
        owner(self.vault, "configure", enabled=True, proposals=True, learning=False)
        preview = await self.call(READ, action="preview", **rule)
        request_id = str(uuid.uuid4())
        submission = dict(rule, action="propose", revision=preview["revision"], request_id=request_id)
        for invalid in (dict(submission, action="accept"), dict(submission, confirmed=True),
                        dict(submission, operation="workflow"), dict(submission, request_id="no-uuid")):
            self.assertIn("gateway/schema", await self.error(WRITE, **invalid))
        self.assertEqual((await self.call(WRITE, **submission, without_personalization=True))["status"], "disabled")
        self.assertEqual(api.owner_view(self.vault)["items"], [])
        receipt = await self.call(WRITE, **submission)
        self.assertEqual(receipt["status"], "proposed")
        self.assertEqual(await self.call(WRITE, **submission), receipt)
        self.assertEqual(await self.call(READ, action="receipt", request_id=request_id), receipt)
        self.assertEqual(len(api.owner_view(self.vault)["items"]), 1)
        self.assertEqual((await self.call(READ, **request))["status"], "none")
        for tool in (READ, WRITE):
            self.assertEqual({a for t, a in self.covered if t == tool}, set(ACTIONS[tool]))
        owner(self.vault, "accept", id=receipt["id"])
        later = Stdio()
        await later.start(self.vault, self.home, self.snapshot)
        self.addAsyncCleanup(later.close)
        result = (await later.invoke(READ, request))["structuredContent"]
        self.assertEqual(result["selected"][0]["value"], rule["value"])
        self.assertEqual(result, await self.call(READ, **request))
        self.assertEqual((await self.call(READ, **request, override_keys=[rule["key"]]))["status"], "none")
        self.assertNotIn(rule["value"], compact(later.hello))
        owner(self.vault, "forget", id=receipt["id"])
        self.assertEqual((await later.invoke(READ, request))["structuredContent"]["selected"], [])
        self.assertEqual(await self.call(READ, action="receipt", request_id=request_id), {"status": "gone"})
        self.assertEqual(await self.call(WRITE, **submission), {"status": "gone"})
        state = gateway.status(self.home, self.vault)
        self.assertFalse(state["local"]["pending"])
        self.assertEqual({(r["tool"], r["effect"]) for r in state["local"]["operations"]
                          if r["sent"] and r["tool"] in {READ, WRITE}}, {(READ, "read"), (WRITE, "write")})
        ledger = (self.home / "gateway.sqlite3").read_bytes()
        for token in (rule["key"], rule["value"], request_id, receipt["id"]):
            self.assertNotIn(token, compact(state))
            self.assertNotIn(token.encode(), ledger)

    async def test_identical_scope_ids_in_two_vaults_and_two_daily_sessions(self) -> None:
        direction = await self.call("record_write", action="create", title="ИТ-проекты", type="direction")
        other_vault = self.base / "other"
        shutil.copytree(self.vault, other_vault)
        other_home = self.base / "other-state"
        other_profile = prepare(other_vault)
        other_profile.install(other_home, other_vault, "")
        first, second = "Первое определение", "Второе определение"
        for root, meaning in ((self.vault, first), (other_vault, second)):
            owner(root, "save", scope="direction", scope_id=direction["id"], operation="glossary",
                  key="glossary.term", term="Линия", value=meaning)
        a2, b = Stdio(), Stdio()
        await a2.start(self.vault, self.home, self.snapshot)
        self.addAsyncCleanup(a2.close)
        await b.start(other_vault, other_home, other_profile)
        self.addAsyncCleanup(b.close)
        lookup = dict(action="resolve", operation="glossary", audience="owner",
                      direction_id=direction["id"], term="Линия")
        for _ in range(2):
            results = await asyncio.gather(*(client.invoke(READ, lookup) for client in (self.client, b, a2)))
            for result, expected in zip(results, (first, second, first)):
                self.assertEqual(result["structuredContent"]["selected"][0]["value"], expected)
                self.assertNotIn(second if expected == first else first, compact(result))
        self.assertEqual((await self.call(READ, **lookup))["selected"][0]["value"], first)
        self.assertEqual((await self.call(READ, **dict(lookup, audience="third_party")))["status"], "disabled")

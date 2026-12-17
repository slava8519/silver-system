"""Contract boundaries for admission, one-time decisions, keyed capture and recovery."""
from __future__ import annotations

import hashlib
import json
from unittest.mock import patch

from daily_harness import DailyHarness, Json, Stdio
from second_brain.gateway import api
from second_brain_gateway import bundle, local
from second_brain_gateway.daily import Daily
from second_brain_gateway.policy import digest


class DailyBarriers(DailyHarness):
    async def test_invalid_requests_neither_send_nor_consume_an_approval(self) -> None:
        for tool, args, field in (
            ("record_lifecycle", dict(action="delete", id="opaque"), "revision"),
            ("record_lifecycle", dict(action="delete", revision="r"), "id"),
            ("record_lifecycle", dict(action="delete", id="opaque", revision=" \t"), "revision"),
            ("record_lifecycle", dict(action="delete", id=" ", revision="r"), "id"),
            ("record_lifecycle", dict(action="merge_people", keep_id="one"), "keep_revision"),
            ("task_manage", dict(action="set_resolution", id="opaque", revision="r"), "resolution"),
            ("okr_manage", dict(action="criterion_resolve", id="opaque", revision="r"), "criterion_id"),
            ("plan_gantt", dict(action="close_apply", revision="r"), "id"),
            ("inbox_manage", dict(action="capture_file", file_path=" "), "file_path"),
            ("people_manage", dict(action="org_sync", dry_run=False), "plan_hash"),
        ):
            with self.subTest(tool=tool, args=args):
                refusal = await self.client.invoke(tool, args)
                self.assertTrue(refusal["isError"])
                detail = refusal["_meta"]["second-brain/gateway"]
                self.assertEqual((detail["field"], detail["action"]), (field, "check_schema"))
                self.assertNotIn("opaque", json.dumps(refusal))
        state = api.status(self.home, self.vault)["local"]
        self.assertFalse(state["pending"])
        self.assertFalse(any(row["sent"] for row in state["operations"] if row["effect"] != "extension"))

    async def test_consent_does_not_override_a_concurrent_edit(self) -> None:
        card = await self.call("record_write", action="create", title="Проверка", type="note")
        tool = "record_lifecycle"
        args = dict(action="delete", id=card["id"], revision=card["revision"])
        self.approve(tool, args, await self.error(tool, **args))
        edited = await self.call("record_write", action="edit", id=card["id"], revision=card["revision"],
                                 body="Данные уточнил владелец")
        stale = await self.client.invoke(tool, args)
        self.assertEqual(stale["_meta"]["second-brain/error"], "conflict")
        self.assertFalse(api.status(self.home, self.vault)["local"]["pending"])
        self.assertEqual((await self.call("record_get", id=card["id"]))["revision"], edited["revision"])
        self.assertIn("confirmation_required", await self.error(tool, **args))

    async def test_confirmation_limit_preserves_reads_and_existing_decisions(self) -> None:
        tool = "record_lifecycle"
        requests = []
        for n in range(11):
            card = await self.call("record_write", action="create", title=f"Сверка {n}", type="note")
            args = dict(action="delete", id=card["id"], revision=card["revision"])
            requests.append((args, await self.client.invoke(tool, args)))
        for _, reply in requests[:10]:
            self.assertIn("gateway/confirmation_required", reply["content"][0]["text"])
        last, rejected = requests[-1]
        self.assertEqual(rejected["_meta"]["second-brain/gateway"], {
            "code": "queue_full", "reason": "confirmation_queue_full", "action": "review_confirmations",
        })
        await self.call("record_get", id=last["id"])
        first, intent = requests[0]
        self.approve(tool, first, intent["content"][0]["text"])
        await self.call(tool, **first)
        self.assertIn("confirmation_required", await self.error(tool, **last))
        state = api.status(self.home, self.vault)["local"]
        self.assertEqual(len(state["pending"]), 10)
        rows = [r for r in state["operations"] if r["tool"] == tool]
        self.assertEqual(sum(r["sent"] for r in rows), 1)
        self.assertTrue(any(r["reason"] == "confirmation_queue_full" for r in state["events"]))

    async def test_transport_refusal_differs_from_approval_limit(self) -> None:
        async with Daily(self.home, self.snapshot, "daily").open() as session:
            with patch.object(local, "MAX_WAITING", 0):
                reply = await session.invoke("record_write", dict(action="create", type="note", title="Заявка"))
            self.assertEqual(reply["_meta"]["second-brain/gateway"], {
                "code": "queue_full", "reason": "transport_queue_full", "action": "wait_for_capacity",
            })
            self.assertNotIn("Connections", reply["content"][0]["text"])
            self.assertFalse(list((self.vault / "Notes").glob("*.md")))

    def capture(self) -> Json:
        return dict(action="capture_text", request_id="stable-capture", text="Проверка бутылки.", title="Лот")

    async def test_keyed_capture_after_success_and_after_processing(self) -> None:
        args = self.capture()
        tool = "inbox_manage"
        first = await self.call(tool, **args)
        peer = Stdio()
        self.addAsyncCleanup(peer.close)
        await peer.start(self.vault, self.home, self.snapshot)
        self.assertEqual(first, (await peer.invoke(tool, dict(args, compact=True)))["structuredContent"])
        key = hashlib.sha256(args["request_id"].encode()).hexdigest()
        index = self.vault / f"Settings/State/arrivals/{key}.json"
        before = index.read_bytes()
        for change in (dict(title="Другой лот"), dict(text="Другая проба")):
            refused = await peer.invoke(tool, {**args, **change})
            self.assertEqual(refused["_meta"]["second-brain/error"], "conflict")
            self.assertEqual(index.read_bytes(), before)
        self.assertEqual(len(list((self.vault / "Inbox").glob("*.md"))), 1)
        self.assertNotIn(args["request_id"], json.dumps(api.status(self.home, self.vault)))
        window = await self.call("inbox_read", action="prepare_chunk", path=first["path"])
        receipt = await self.call(tool, action="apply_chunk", chunk_id=window["chunkId"],
                                  actions=[], default_context=True)
        self.assertTrue(receipt["fileComplete"])
        prior = await self.call(tool, **args)
        self.assertTrue(prior["alreadyProcessed"])
        self.assertEqual(prior["revision"], first["revision"])
        self.assertFalse(list((self.vault / "Inbox").glob("*.md")))

    async def test_capture_key_survives_unknown_outcome_and_reconnect(self) -> None:
        args = self.capture()
        tool = "inbox_manage"
        async with Daily(self.home, self.snapshot, "daily").open() as session:
            with patch.object(local, "MAX_REPLY", 10):
                reply = await session.invoke(tool, args)
        incident, = api.status(self.home, self.vault)["local"]["unknown"]
        self.assertEqual(reply["_meta"]["second-brain/gateway"]["operation"], incident["id"])
        for change in ({}, dict(compact=True), dict(compact=False), dict(text="другое")):
            self.assertIn("gateway/duplicate", await self.error(tool, **{**args, **change}))
        self.assertEqual((await self.call("inbox_read", action="list"))["total"], 1)
        api.review(self.home, self.vault, api.status(self.home, self.vault)["revision"], incident["id"])
        self.assertEqual((await self.call(tool, **args))["path"], "Inbox/Лот.md")
        self.assertEqual((await self.call("inbox_read", action="list"))["total"], 1)

    async def test_unknown_unkeyed_capture_also_ignores_reply_format(self) -> None:
        args = dict(action="capture_text", text="Проверка без ключа")
        async with Daily(self.home, self.snapshot, "daily").open() as session:
            with patch.object(local, "MAX_REPLY", 10):
                reply = await session.invoke("inbox_manage", dict(args, compact=False))
            self.assertEqual(reply["_meta"]["second-brain/gateway"]["code"], "unknown")
        for change in ({}, dict(compact=True)):
            self.assertIn("gateway/duplicate", await self.error("inbox_manage", **args, **change))
        self.assertEqual((await self.call("inbox_read", action="list"))["total"], 1)

    async def test_old_fingerprint_still_blocks_a_capture(self) -> None:
        args = self.capture()
        async with Daily(self.home, self.snapshot, "daily").open() as session:
            fingerprint = digest(["inbox_manage", dict(args, compact=True)])
            op = api.local_send(self.home, session.session, "inbox_manage", "write", fingerprint=fingerprint)
            api.local_finish(self.home, op, "unknown", "timeout")
        self.assertIn("gateway/duplicate", await self.error("inbox_manage", **args))
        self.assertEqual((await self.call("inbox_read", action="list"))["total"], 0)

    async def test_one_decision_and_two_bound_admissions(self) -> None:
        async with Daily(self.home, self.snapshot, "daily").open() as session:
            await session.invoke("inbox_read", dict(action="list"))
            with patch.object(bundle, "requires_approval", wraps=bundle.requires_approval) as decide, \
                    patch.object(api, "local_check", wraps=api.local_check) as preflight, \
                    patch.object(api, "local_send", wraps=api.local_send) as send:
                result = await session.invoke("inbox_manage", self.capture())
            self.assertFalse(result["isError"])
            decide.assert_called_once()
            for check in (preflight, send):
                check.assert_called_once()
                self.assertEqual(check.call_args.kwargs["binding"], (self.vault, self.snapshot.revision))

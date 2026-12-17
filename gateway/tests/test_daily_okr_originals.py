"""Use the same Inbox original for primary and secondary OKR measurements over daily stdio."""
from __future__ import annotations

from second_brain.gateway import api

from daily_harness import DailyHarness, Json


_DAY = "2026-04-08"
_LINES = (
    "2026-04-07. Измерено время ответа 18 мс.",
    "2026-04-07. Покрытие составило 62%.",
    "2026-04-08. Измерено время ответа 12 мс.",
    "2026-04-08. Покрытие составило 80%.",
    "2026-04-08. Закрытое наблюдение. Измерено 11 мс. Покрытие составило 85%.",
)


class DailyOkrOriginals(DailyHarness):
    def approve(self, tool: str, args: Json, text: str) -> str:
        self.fail(f"Unexpected manual step in {tool}.{args.get('action')}")

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        captured = await self.call("inbox_manage", action="capture_text", title="Протокол измерений",
                                   text="\n".join(_LINES))
        actions = [dict(kind="context", line=n, quote=line) for n, line in enumerate(_LINES, 1)]
        actions[-1]["visibility"] = "personal"
        receipt = await self.call("inbox_manage", action="apply", path=captured["path"],
                                  revision=captured["revision"], actions=actions)
        self.assertEqual(receipt["context"], len(_LINES))
        self.source = receipt["source"]
        self.assertEqual(self.source["id"], captured["revision"])
        self.assertTrue(self.source["path"].startswith("Sources/Originals/"))
        original = await self.call("inbox_read", action="original", source_id=self.source["id"], limit=4)
        self.assertEqual(original["lines"], [dict(n=n, text=line) for n, line in enumerate(_LINES[:4], 1)])

        direction = await self.call("record_write", action="create", type="direction", title="ИТ-проекты")
        card = await self.call("okr_manage", action="create_kr", title="КР 1.3. Проверка стенда",
                               direction=direction["id"], objective="Снизить задержки", unit="мс", target=10)
        self.kr = card["id"]
        card = await self.call("okr_manage", action="criterion_add", id=self.kr, revision=card["revision"],
                               title="Время ответа", kind="numeric", primary=True, operator="<=", request_id="time")
        card = await self.call("okr_manage", action="criterion_add", id=self.kr, revision=card["revision"],
                               title="Покрытие", kind="numeric", unit="%", target=90, operator=">=", request_id="coverage")
        self.primary, self.secondary = [item["id"] for item in card["criteria"]]
        self.revision = card["revision"]

    def reference(self, n: int) -> Json:
        return {**self.source, "line": n, "quote": _LINES[n - 1]}

    def records(self) -> dict[str, tuple[int, bytes]]:
        return {
            path.relative_to(self.vault).as_posix(): (path.stat().st_mtime_ns, path.read_bytes())
            for folder in ("Plans", "Tasks", "Settings/State", "Notes", "Sources")
            for path in (self.vault / folder).rglob("*") if path.is_file()
        }

    async def measure(self, line: int, value: int, criterion: str | None = None) -> None:
        request = dict(action="measure", id=self.kr, revision=self.revision, date=_LINES[line - 1][:10],
                       value=value, source=self.reference(line))
        if criterion:
            request.update(action="criterion_measure", criterion_id=criterion)
        # DailyHarness.call automatically approves owner requests. A measurement needs no such grant.
        reply = await self.client.invoke("okr_manage", request)
        self.assertFalse(reply["isError"], reply["content"])
        card = reply["structuredContent"]
        self.assertNotEqual(card["revision"], self.revision)
        self.revision = card["revision"]
        before = self.records()
        retry = await self.client.invoke("okr_manage", request)
        self.assertFalse(retry["isError"], retry["content"])
        self.assertEqual(retry["structuredContent"], card)
        self.assertEqual(self.records(), before)

    async def test_history_and_integrity_of_both_measurements(self) -> None:
        await self.measure(1, 18)
        await self.measure(2, 62, self.secondary)
        await self.measure(3, 12, self.primary)
        await self.measure(4, 80, self.secondary)
        self.assertFalse(api.status(self.home, self.vault)["local"]["pending"])
        metric = await self.call("okr_read", action="show", id=self.kr, section="history")
        self.assertEqual(metric["historyTotal"], 2)
        for cid, values, lines in ((self.primary, ("12", "18"), (3, 1)), (self.secondary, ("80", "62"), (4, 2))):
            page = await self.call("okr_read", action="criterion_show", id=self.kr, criterion_id=cid,
                                   history="measurements")
            self.assertEqual((page["revision"], page["total"]), (self.revision, 2))
            self.assertEqual(len(page["items"]), 2)
            self.assertEqual(page["criterion"]["measurement"], page["items"][0])
            self.assertIsNone(page["criterion"]["resolution"])
            if cid == self.primary:
                self.assertEqual(page["items"], metric["history"])
            for row, value, n in zip(page["items"], values, lines):
                self.assertEqual((row["value"], row["date"]), (value, _LINES[n - 1][:10]))
                source = row["source"]
                self.assertEqual({k: source[k] for k in ("path", "id", "line", "quote")}, self.reference(n))
                self.assertRegex(source["ref"], "^[0-9a-f]{64}$")
                self.assertEqual(source["href"], f'/original/{self.source["id"]}?start={n}')
                self.assertNotIn("unavailable", source)
        check = await self.call("vault_inspect", action="check")
        self.assertEqual(check["issues"]["total"], 0, check)

        # Even a change outside the cited lines invalidates the archived byte identity.
        path = self.vault / self.source["path"]
        original = path.read_bytes()
        path.write_bytes(original + b"\n")
        before = self.records()
        await self.refuse_both({}, {}, category="conflict")
        card = await self.call("okr_read", action="show", id=self.kr, compact=False)
        self.assertTrue(card["measurement"]["source"]["unavailable"])
        for criterion in card["criteria"]:
            self.assertTrue(criterion["measurement"]["source"]["unavailable"])
            self.assertIsNone(criterion["met"])
            for row in criterion["history"]:
                self.assertEqual(set(row["source"]), {"path", "line", "id", "ref", "unavailable"})
        check = await self.call("vault_inspect", action="check")
        self.assertIn("okr.source_unavailable", {item["code"] for item in check["issues"]["items"]})
        self.assertEqual(self.records(), before)
        path.write_bytes(original)
        restored = await self.call("okr_read", action="show", id=self.kr, section="history")
        self.assertEqual(restored, metric)

    async def refuse_both(self, primary: Json, secondary: Json, *, category: str = "refused") -> None:
        for base, change in (
            (dict(action="measure", value=12, source=self.reference(3)), primary),
            (dict(action="criterion_measure", criterion_id=self.secondary, value=80, source=self.reference(4)), secondary),
        ):
            request = {**base, "id": self.kr, "revision": self.revision, "date": _DAY, **change}
            before = self.records()
            reply = await self.client.invoke("okr_manage", request)
            self.assertTrue(reply["isError"])
            self.assertEqual(reply["_meta"]["second-brain/error"], category)
            self.assertNotIn("Закрытое наблюдение", str(reply))
            self.assertEqual(self.records(), before)

    async def test_invalid_or_private_observation_cannot_change_a_result(self) -> None:
        stale = dict(revision="0" * 64)
        await self.refuse_both(stale, stale, category="conflict")
        for patch in (dict(value=13), dict(date="2026-04-07")):
            with self.subTest(patch=patch):
                await self.refuse_both(patch, patch)
        for patch, category in ((dict(line=1), "refused"), (dict(quote="Чужая цитата"), "refused"),
                                (dict(ref="0" * 64), "conflict"), (dict(id="0" * 64), "conflict")):
            with self.subTest(patch=patch):
                await self.refuse_both(dict(source={**self.reference(3), **patch}),
                                       dict(source={**self.reference(4), **patch}), category=category)
        await self.refuse_both(dict(source=self.reference(5), value=11), dict(source=self.reference(5), value=85),
                               category="conflict")
        await self.refuse_both(dict(source=dict(self.reference(5), quote="11 мс"), value=11),
                               dict(source=dict(self.reference(5), quote="85%"), value=85), category="conflict")
        card = await self.call("okr_read", action="show", id=self.kr, compact=False)
        self.assertEqual(card["revision"], self.revision)
        self.assertEqual(card["history"], [])
        self.assertTrue(all(not criterion["history"] for criterion in card["criteria"]))
        self.assertNotIn("Закрытое наблюдение", str(card))

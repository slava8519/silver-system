"""Daily calls through the shipped executable, with real Markdown and isolated state."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from daily_harness import DailyHarness, Stdio
from second_brain.gateway import api
from second_brain_gateway.bundle import prepare
from second_brain_gateway.effects import ACTIONS, reviewed_catalog
from second_brain_gateway.policy import compact, digest


class DailyCards(DailyHarness):
    async def test_large_project_respects_response_mode_through_daily(self) -> None:
        catalog = (await self.client.request("tools/list", {}))["result"]["tools"]
        for tool in catalog:
            fields = tool["inputSchema"]["properties"]
            if "compact" in fields:
                self.assertIs(fields["compact"]["default"], False, tool["name"])
        step = "Сверить журнал. " * 330
        project = await self.call("record_write", action="create", title="Проверки", type="project", next_step=step)
        task = await self.call("task_manage", action="create", title="Сверка", project=project["id"])
        args = dict(action="project_gantt", id=project["id"], limit=20)
        full = await self.call("plan_read", **args)
        self.assertGreater(len(compact(full).encode()), 8800)
        self.assertEqual(full, await self.call("plan_read", **args, compact=False))
        self.assertEqual(full["items"][0]["revision"], task["revision"])
        self.assertIn("max_chars", await self.error("plan_read", **args, compact=True))
        self.assertIn("max_chars", await self.error("plan_read", **args, max_chars=8800))
        reduced = await self.call("plan_read", **args, compact=True, max_chars=40000)
        self.assertEqual(reduced["items"][0]["id"], task["id"])
        self.assertNotIn("revision", reduced["items"][0])

    async def test_daily_operations_sources_and_lifecycle(self) -> None:
        for action in ("init", "install_skills"):
            await self.call("vault_check", action=action)
        direction = await self.call("record_write", action="create", title="Проверки", type="direction")
        info = {"id": direction["id"], "revision": direction["revision"]}
        desk = await self.call("project_updates", action="write", field="desk", text="Начать", actor="manual", **info)
        closed = await self.call("project_updates", action="close_desk", id=direction["id"], revision=desk["revision"],
                                 entry_id=desk["desk"][0]["entryId"], actor="manual", resolution="Готово")
        self.assertEqual(closed["deskTotal"], 0)
        self.assertEqual((await self.call("project_updates", action="read", id=direction["id"]))["total"], 1)
        await self.call("project_updates", action="archive_history", id=direction["id"])
        promote = dict(action="promote_to_project", id=direction["id"], revision=closed["revision"], title="Первый")
        self.assertTrue((await self.call("record_lifecycle", **promote, dry_run=True))["dryRun"])
        self.assertFalse((await self.call("record_lifecycle", **promote, dry_run=False))["dryRun"])
        for action in ("archive", "rename", "delete"):
            item = await self.call("record_write", action="create", type="note", title="Заметка " + action)
            args = dict(action=action, id=item["id"], revision=item["revision"])
            if action == "rename":
                args["new_title"] = "Новое название"
            preview = await self.call("record_lifecycle", **args, dry_run=True)
            self.assertTrue(preview["dryRun"])
            if action in ("rename", "delete"):
                safe = await self.call("vault_inspect", **dict(args, action=action + "_preview"))
                self.assertEqual(safe, preview)
                self.assertFalse(api.status(self.home, self.vault)["local"]["pending"])
            await self.call("record_lifecycle", **args)
            self.assertFalse((self.vault / item["path"]).exists())
        persons = [await self.call("people_manage", action="create", name=label) for label in ("Test One", "Test Two")]
        first, second = [await self.call("people_read", action="show", id=person["id"]) for person in persons]
        merge = dict(action="merge_people", keep_id=first["id"], keep_revision=first["revision"],
                     merge_id=second["id"], merge_revision=second["revision"])
        await self.call("record_lifecycle", **merge, dry_run=True)
        self.assertEqual((await self.call("record_lifecycle", **merge))["keepId"], first["id"])
        for tool in ("record_lifecycle", "vault_inspect"):
            await self.call(tool, action="find_references", id=direction["id"])
        for tool in ("vault_inspect", "vault_check"):
            await self.call(tool, action="verify_citations", citations=[dict(path=direction["path"], line=1)])
            await self.call(tool, action="check", links=True)
        for action in ("refresh_all", "rebuild"):
            await self.call("vault_check", action=action)
        await self.call("vault_check", action="check", snapshot="new")
        for mode in ("brief", "states", "folders", "arrivals", "map", "attention"):
            await self.call("vault_overview", mode=mode)
        for tool in ("record_lifecycle", "project_updates", "vault_check", "vault_inspect"):
            self.assertEqual({a for t, a in self.covered if t == tool}, set(ACTIONS[tool]))

    async def test_each_action_can_be_denied_before_the_child(self) -> None:
        sent = 0
        for tool in reviewed_catalog():
            for action in ACTIONS.get(tool["name"], {"": ""}):
                args = {"action": action} if action else {}
                # Unsupported preview spelling is always rejected, including on immediate writes.
                error = await self.error(tool["name"], **args, dryRun=True)
                self.assertIn("gateway/", error)
                sent += 1
        self.assertEqual(sent, 194)
        await self.error("read_lines", items=[dict(path="Notes/a.md", start=1, end=2),
                                              dict(path="../other/Notes/b.md", start=1, end=2)])
        await self.error("record_get", id="x", source_kee="other")
        await self.error("task_manage", action="create", title="No", dry_run=True)
        rows = api.status(self.home, self.vault)["local"]["operations"]
        self.assertEqual(sum(r["sent"] for r in rows if r["effect"] != "extension"), 0)
        self.assertEqual(sum(r["denied"] for r in rows), 197)

    async def test_invalid_previews_never_reach_the_child(self) -> None:
        args = dict(action="delete_preview", id="target", revision="r")
        for invalid in (dict(args, action="rename_preview"), dict(args, new_title="rename"),
                        dict(args, force=True), dict(args, dry_run=False), dict(args, snapshot="new"),
                        dict(args, action="find_references"), dict(args, revision=" ")):
            self.assertIn("gateway/", await self.error("vault_inspect", **invalid))
        state = api.status(self.home, self.vault)["local"]
        rows = [r for r in state["operations"] if r["tool"] == "vault_inspect"]
        self.assertEqual(sum(r["sent"] for r in rows), 0)
        self.assertEqual(sum(r["denied"] for r in rows), 7)
        self.assertFalse(state["pending"])

    async def test_exact_consent_and_no_replay(self) -> None:
        row = await self.call("record_write", action="create", title="Disposable", type="note")
        args = dict(action="delete", id=row["id"], revision=row["revision"], force=True)
        text = await self.error("record_lifecycle", **args)
        self.assertIn("confirmation_required", text)
        state = api.status(self.home, self.vault)
        token = state["local"]["pending"][0]["id"]
        self.assertIn(token, text)
        self.assertIn(compact(["record_lifecycle", args]), text)
        self.assertNotIn(row["id"], compact(state))
        api.review(self.home, self.vault, state["revision"], token, confirmation=digest(["record_lifecycle", args]))
        self.assertIn("confirmation_required", await self.error("record_lifecycle", **dict(args, force=False)))
        await self.call("record_lifecycle", **args)
        self.assertIn("confirmation_required", await self.error("record_lifecycle", **args))

    async def test_two_writers_and_manual_change(self) -> None:
        peer = Stdio()
        self.addAsyncCleanup(peer.close)
        await peer.start(self.vault, self.home, self.snapshot)
        create = dict(action="create", title="Пример", type="note", body="Text", request_id="stable-id")
        item = await self.call("record_write", **create)
        self.assertEqual(item, (await peer.invoke("record_write", create))["structuredContent"])
        await self.error("record_write", **dict(create, body="different"))
        self.assertEqual(len(list((self.vault / "Notes").glob("*.md"))), 1)
        edit = dict(action="edit", id=item["id"], revision=item["revision"])
        results = await asyncio.gather(self.client.invoke("record_write", dict(edit, body="a")),
                                       peer.invoke("record_write", dict(edit, body="b")))
        self.assertEqual(sum(bool(x["isError"]) for x in results), 1)
        success, = [x["structuredContent"] for x in results if not x["isError"]]
        path = self.vault / item["path"]
        with path.open("a", encoding="utf-8") as file:
            file.write("\nРучная правка\n")
        for _ in range(3):
            error = await self.error("record_write", **dict(edit, revision=success["revision"], body="overwrite"))
            self.assertNotIn("gateway/", error)
        live = await self.call("record_get", id=item["id"])
        self.assertIn("Ручная правка", live["body"])
        self.assertNotEqual(live["revision"], success["revision"])
        self.assertFalse(api.status(self.home, self.vault)["local"]["paused"])


class DirectComparison(unittest.IsolatedAsyncioTestCase):
    async def test_three_directions_and_investigation(self) -> None:
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            a, b, home = root / "Прямой A", root / "Через шлюз B", root / "home"
            root_dir = Path(__file__).resolve().parents[2]
            example = root_dir / "examples/analyst_vault.py"
            env = {**os.environ, "PYTHONPATH": str(root_dir), "PYTHONSAFEPATH": "1"}
            data = json.loads(subprocess.check_output([sys.executable, "-s", "-B", example, a], env=env))
            shutil.copytree(a, b)
            note_id = data["environments"]["shop-lab"]
            lock = prepare(b, pair=[note_id, "metrics-lab"])
            lock.install(home, b, "")
            direct, proxy, restricted = Stdio(), Stdio(), Stdio()
            try:
                await direct.start(a, root / "direct")
                await proxy.start(b, home, lock)
                self.assertEqual(direct.hello["instructions"], proxy.hello["instructions"])
                for method in ("tools/list", "resources/list", "resources/templates/list", "prompts/list"):
                    self.assertEqual((await direct.request(method, {}))["result"], (await proxy.request(method, {}))["result"])
                for identifier in data["environments"].values():
                    actual = await proxy.invoke("record_get", {"id": identifier})
                    expected = await direct.invoke("record_get", {"id": identifier})
                    self.assertNotIn(str(a), compact(actual))
                    self.assertEqual(compact(expected).replace(str(a), str(b)), compact(actual))
                for key, direction in data["directions"].items():
                    args = dict(action="create", type="note", title="Источник " + key, body="Тестовая строка",
                                direction=direction, aliases=["Ещё " + key], request_id="example-" + key)
                    outcomes = []
                    for client in (direct, proxy):
                        row = (await client.invoke("record_write", args))["structuredContent"]
                        update = dict(action="edit", id=row["id"], revision=row["revision"], body="Уточнение " + key)
                        changed = (await client.invoke("record_write", update))["structuredContent"]
                        self.assertNotEqual(row["revision"], changed["revision"])
                        live = (await client.invoke("record_get", {"id": row["id"]}))["structuredContent"]
                        self.assertEqual((live["revision"], live["direction"]), (changed["revision"], direction))
                        self.assertTrue((await client.invoke("record_write", dict(update, body="stale")))["isError"])
                        hits = (await client.invoke("vault_search", dict(query="Уточнение", scopes=["note"],
                                                                        directions=[direction])))["structuredContent"]
                        hit = hits["items"][0]
                        self.assertEqual(hit["path"], row["path"])
                        source = dict(path=row["path"], start=hit["start"], end=hit["start"])
                        lines = await client.invoke("read_lines", dict(items=[source, source]))
                        self.assertIn("Уточнение " + key, compact(lines))
                        outcomes.append((row["path"], live["title"], live["aliases"], live["body"], hit["start"]))
                    self.assertEqual(*outcomes)
                address = (await proxy.invoke("open_web", dict(view="gateway")))["structuredContent"]["origin"]
                for _ in range(20):
                    self.assertFalse((await proxy.invoke("record_get", {"id": note_id}))["isError"])
                self.assertEqual(urlopen(address, timeout=3).status, 200)
                await restricted.start(b, home, lock, "investigation")
                self.assertNotIn("instructions", restricted.hello)
                self.assertNotIn("resources", restricted.hello["capabilities"])
                self.assertNotIn("prompts", restricted.hello["capabilities"])
                catalog = (await restricted.request("tools/list", {}))["result"]["tools"]
                self.assertEqual([x["name"] for x in catalog], ["record_get"])
                for action, args in [("resources/list", {}), ("resources/read", {"uri": "vault://owner"}),
                                     ("prompts/list", {}), ("prompts/get", {"name": "anything"})]:
                    self.assertIn("error", await restricted.request(action, args))
                good = {"id": note_id, "source_key": "metrics-lab"}
                response = await restricted.invoke("record_get", good)
                self.assertFalse(response["isError"])
                self.assertEqual(response["structuredContent"]["sourceKey"], "metrics-lab")
                for name, args in (("record_get", dict(good, id="other")), ("record_get", {"id": note_id}),
                                   ("record_get", dict(good, source_key="code-lab")),
                                   ("people_read", {"action": "owner_context"}), ("open_web", {"restart": True}),
                                   ("personalization_read", {"action": "resolve", "operation": "ask", "audience": "owner"}),
                                   ("personalization_manage", {"action": "propose"}),
                                   ("vault_search", {"query": "other"}), ("record_write", {"action": "create"})):
                    self.assertTrue((await restricted.invoke(name, args))["isError"])
                state = api.status(home, b)
                self.assertEqual(sum(item["sent"] for item in state["local"]["operations"]
                                     if item["mode"] == "investigation"), 1)
                self.assertEqual(state["sources"], [])
            finally:
                for driver in (direct, proxy, restricted):
                    if hasattr(driver, "proc"):
                        await driver.close()
            with self.assertRaises(OSError):
                urlopen(address, timeout=1)

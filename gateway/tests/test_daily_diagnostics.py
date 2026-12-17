"""Refusals over real stdio carry safe reasons before a single tool send."""
from __future__ import annotations

from daily_harness import DailyHarness, Json, Stdio
from second_brain.gateway import api
from second_brain_gateway.effects import reviewed_catalog
from second_brain_gateway.policy import compact

_MARKER = "UntrustedClientMarker179"


class DailyDiagnostics(DailyHarness):
    async def refusal(
        self, tool: str, args: Json, code: str, reason: str, field: str = "", action: str = "check_schema",
    ) -> Json:
        reply = await self.client.invoke(tool, args)
        self.assertTrue(reply["isError"])
        detail = {"code": code, "reason": reason, "action": action}
        if field:
            detail["field"] = field
        self.assertEqual(reply["_meta"], {"second-brain/gateway": detail})
        text = reply["content"][0]["text"]
        self.assertTrue(text.startswith("gateway/" + code + "."))
        for key in ("reason", "action", "field"):
            if key in detail:
                self.assertIn(f"{key}={detail[key]}", text)
        self.assertNotIn("Connections", text)
        if action == "adjust_inbox_size":
            self.assertIn("Request not sent.", text)
            self.assertIn("once without asking for confirmation", text)
            self.assertIn("Do not retry the unchanged request.", text)
            self.assertNotIn("Do not retry automatically", text)
        else:
            self.assertIn("Do not retry automatically", text)
        for marker in (_MARKER, str(self.vault), str(self.home), "Traceback"):
            self.assertNotIn(marker, compact(reply))
        return reply

    def assert_no_sends(self, count: int) -> None:
        status = api.status(self.home, self.vault)
        self.assertNotIn(_MARKER, compact(status))
        rows = [r for r in status["local"]["operations"] if r["effect"] != "extension"]
        self.assertEqual(sum(r["sent"] for r in rows), 0)
        self.assertEqual(sum(r["denied"] for r in rows), count)
        self.assertFalse(status["local"]["pending"])

    async def test_only_declared_bounds_leave_the_validator(self) -> None:
        for field, invalid, lower, upper in (("max_chars", 543219, 1000, 40000),
                                             ("hits_per_file", -712, 1, 10), ("limit", 407, 1, 100)):
            with self.subTest(field=field):
                reply = await self.refusal("vault_search", {"query": _MARKER, field: invalid},
                                           "schema", "invalid_value", field)
                text = reply["content"][0]["text"]
                self.assertIn(f"minimum={lower} maximum={upper}", text)
                self.assertNotIn(str(invalid), compact(reply))
        self.assert_no_sends(3)

    async def test_inbox_size_correction_is_advice_only_before_dispatch(self) -> None:
        catalog = {tool["name"]: tool["inputSchema"]["properties"] for tool in reviewed_catalog()}
        cases = (
            ("prepare_chunk", "window_size", -712, "minimum"),
            ("prepare_chunk", "max_chars", 5432198, "maximum"),
            ("read", "limit", -712, "minimum"),
            ("read", "max_chars", 5432198, "maximum"),
            ("original", "limit", -712, "minimum"),
            ("original", "max_chars", 5432198, "maximum"),
        )
        for tool in ("inbox_read", "inbox_manage"):
            for action, field, invalid, bound in cases:
                with self.subTest(tool=tool, action=action, field=field):
                    target = "source_id" if action == "original" else "path"
                    args = {"action": action, target: _MARKER, field: invalid}
                    reply = await self.refusal(tool, args, "schema", "invalid_value", field, "adjust_inbox_size")
                    words = reply["content"][0]["text"].replace(".", " ").split()
                    self.assertIn(f"{bound}={catalog[tool][field][bound]}", words)
                    self.assertNotIn(str(invalid), compact(reply))
        self.assert_no_sends(2 * len(cases))

    async def test_inbox_size_advice_excludes_writes_other_fields_and_bad_types(self) -> None:
        cases = (
            ("apply_chunk", "window_size", -712, "invalid_value"),
            ("apply_chunk", "max_chars", 5432198, "invalid_value"),
            ("capture_text", "limit", -712, "invalid_value"),
            ("list", "limit", -712, "invalid_value"),
            ("rules", "max_chars", 5432198, "invalid_value"),
            ("read", "window_size", -712, "invalid_value"),
            ("original", "start", -712, "invalid_value"),
            ("prepare_chunk", "limit", -712, "invalid_value"),
            ("prepare_chunk", "overlap", -712, "invalid_value"),
            ("prepare_chunk", "start_line", -712, "invalid_value"),
            ("prepare_chunk", "window_size", _MARKER, "invalid_type"),
            ("read", "max_chars", False, "invalid_type"),
        )
        for action, field, invalid, reason in cases:
            with self.subTest(action=action, field=field):
                await self.refusal("inbox_manage", {"action": action, field: invalid}, "schema", reason, field)
        self.assert_no_sends(len(cases))

    async def test_declared_fields_and_types_for_all_daily_tools(self) -> None:
        catalog = reviewed_catalog()
        self.assertEqual(len(catalog), 23)
        count = 0
        for tool in catalog:
            name, schema = tool["name"], tool["inputSchema"]
            with self.subTest(tool=name):
                args = {key: schema["properties"][key].get("enum", [_MARKER])[0]
                        for key in schema.get("required", [])}
                await self.refusal(name, {**args, _MARKER: _MARKER}, "schema", "unknown_field")
                field = "action" if "action" in schema["properties"] else next(iter(schema["properties"]))
                await self.refusal(name, {**args, field: {_MARKER: _MARKER}}, "schema", "invalid_type", field)
                count += 2
                if "action" in schema.get("required", []):
                    await self.refusal(name, {}, "schema", "missing_field", "action")
                    count += 1
        await self.refusal("record_get", {"type": _MARKER}, "schema", "invalid_enum", "type")
        await self.refusal("vault_search", {"query": _MARKER, "scopes": [_MARKER]},
                           "schema", "invalid_enum", "scopes[]")
        await self.refusal("task_manage", {"action": "create", "dry_run": True, "title": _MARKER},
                           "arguments", "unsupported_preview", "dry_run")
        await self.refusal("vault_overview", {"action": _MARKER}, "scope", "unknown_field")
        await self.refusal("record_write", {"action": "create", "type": "note", "title": _MARKER,
                                            "dryRun": True}, "arguments", "unknown_field")
        self.assert_no_sends(count + 5)
        self.assertFalse(list((self.vault / "Notes").glob("*.md")))

    async def test_read_only_flags_are_rejected_before_forwarding_writes(self) -> None:
        await self.refusal("report_read", {"action": "weekly_review", "save": True},
                           "schema", "invalid_enum", "save")
        await self.refusal("plan_read", {"action": "task_scenario", "apply": True},
                           "schema", "invalid_enum", "apply")
        self.assert_no_sends(2)

    async def test_forbidden_paths_and_whole_batch_before_send(self) -> None:
        good = {"path": "Notes/" + _MARKER + ".md", "start": 1, "end": 1}
        (self.vault / good["path"]).write_text(_MARKER)
        home = await self.refusal("read_lines", dict(good, path="Home.md"), "arguments", "path_category",
                                  "path", "use_allowed_path")
        absent = await self.refusal("read_lines", dict(good, path=_MARKER + ".md"), "arguments", "path_category",
                                    "path", "use_allowed_path")
        self.assertEqual(home, absent)
        self.assertNotIn("Home.md", compact(home))
        self.assertIn("Sources/Originals", compact(home))
        for folder in ("Sources/Arrivals/", "Settings/State/"):
            other = dict(good, path=folder + _MARKER + ".json")
            reply = await self.refusal("read_lines", {"items": [good, other]}, "arguments", "service_path",
                                       "items[].path", "use_source_path")
            self.assertIn("originalPath", compact(reply))
        link = "Notes/" + _MARKER + "-alias.md"
        (self.vault / link).symlink_to(self.vault / good["path"])
        cases = [
            ({"items": [dict(good, path="../" + _MARKER), good], "offset": 1},
             "arguments", "path_category", "items[].path", "use_allowed_path"),
            ({"items": [good, dict(good, path=link)]}, "arguments", "unsafe_path", "items[].path", "use_allowed_path"),
            ({"items": [good, dict(good, start=1.0)]}, "schema", "invalid_type", "items[].start", "check_schema"),
            ({"items": [good, dict(good, end=True)]}, "schema", "invalid_type", "items[].end", "check_schema"),
            ({"items": [good, {"path": _MARKER}]}, "schema", "missing_field", "items[].start", "check_schema"),
            ({"items": [good, {**good, _MARKER: 1}]}, "schema", "unknown_field", "items[]", "check_schema"),
            ({"items": [good], **good}, "arguments", "mixed_input", "items", "check_schema"),
            ({"path": good["path"]}, "arguments", "missing_field", "start", "check_schema"),
            ({"items": [good, dict(good, end=201)]}, "arguments", "invalid_range", "items[].end", "check_range"),
            ({"items": [good, dict(good, start=2)]}, "arguments", "invalid_range", "items[].end", "check_range"),
            ({"items": [dict(good, end=200)] * 4}, "arguments", "invalid_range", "items", "check_range"),
            ({"items": [good], "offset": 1}, "arguments", "invalid_range", "offset", "check_range"),
        ]
        for args, code, reason, field, action in cases:
            await self.refusal("read_lines", args, code, reason, field, action)
        self.assert_no_sends(4 + len(cases))

    async def test_pause_and_revision_require_distinct_actions(self) -> None:
        missing = await self.client.invoke("plan_gantt", {"action": "close_apply", "id": _MARKER})
        self.assertEqual(missing["_meta"]["second-brain/gateway"], {
            "code": "revision_required", "reason": "revision_required", "action": "preview",
        })
        self.assertNotIn(_MARKER, compact(missing))
        api.pause(self.home, self.vault, "@local", True, api.status(self.home, self.vault)["revision"])
        paused = await self.client.invoke("record_get", {"id": _MARKER})
        self.assertEqual(paused["_meta"]["second-brain/gateway"], {
            "code": "paused", "reason": "paused", "action": "check_connections",
        })
        self.assertNotIn(_MARKER, compact(paused))
        self.assert_no_sends(2)

    async def test_rejected_record_type_and_independent_report_read(self) -> None:
        template = await self.call("report_manage", action="templates", title="Протокол", audience="Автор",
                                   body="## Результат", guidance="Указать результат.")
        issue = await self.call("report_manage", action="save", title="Проверка", template_id=template["id"],
                                template_version=template["version"], body="## Результат\nПроба готова.", draft=True)
        result = await self.refusal("record_get", {"type": "report_issue"}, "schema", "invalid_enum", "type")
        self.assertNotIn("report_issue", compact(result))
        rows = api.status(self.home, self.vault)["local"]["operations"]
        self.assertEqual(sum(r["sent"] for r in rows if r["effect"] != "extension"), 2)
        fresh = Stdio()
        self.addAsyncCleanup(fresh.close)
        await fresh.start(self.vault, self.home, self.snapshot)
        listed = await fresh.invoke("report_read", {"action": "list"})
        row, = listed["structuredContent"]["items"]
        self.assertEqual(row["id"], issue["id"])
        detail = await fresh.invoke("report_read", {"action": "show", "id": row["id"]})
        self.assertEqual(detail["structuredContent"]["revision"], issue["revision"])
        self.assertIn("Проба готова.", detail["structuredContent"]["body"])

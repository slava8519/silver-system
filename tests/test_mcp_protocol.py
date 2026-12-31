from contextlib import closing
from io import BytesIO, StringIO, TextIOWrapper
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.error
import urllib.request
from second_brain import mcp_server
from second_brain.core import storage
from second_brain.planning import api as planning

if __package__:
    from .mcp_server_fixture import MCPServerFixture, EXPECTED_TOOLS, _notify, _rpc
else:
    from mcp_server_fixture import MCPServerFixture, EXPECTED_TOOLS, _notify, _rpc


class MCPProtocolTests(MCPServerFixture):
    def test_compact_is_opt_in_for_every_tool_that_supports_it(self) -> None:
        options = {tool["name"]: tool["inputSchema"]["properties"]["compact"]
                   for tool in mcp_server.tool_definitions() if "compact" in tool["inputSchema"]["properties"]}
        self.assertEqual(set(options), {
            "vault_search", "record_get", "inbox_read", "people_read", "plan_read", "okr_read", "report_read",
            "inbox_manage", "people_manage", "plan_gantt", "task_manage", "project_updates", "okr_manage", "report_manage",
        })
        for name, field in options.items():
            with self.subTest(tool=name):
                self.assertEqual(field["type"], "boolean")
                self.assertIs(field["default"], False)
                self.assertNotIn("default true", field["description"].lower())

    def test_bad_resource_and_unreadable_json_do_not_end_stdio_session(self) -> None:
        uris = ["vault://[plan/incomplete", "vault://file/Notes/%ff.md",
                "vault://file/Notes/test.md?start=", "vault://file/Notes/test.md?end=1&end=7"]
        requests = [json.dumps({"jsonrpc": "2.0", "method": "resources/read", "id": i,
                                "params": {"uri": uri}}) for i, uri in enumerate(uris)]
        requests.extend(["[" * 1500, json.dumps({"jsonrpc": "2.0", "id": 70, "method": "partial_\ud800"}),
                         json.dumps({"jsonrpc": "2.0", "id": 71, "method": "ping"})])
        output = TextIOWrapper(BytesIO(), encoding="utf-8")
        self.addCleanup(output.close)
        mcp_server.serve_stdio(self.root, stdin=StringIO("\n".join(requests)), stdout=output)
        output.seek(0)
        replies = [json.loads(line) for line in output]
        self.assertEqual(len(replies), len(requests))
        for i in range(len(uris)):
            self.assertEqual((replies[i]["id"], replies[i]["error"]["code"]), (i, -32602))
        self.assertEqual(replies[-3]["error"]["code"], -32700)
        self.assertEqual(replies[-2]["error"]["code"], -32601)
        self.assertEqual(replies[-1], {"jsonrpc": "2.0", "id": 71, "result": {}})

    def test_stdio_new_actions_roundtrip(self):
        # Verify the newly added actions work cleanly over real newline-delimited stdio JSON-RPC.
        dir_rec = storage.read_record(storage.create(self.root, "direction", "Ops", "Operations"))
        ext = Path(self._tmp.name) / "shot.png"
        ext.write_bytes(b"\x89PNG\r\n\x1a\nstdio-shot")

        proc = subprocess.Popen(
            [sys.executable, "-m", "second_brain.mcp_server", "--vault", str(self.root), "--lang", "en"],
            env={**os.environ, 'SECOND_BRAIN_IMPORT_DIR': str(ext.parent)},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            init_res = _rpc(proc, 1, "initialize", {"protocolVersion": "2025-03-26"})
            self.assertEqual(init_res["result"]["protocolVersion"], "2025-03-26")
            _notify(proc, "notifications/initialized")

            tools = _rpc(proc, 2, "tools/list")["result"]["tools"]
            self.assertEqual([t["name"] for t in tools], EXPECTED_TOOLS)

            r_rule = _rpc(
                proc,
                3,
                "tools/call",
                {
                    "name": "inbox_manage",
                    "arguments": {
                        "action": "save_rule",
                        "direction": dir_rec["id"],
                        "instructions": "Collect ops facts.",
                        "person_visibilities": ["shared"],
                    },
                },
            )
            self.assertFalse(r_rule["result"]["isError"], r_rule)

            r_file = _rpc(
                proc,
                4,
                "tools/call",
                {"name": "inbox_manage", "arguments": {"action": "capture_file", "file_path": str(ext)}},
            )
            self.assertFalse(r_file["result"]["isError"], r_file)
            self.assertEqual(r_file["result"]["structuredContent"]["path"], "Inbox/shot.png")

            r_map = _rpc(
                proc,
                5,
                "tools/call",
                {"name": "vault_overview", "arguments": {"mode": "map", "map_action": "home"}},
            )
            self.assertFalse(r_map["result"]["isError"], r_map)
            self.assertEqual(r_map["result"]["structuredContent"]["total"], 1)

            r_reb = _rpc(
                proc,
                6,
                "tools/call",
                {"name": "vault_check", "arguments": {"action": "rebuild"}},
            )
            self.assertFalse(r_reb["result"]["isError"], r_reb)
            self.assertEqual(r_reb["result"]["structuredContent"]["index"], "rebuilt")

            proc.stdin.close()
            self.assertEqual(proc.wait(timeout=10), 0)
            self.assertEqual(proc.stderr.read(), "")
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            proc.stdout.close()
            proc.stderr.close()

    def test_open_gateway_dashboard_and_environment_filter(self) -> None:
        srv = mcp_server.SecondBrainMCPServer(self.root, lang="ru", web_port=0)
        self.addCleanup(srv.close)
        listing = srv.handle_message('{"jsonrpc":"2.0","id":1,"method":"tools/list"}')
        tools = {item["name"]: item for item in listing["result"]["tools"]}
        self.assertIn("gateway", tools["open_web"]["inputSchema"]["properties"]["view"]["enum"])
        first = srv.call_tool("open_web", {"view": "gateway"})
        self.assertFalse(first["isError"], first)
        origin = first["structuredContent"]["origin"]
        self.assertEqual(first["structuredContent"]["url"], origin + "/#gateway")
        scoped = srv.call_tool("open_web", {"view": "gateway", "lang": "en", "id": "n/1&source=logs"})
        self.assertFalse(scoped["isError"], scoped)
        self.assertEqual(scoped["structuredContent"]["url"], origin + "/?lang=en#gateway?environment=n%2F1%26source%3Dlogs")

    def test_open_web_restart_and_port_fallback(self):
        import socket

        # Reserve a free port, release it, then bind MCP web server to that exact port.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            fixed_port = probe.getsockname()[1]

        srv = mcp_server.SecondBrainMCPServer(self.root, lang="ru", web_port=fixed_port)
        try:
            first = srv.call_tool("open_web", {"view": "overview"})
            self.assertFalse(first["isError"], first)
            info1 = first["structuredContent"]
            self.assertEqual(info1["port"], fixed_port)
            self.assertNotIn("restarted", info1)
            self.assertNotIn("portFallback", info1)
            first_httpd = srv._httpd

            # Reuse without restart keeps the same httpd instance.
            reused = srv.call_tool("open_web", {"view": "inbox"})
            self.assertFalse(reused["isError"], reused)
            self.assertIs(srv._httpd, first_httpd)
            self.assertNotIn("restarted", reused["structuredContent"])

            # Restart replaces the background httpd while keeping the configured port.
            restarted = srv.call_tool("open_web", {"view": "overview", "restart": True})
            self.assertFalse(restarted["isError"], restarted)
            info2 = restarted["structuredContent"]
            self.assertTrue(info2["restarted"])
            self.assertEqual(info2["port"], fixed_port)
            self.assertIsNot(srv._httpd, first_httpd)
            with closing(urllib.request.urlopen(info2["url"], timeout=5)) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            srv.close()

        # When the configured port is already occupied by another process, fall back to an ephemeral port.
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        busy_port = blocker.getsockname()[1]
        srv2 = mcp_server.SecondBrainMCPServer(self.root, lang="ru", web_port=busy_port)
        try:
            fallback = srv2.call_tool("open_web", {"view": "overview"})
            self.assertFalse(fallback["isError"], fallback)
            info = fallback["structuredContent"]
            self.assertTrue(info["running"])
            self.assertTrue(info["portFallback"])
            self.assertEqual(info["requestedPort"], busy_port)
            self.assertNotEqual(info["port"], busy_port)
            self.assertIn(str(busy_port), info["warning"])
            with closing(urllib.request.urlopen(info["url"], timeout=5)) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            srv2.close()
            blocker.close()

    def test_unknown_top_level_arguments_are_rejected_before_dispatch(self):
        srv = mcp_server.SecondBrainMCPServer(self.root)
        self.addCleanup(srv.close)
        for tool in mcp_server.tool_definitions():
            with self.subTest(tool=tool["name"]):
                self.assertIs(tool["inputSchema"]["additionalProperties"], False)
                result = srv.call_tool(tool["name"], {"revisoin": "mistyped"})
                self.assertTrue(result["isError"])
                self.assertIn("revisoin", result["content"][0]["text"])

    def test_tool_annotations_and_attention_overview(self):
        tools = {t["name"]: t for t in mcp_server.tool_definitions()}
        self.assertEqual(list(tools.keys()), EXPECTED_TOOLS)
        for name, tool in tools.items():
            ann = tool.get("annotations")
            self.assertIsInstance(ann, dict, f"Missing annotations on {name}")
            for key in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                self.assertIn(key, ann, f"Missing {key} on {name}")
            self.assertFalse(ann["openWorldHint"], name)
        for ro in (
            "vault_overview",
            "context_bundle",
            "vault_search",
            "read_lines",
            "record_get",
            "people_read",
            "plan_read",
            "okr_read",
            "report_read",
            "vault_inspect",
            "personalization_read",
        ):
            self.assertTrue(tools[ro]["annotations"]["readOnlyHint"], ro)
            self.assertFalse(tools[ro]["annotations"]["destructiveHint"], ro)
            self.assertTrue(tools[ro]["annotations"]["idempotentHint"], ro)
        for name in ("open_web", "inbox_read"):
            self.assertFalse(tools[name]["annotations"]["readOnlyHint"])
            self.assertFalse(tools[name]["annotations"]["idempotentHint"])
        self.assertFalse(tools["personalization_manage"]["annotations"]["readOnlyHint"])
        self.assertTrue(tools["record_lifecycle"]["annotations"]["destructiveHint"])

        dir_rec = storage.read_record(storage.create(self.root, "direction", "Ops", "Operations"))
        plan = planning.Planning(self.root).create_plan("Q4 Plan", request_id="att-plan-1")
        task = planning.Planning(self.root).create_task("Overdue task", direction=dir_rec["id"], due="2020-01-01")
        planning.Planning(self.root).add_task(plan["id"], task["id"])

        srv = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        try:
            cap = srv.call_tool("inbox_manage", {"action": "capture_text", "title": "inbox-note", "text": "New inbox note"})
            self.assertFalse(cap["isError"], cap)
            att = srv.call_tool("vault_overview", {"mode": "attention"})
            self.assertFalse(att["isError"], att)
            data = att["structuredContent"]
            self.assertEqual(data["inboxNew"], 1)
            self.assertEqual(data["overdueCount"], 1)
            self.assertEqual(data["upcoming"][0]["id"], task["id"])
            self.assertEqual(data["server"]["name"], "second-brain")
            self.assertEqual(data["server"]["vault"], str(self.root))
            self.assertTrue(data["server"]["startedAt"])
            self.assertFalse(data["server"]["webRunning"])
            self.assertIsNone(data["server"]["webUrl"])

            web = srv.call_tool("open_web", {"view": "overview"})
            self.assertFalse(web["isError"], web)
            att2 = srv.call_tool("vault_overview", {"mode": "attention"})["structuredContent"]
            self.assertTrue(att2["server"]["webRunning"])
            self.assertEqual(att2["server"]["webPort"], web["structuredContent"]["port"])
            self.assertEqual(att2["server"]["webUrl"], web["structuredContent"]["origin"] + "/")
        finally:
            srv.close()

    def test_batch_read_lines_and_arrivals_original_path(self):
        dir_rec = storage.read_record(storage.create(self.root, "direction", "Ops", "Operations"))
        note_a = storage.create(self.root, "note", "Alpha", "Line A1\nLine A2")
        note_b = storage.create(self.root, "note", "Beta", "Line B1\nLine B2")
        rel_a = note_a.relative_to(self.root).as_posix()
        rel_b = note_b.relative_to(self.root).as_posix()

        # Capture + process one inbox note so Sources/Originals and Sources/Arrivals both exist.
        srv = mcp_server.SecondBrainMCPServer(self.root, lang="ru")
        try:
            captured = srv.call_tool(
                "inbox_manage",
                {"action": "capture_text", "title": "sync-note", "text": "Meeting sync\nDecision made."},
            )["structuredContent"]
            person = srv.call_tool("people_manage", {"action": "create", "kind": "person", "name": "Alice"})["structuredContent"]
            inbox_path = captured["path"]
            preview = srv.call_tool("inbox_manage", {"action": "read", "path": inbox_path})["structuredContent"]
            proc_res = srv.call_tool(
                "inbox_manage",
                {
                    "action": "process",
                    "path": inbox_path,
                    "revision": preview["revision"],
                    "person": {"id": person["id"]},
                    "facts": [
                        {
                            "kind": "role",
                            "visibility": "shared",
                            "direction": dir_rec["id"],
                            "line": 1,
                            "text": "Meeting sync",
                        }
                    ],
                },
            )
            self.assertFalse(proc_res["isError"], proc_res)

            arrivals_days = srv.call_tool("vault_overview", {"mode": "arrivals"})["structuredContent"]
            day = arrivals_days["items"][0]["day"]
            arrivals = srv.call_tool("vault_overview", {"mode": "arrivals", "day": day})["structuredContent"]
            entry = arrivals["items"][0]
            self.assertTrue(entry.get("receivedAt"))
            self.assertTrue(entry["originalPath"].startswith("Sources/Originals/"))
            self.assertEqual(entry["originalPath"], entry["path"])

            # Batch read succeeds on valid files and isolates disallowed Sources/Arrivals with a clear hint.
            res = srv.call_tool(
                "read_lines",
                {
                    "items": [
                        {"path": rel_a, "start": 1, "end": 5},
                        {"path": entry["originalPath"], "start": 1, "end": 2},
                        {"path": entry["dateSource"], "start": 1, "end": 5},
                    ]
                },
            )
            self.assertFalse(res["isError"], res)
            batch_data = res["structuredContent"]
            self.assertEqual(batch_data["total"], 3)
            self.assertEqual(batch_data["errors"], 1)
            self.assertIn("Alpha", batch_data["items"][0]["text"])
            self.assertIn("Meeting sync", batch_data["items"][1]["text"])
            self.assertIn("Sources/Originals/", batch_data["items"][2]["error"])

            # Validation guards: mixing single + batch, >15 items, and >600 line budget.
            self.assertTrue(srv.call_tool("read_lines", {"path": rel_a, "start": 1, "end": 1, "items": [{"path": rel_b, "start": 1, "end": 1}]})["isError"])
            self.assertTrue(srv.call_tool("read_lines", {"items": [{"path": rel_a, "start": 1, "end": 1}] * 16})["isError"])
            self.assertTrue(srv.call_tool("read_lines", {"items": [{"path": rel_a, "start": 1, "end": 200}] * 3 + [{"path": rel_b, "start": 1, "end": 1}]})["isError"])
        finally:
            srv.close()

    def test_mcp_resources_and_prompts_stdio_roundtrip(self):
        dir_rec = storage.read_record(storage.create(self.root, "direction", "Product", "Product dir"))
        note_path = storage.create(self.root, "note", "Design Doc", "Architecture details.\nSecond line.", direction=dir_rec["id"])
        note_rec = storage.read_record(note_path)
        note_rel = note_path.relative_to(self.root).as_posix()
        plan = planning.Planning(self.root).create_plan("Q4 Plan", request_id="res-plan-1")
        setup_srv = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        try:
            obj_res = setup_srv.call_tool(
                "okr_manage",
                {"action": "create_objective", "plan_id": plan["id"], "title": "Ship MCP v2", "direction": dir_rec["id"], "request_id": "res-obj-1"},
            )
            self.assertFalse(obj_res["isError"], obj_res)
            obj = obj_res["structuredContent"]
            kr_res = setup_srv.call_tool(
                "okr_manage",
                {"action": "create_kr", "objective_id": obj["id"], "title": "100% MCP resources covered", "request_id": "res-kr-1"},
            )
            self.assertFalse(kr_res["isError"], kr_res)
            kr = kr_res["structuredContent"]
            person = setup_srv.call_tool("people_manage", {"action": "create", "kind": "person", "name": "Bob"})["structuredContent"]
            captured = setup_srv.call_tool(
                "inbox_manage",
                {"action": "capture_text", "title": "bob-note", "text": "Bob leads QA.\nPrivate coaching note."},
            )["structuredContent"]
            preview = setup_srv.call_tool("inbox_manage", {"action": "read", "path": captured["path"]})["structuredContent"]
            proc_res = setup_srv.call_tool(
                "inbox_manage",
                {
                    "action": "process",
                    "path": captured["path"],
                    "revision": preview["revision"],
                    "person": {"id": person["id"]},
                    "facts": [
                        {
                            "kind": "role",
                            "visibility": "shared",
                            "direction": dir_rec["id"],
                            "line": 1,
                            "text": "Bob leads QA.",
                        },
                        {
                            "kind": "observation",
                            "visibility": "personal",
                            "direction": dir_rec["id"],
                            "line": 2,
                            "text": "Private coaching note.",
                        },
                    ],
                },
            )
            self.assertFalse(proc_res["isError"], proc_res)
            setup_srv.call_tool("inbox_manage", {"action": "capture_text", "title": "pending-item", "text": "Pending inbox item"})
        finally:
            setup_srv.close()

        proc = subprocess.Popen(
            [sys.executable, "-m", "second_brain.mcp_server", "--vault", str(self.root), "--lang", "en"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            init = _rpc(proc, 1, "initialize", {"protocolVersion": "2025-03-26"})
            self.assertIn("resources", init["result"]["capabilities"])
            self.assertIn("prompts", init["result"]["capabilities"])
            _notify(proc, "notifications/initialized")

            res_list = _rpc(proc, 2, "resources/list")["result"]["resources"]
            uris = [r["uri"] for r in res_list]
            self.assertEqual(uris, ["vault://overview", "vault://attention", "vault://owner", "vault://inbox/new"])

            tpl_list = _rpc(proc, 3, "resources/templates/list")["result"]["resourceTemplates"]
            tpl_uris = [t["uriTemplate"] for t in tpl_list]
            self.assertIn("vault://record/{id}", tpl_uris)
            self.assertIn("vault://person/{id}", tpl_uris)
            self.assertIn("vault://plan/{id}", tpl_uris)
            self.assertIn("vault://okr/{id}", tpl_uris)
            self.assertIn("vault://file/{path}", tpl_uris)

            # Read static + dynamic resources.
            att = json.loads(_rpc(proc, 4, "resources/read", {"uri": "vault://attention"})["result"]["contents"][0]["text"])
            self.assertEqual(att["inboxNew"], 1)
            self.assertEqual(att["server"]["name"], "second-brain")

            ov = json.loads(_rpc(proc, 5, "resources/read", {"uri": "vault://overview"})["result"]["contents"][0]["text"])
            self.assertIn("counts", ov)

            owner = json.loads(_rpc(proc, 6, "resources/read", {"uri": "vault://owner"})["result"]["contents"][0]["text"])
            self.assertIn("owner", owner)

            inbox_new = json.loads(_rpc(proc, 7, "resources/read", {"uri": "vault://inbox/new"})["result"]["contents"][0]["text"])
            self.assertEqual(inbox_new["total"], 1)

            rec = json.loads(_rpc(proc, 8, "resources/read", {"uri": f"vault://record/{note_rec['id']}"})["result"]["contents"][0]["text"])
            self.assertEqual(rec["id"], note_rec["id"])

            # Person resource MUST exclude personal observations!
            p_text = _rpc(proc, 9, "resources/read", {"uri": f"vault://person/{person['id']}"})["result"]["contents"][0]["text"]
            self.assertIn("Bob leads QA.", p_text)
            self.assertNotIn("Private coaching note.", p_text)

            pl = json.loads(_rpc(proc, 10, "resources/read", {"uri": f"vault://plan/{plan['id']}"})["result"]["contents"][0]["text"])
            self.assertEqual(pl["id"], plan["id"])

            ok_node = json.loads(_rpc(proc, 11, "resources/read", {"uri": f"vault://okr/{kr['id']}"})["result"]["contents"][0]["text"])
            self.assertEqual(ok_node["id"], kr["id"])
            ok_board = json.loads(_rpc(proc, 12, "resources/read", {"uri": f"vault://okr/{plan['id']}"})["result"]["contents"][0]["text"])
            self.assertEqual(ok_board["plan"]["id"], plan["id"])

            file_res = _rpc(proc, 13, "resources/read", {"uri": f"vault://file/{note_rel}?start=1&end=20"})["result"]["contents"][0]
            self.assertEqual(file_res["mimeType"], "text/markdown")
            self.assertIn("Architecture details.", file_res["text"])

            # Security & missing resource checks.
            missing = _rpc(proc, 14, "resources/read", {"uri": "vault://record/does-not-exist"})
            self.assertEqual(missing["error"]["code"], -32002)
            blocked_state = _rpc(proc, 15, "resources/read", {"uri": "vault://file/Settings/State/secret.json"})
            self.assertEqual(blocked_state["error"]["code"], -32602)
            blocked_person = _rpc(proc, 16, "resources/read", {"uri": f"vault://file/{person['path']}"})
            self.assertEqual(blocked_person["error"]["code"], -32602)

            # Prompts list & get.
            prompts = _rpc(proc, 17, "prompts/list")["result"]["prompts"]
            self.assertEqual(
                [p["name"] for p in prompts],
                ["morning-brief", "triage-inbox", "weekly-review", "prepare-report", "project-status", "check-vault"],
            )
            mb = _rpc(proc, 18, "prompts/get", {"name": "morning-brief", "arguments": {"direction": "Product"}})["result"]
            self.assertEqual(mb["messages"][0]["role"], "user")
            self.assertIn("vault_overview(mode='attention')", mb["messages"][0]["content"]["text"])
            self.assertIn("Product", mb["messages"][0]["content"]["text"])

            pr = _rpc(proc, 19, "prompts/get", {"name": "prepare-report", "arguments": {"series_or_topic": "Weekly Digest"}})["result"]
            self.assertIn("Weekly Digest", pr["messages"][0]["content"]["text"])

            missing_arg = _rpc(proc, 20, "prompts/get", {"name": "project-status", "arguments": {}})
            self.assertEqual(missing_arg["error"]["code"], -32602)
            unknown_prompt = _rpc(proc, 21, "prompts/get", {"name": "no-such-prompt"})
            self.assertEqual(unknown_prompt["error"]["code"], -32602)

            proc.stdin.close()
            self.assertEqual(proc.wait(timeout=10), 0)
            self.assertEqual(proc.stderr.read(), "")
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            proc.stdout.close()
            proc.stderr.close()

    def test_card_quote_must_match_the_relocated_line_not_nearby_context(self) -> None:
        from second_brain.core.citations import line_ref

        cited, neighbor = "Review approved for Thursday.", "Launch on Friday."
        path = storage.create(self.root, "note", "Review", cited + "\n" + neighbor)
        record = storage.read_record(path)
        raw = path.read_text(encoding="utf-8")
        line = raw.splitlines().index(cited) + 1
        path.write_text(raw.replace(cited, "Added context\n" + cited), encoding="utf-8")
        card = {"id": record["id"], "line": line, "ref": line_ref(cited)}
        with closing(mcp_server.SecondBrainMCPServer(self.root, lang="en")) as server:
            data = server.call_tool("vault_inspect", {
                "action": "verify_citations",
                "citations": [{**card, "quote": value} for value in ("approved   for", neighbor, " ")],
            })["structuredContent"]
        self.assertEqual((data["verified"], data["failed"]), (1, 2))
        self.assertEqual([item["quoteMatched"] for item in data["items"]], [True, False, False])
        self.assertEqual(data["items"][0]["start"], line + 1)

    def test_vault_check_init_and_verify_citations(self) -> None:
        # 1. vault_check(action="init") initializes an empty folder without CLI.
        empty_vault = Path(self._tmp.name).resolve() / "EmptyVault"
        empty_vault.mkdir()
        init_srv = mcp_server.SecondBrainMCPServer(empty_vault, lang="ru")
        try:
            res = init_srv.call_tool("vault_check", {"action": "init", "language": "en"})
            self.assertFalse(res["isError"], res)
            payload = res["structuredContent"]
            self.assertTrue(payload["initialized"])
            self.assertEqual(payload["language"], "en")
            self.assertTrue((empty_vault / "Directions").is_dir())
            self.assertTrue((empty_vault / "Home.md").is_file())
        finally:
            init_srv.close()

        # 1b. vault_check(action="init", with_skills=True) installs bundled skills in one step,
        # and read-only tools work cleanly while rejecting mutating flags/actions.
        with_skills_vault = Path(self._tmp.name).resolve() / "SkillsVault"
        sk_srv = mcp_server.SecondBrainMCPServer(with_skills_vault, lang="en")
        try:
            init_res = sk_srv.call_tool("vault_check", {"action": "init", "language": "en", "with_skills": True})
            self.assertFalse(init_res["isError"], init_res)
            self.assertEqual(init_res["structuredContent"]["skills"]["skillsCount"], 18)
            self.assertTrue((with_skills_vault / ".agents/skills/brain-start/SKILL.md").is_file())
            self.assertTrue((with_skills_vault / ".agents/skills/brain-environment/SKILL.md").is_file())
            self.assertTrue((with_skills_vault / ".agents/second-brain-manifest.json").is_file())
            self.assertTrue((with_skills_vault / "AGENTS.md").is_file())
            self.assertTrue((with_skills_vault / "CLAUDE.md").is_file())
            # Repeat install_skills is idempotent (0 filesChanged).
            repeat = sk_srv.call_tool("vault_check", {"action": "install_skills"})
            self.assertFalse(repeat["isError"], repeat)
            self.assertEqual(repeat["structuredContent"]["filesChanged"], 0)
            # Read-only tools succeed for reads and reject writes.
            self.assertFalse(sk_srv.call_tool("inbox_read", {"action": "new"})["isError"])
            self.assertTrue(sk_srv.call_tool("inbox_read", {"action": "capture_text", "text": "x"})["isError"])
            self.assertFalse(sk_srv.call_tool("people_read", {"action": "owner_context"})["isError"])
            self.assertTrue(sk_srv.call_tool("people_read", {"action": "owner_context", "owner": "x", "revision": "r"})["isError"])
            self.assertFalse(sk_srv.call_tool("plan_read", {"action": "list"})["isError"])
            self.assertTrue(sk_srv.call_tool("plan_read", {"action": "task_scenario", "id": "x", "revision": "r"})["isError"])
            self.assertFalse(sk_srv.call_tool("okr_read", {"action": "list"})["isError"])
            self.assertTrue(sk_srv.call_tool("okr_read", {"action": "create_kr"})["isError"])
            self.assertFalse(sk_srv.call_tool("report_read", {"action": "templates"})["isError"])
            self.assertTrue(sk_srv.call_tool("report_read", {"action": "templates", "body": "x"})["isError"])
            self.assertFalse(sk_srv.call_tool("vault_inspect", {"action": "check"})["isError"])
            self.assertTrue(sk_srv.call_tool("vault_inspect", {"action": "check", "snapshot": "new"})["isError"])
        finally:
            sk_srv.close()

        # 2. vault_check(action="verify_citations") verifies both path+line+quote and id+line+ref citations.
        dir_rec = storage.read_record(storage.create(self.root, "direction", "Platform", "Core platform"))
        note_path = storage.create(
            self.root,
            "note",
            "SLA Policy",
            "Latency target is under 120ms.\nFailover completes in 30 seconds.",
            direction=dir_rec["id"],
        )
        note_rec = storage.read_record(note_path)
        note_rel = note_path.relative_to(self.root).as_posix()
        lines = note_path.read_text(encoding="utf-8").splitlines()
        latency_line = next(i for i, text in enumerate(lines, 1) if "120ms" in text)
        failover_line = next(i for i, text in enumerate(lines, 1) if "30 seconds" in text)

        from second_brain.core.citations import line_ref
        valid_ref = line_ref(lines[latency_line - 1])
        stale_ref = "0" * 64

        srv = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        try:
            person = srv.call_tool("people_manage", {"action": "create", "kind": "person", "name": "Cara"})["structuredContent"]
            verify = srv.call_tool(
                "vault_check",
                {
                    "action": "verify_citations",
                    "citations": [
                        {"path": note_rel, "line": latency_line, "quote": "under 120ms"},
                        {"path": note_rel, "line": failover_line, "quote": "wrong quote text"},
                        {"id": note_rec["id"], "line": latency_line, "ref": valid_ref},
                        {"id": note_rec["id"], "line": latency_line, "ref": stale_ref},
                        {"path": person["path"], "line": 1, "quote": "Cara"},
                    ],
                },
            )
            self.assertFalse(verify["isError"], verify)
            data = verify["structuredContent"]
            self.assertEqual(data["total"], 5)
            self.assertEqual(data["verified"], 2)
            self.assertEqual(data["failed"], 3)
            self.assertFalse(data["allVerified"])

            # Item 0: path + line + matching quote
            self.assertTrue(data["items"][0]["available"])
            self.assertTrue(data["items"][0]["quoteMatched"])
            # Item 1: path + line + mismatched quote
            self.assertFalse(data["items"][1]["available"])
            self.assertFalse(data["items"][1]["quoteMatched"])
            # Item 2: card id + line + valid SHA-256 line ref
            self.assertTrue(data["items"][2]["available"])
            self.assertEqual(data["items"][2]["id"], note_rec["id"])
            self.assertTrue(data["items"][2]["lines"])
            # Item 3: card id + stale ref fails gracefully
            self.assertFalse(data["items"][3]["available"])
            self.assertIn("error", data["items"][3])
            # Item 4: unconfirmed People card header line blocked by privacy boundary
            self.assertFalse(data["items"][4]["available"])

            # Clean all-verified check
            ok_only = srv.call_tool(
                "vault_check",
                {
                    "action": "verify_citations",
                    "citations": [
                        {"path": note_rel, "line": latency_line, "quote": "under 120ms"},
                        {"id": note_rec["id"], "line": latency_line, "ref": valid_ref},
                    ],
                },
            )["structuredContent"]
            self.assertTrue(ok_only["allVerified"])
            self.assertEqual(ok_only["verified"], 2)
            self.assertEqual(ok_only["failed"], 0)

            # Reject empty or >20 citations
            self.assertTrue(srv.call_tool("vault_check", {"action": "verify_citations", "citations": []})["isError"])
            self.assertTrue(
                srv.call_tool(
                    "vault_check",
                    {"action": "verify_citations", "citations": [{"path": note_rel, "line": 1}] * 21},
                )["isError"]
            )
        finally:
            srv.close()

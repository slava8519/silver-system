"""Client-facing preference operations on temporary synthetic vaults only."""

from __future__ import annotations

import json
import subprocess
import sys
from types import SimpleNamespace
import uuid

from second_brain.core import storage
from second_brain.interfaces.cli import runner
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.personalization import api

if __package__:
    from .mcp_server_fixture import MCPServerFixture
    from .personalization_fixture import assert_case, cases
else:
    from mcp_server_fixture import MCPServerFixture
    from personalization_fixture import assert_case, cases


READ = "personalization_read"
WRITE = "personalization_manage"


class PersonalizationProtocol(MCPServerFixture):
    def setUp(self) -> None:
        super().setUp()
        self.server = SecondBrainMCPServer(self.root)
        self.addCleanup(self.server.close)
        self.call = self._call_helper(self.server)

    def owner(self, action: str, **kwargs: object) -> dict:
        payload = dict(action=action, **kwargs)
        preview = api.owner_preview(self.root, payload)
        return api.owner_apply(self.root, payload, preview["revision"])

    def cli(self, *args: str, status: int = 0) -> dict:
        result = subprocess.run(
            [sys.executable, "-m", "second_brain", "--vault", str(self.root), "personalization", *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15, encoding="utf-8",
        )
        self.assertEqual(result.returncode, status, result.stderr)
        return json.loads(result.stdout)

    def test_all_reference_cases_through_mcp_and_standalone_parser(self) -> None:
        parser = runner.command_line()
        names = set()
        for name, payload, expected in cases(self.root):
            names.add(name)
            with self.subTest(case=name):
                result = self.call(READ, payload)
                assert_case(self, result, expected)
                args = ["--vault", str(self.root), "personalization", "resolve"]
                for field in ("operation", "audience", "direction_id", "project_id"):
                    if field in payload:
                        args.extend(("--" + field.replace("_", "-"), payload[field]))
                for key in payload.get("override_keys", []):
                    args.extend(("--override-key", key))
                self.assertEqual(runner.run(parser.parse_args(args)), result)
        self.assertEqual(len(names), 36)

    def test_owner_only_transitions_and_untrusted_fields_are_unavailable(self) -> None:
        self.owner("configure", enabled=True, proposals=True, learning=True)
        query = {"action": "resolve", "operation": "ask", "audience": "owner"}
        rule = {"scope": "vault", "key": "answer.detail", "value": "brief"}
        preview = self.call(READ, dict(query, action="preview", **rule))
        submission = dict(query, **rule, revision=preview["revision"], request_id=str(uuid.uuid4()))
        before = api.owner_view(self.root)
        for action in ("list", "configure", "save", "accept", "reject", "signal", "pause", "forget", "revoke"):
            for name in (READ, WRITE):
                with self.subTest(action=action, tool=name):
                    self.call(name, dict(submission, action=action), expect_error=True)
        for field in ("root", "now", "as_of", "owner_confirmed", "channel", "status", "available_tools", "verified"):
            with self.subTest(field=field):
                self.call(READ, {**query, field: True}, expect_error=True)
                self.call(WRITE, {**submission, "action": "propose", field: True}, expect_error=True)
        self.call(READ, dict(submission, action="propose"), expect_error=True)
        self.call(WRITE, dict(submission, action="preview"), expect_error=True)
        self.call(WRITE, dict(submission, action="propose", request_id="not-uuid"), expect_error=True)
        self.assertEqual(api.owner_view(self.root), before)
        self.assertTrue(self.call("open_web", {"view": "personalization"})["url"].endswith("#personalization"))

    def test_first_read_cross_client_proposal_decision_and_forget(self) -> None:
        query = ("resolve", "--audience", "owner", "--operation", "ask")
        self.assertEqual(self.cli(*query)["status"], "disabled")
        self.assertFalse((self.root / "Settings/State/preferences").exists())
        self.owner("configure", enabled=True, proposals=True, learning=False)
        rule = dict(operation="ask", audience="owner", scope="vault", key="answer.detail", value="detailed")
        args = [v for k, val in rule.items() for v in ("--" + k, val)]
        preview = self.cli("preview", *args)
        self.assertEqual(preview, self.call(READ, dict(action="preview", **rule)))
        request_id = str(uuid.uuid4())
        saved = self.cli("propose", *args, "--request-id", request_id, "--revision", preview["revision"])
        self.assertEqual(saved["status"], "proposed")
        receipt = self.call(READ, {"action": "receipt", "request_id": request_id})
        self.assertEqual(receipt["id"], saved["id"])
        self.assertEqual(receipt["revision"], saved["revision"])
        self.assertNotIn(rule["value"], str(receipt))
        self.assertEqual(self.cli(*query)["selected"], [])
        self.owner("accept", id=saved["id"])
        value = self.cli(*query)
        self.assertEqual(value["selected"][0]["value"], rule["value"])
        self.assertEqual(self.call(READ, dict(action="resolve", operation="ask", audience="owner")), value)
        self.assertEqual(self.cli(*query, "--override-key", rule["key"])["status"], "none")
        self.assertEqual(self.cli(*query, "--without-personalization")["status"], "disabled")
        self.owner("forget", id=saved["id"])
        self.assertEqual(self.cli("receipt", "--request-id", request_id)["status"], "gone")
        self.assertEqual(self.cli(*query)["selected"], [])
        self.assertEqual(self.cli("check"), {"status": "ok", "issues": []})
        (self.root / "Settings/State/preferences/control.json").write_text("broken", encoding="utf-8")
        self.assertEqual(self.cli("check", status=1)["status"], "needs_review")

    def test_workflow_and_terminology_lookup_only_use_the_named_scope(self) -> None:
        directions = [storage.read_record(storage.create(self.root, "direction", name))["id"]
                      for name in ("Работа", "Парфюмерия")]
        self.owner("configure", enabled=True, proposals=False, learning=False)
        steps = ["scope", "arrivals", "search", "sources", "review"]
        for direction, meaning in zip(directions, ("Проверка сборки", "Образец аромата")):
            target = dict(scope="direction", scope_id=direction)
            self.owner("save", operation="glossary", key="glossary.term", term="Проба", value=meaning, **target)
            self.owner("save", operation="workflow", key="workflow.steps", steps=steps, value="После отпуска", **target)
            query = dict(action="resolve", audience="owner", direction_id=direction)
            args = ("resolve", "--audience", "owner", "--direction-id", direction, "--operation")
            entry = self.call(READ, dict(query, operation="glossary", term="проба"))
            self.assertEqual(entry["selected"][0]["value"], meaning)
            self.assertEqual(entry, self.cli(*args, "glossary", "--term", "проба"))
            workflow = self.call(READ, dict(query, operation="workflow", name="После отпуска"))
            self.assertEqual(workflow["selected"][0]["steps"], steps)
            self.assertEqual(workflow, self.cli(*args, "workflow", "--name", "После отпуска"))
            cli_mapped = self.cli(*args, "workflow", "--name", "После отпуска", "--cli-tools")
            self.assertEqual(
                [c["tool"] for c in cli_mapped["selected"][0]["checks"]],
                ["show", "overview", "search", "read", None],
            )
            self.assertFalse(self.call(READ, dict(query, operation="ask"))["selected"])

    def test_restricted_child_does_not_advertise_preferences_or_accept_calls(self) -> None:
        self.server.binding = SimpleNamespace(restricted=True)

        def rpc(method: str, **params: object) -> dict:
            data = dict(id=1, jsonrpc="2.0", method=method, params=params)
            return self.server.handle_message(json.dumps(data))

        self.assertNotIn("instructions", rpc("initialize")["result"])
        self.assertEqual([t["name"] for t in rpc("tools/list")["result"]["tools"]], ["record_get"])
        for name in (READ, WRITE):
            failure = rpc("tools/call", name=name, arguments={"action": "resolve"})
            self.assertEqual(failure["error"]["code"], -32601)
            self.assertNotIn("personalization", str(failure))
            self.assertEqual(self.call(name, {}, expect_error=True), "Method not found")

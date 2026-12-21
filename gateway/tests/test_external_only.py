"""Old snapshots and aliased Second Brain endpoints cannot restore the local route."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import AsyncMock, patch

from second_brain.gateway import api
from second_brain_gateway import wire
from second_brain_gateway.bundle import Bundle, installed, pin, write_new
from second_brain_gateway.cli import changes, execute, parser
from second_brain_gateway.defaults import TEXT_V1_DEFAULT_CATEGORIES, VERSION_V2
from second_brain_gateway.policy import Profile, digest
from second_brain_gateway.runtime import Runtime
from test_binding import profile

Json = dict[str, Any]
ROOT = Path(__file__).resolve().parents[2]


def alias(*, target: str = "record_get", source: str = "notes", context: bool = True) -> Json:
    values = {"id": ["fixture"]}
    if context:
        values["source_key"] = ["metrics"]
    rule = {"description": "Review one item", "target": target, "cost": 1, "values": values}
    name = source + "__lookup"
    config = {"profile": "sample", "groups": {"g": {"concurrency": 1, "perMinute": 2, "unitsPerMinute": 2}},
              "sources": {source: {"server": {"url": "https://example.test/mcp"}, "tools": {"lookup": rule},
                                   "group": "g"}}, "environments": {"demo": [name]}}
    schema = {"type": "object", "properties": {field: {"type": "string"} for field in values}}
    return {"config": config, "catalog": {name: {"name": target, "inputSchema": schema}}}


class ExternalOnlyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.vault, self.home = base / "vault", base / "private"
        self.vault.mkdir()
        self.home.mkdir(mode=0o700)

    def test_removed_local_commands_and_launch_flags_are_rejected(self) -> None:
        for args in (["doctor"], ["prepare"], ["serve", "--environment", "daily", "--revision", "0" * 64,
                                               "--vault", str(self.vault)]):
            with self.subTest(args=args), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parser().parse_args(args)

    def test_package_never_loads_the_vault_mcp_contract(self) -> None:
        code = ("import sys; import second_brain_gateway.cli; "
                "assert not any(k.startswith(('second_brain.interfaces.mcp', 'second_brain.mcp_server')) "
                "for k in sys.modules)")
        subprocess.run([sys.executable, "-s", "-c", code], check=True, timeout=15,
                       env={**os.environ, "PYTHONSAFEPATH": "1",
                            "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "gateway")])})

    async def test_old_local_and_mixed_locks_rejected_even_when_marked_active(self) -> None:
        change = self.home / "changes.json"
        entries = [
            {"version": 2, "local": {"pair": ["sample", "logs"]}, "external": external}
            for external in (None, profile("prior").data)
        ] + [alias(), alias(source="second-brain", context=False), alias(target="mcp__second-brain__read_lines")]
        for data in entries:
            revision = digest(data)
            lock = self.home / (revision + ".json")
            write_new(lock, data)
            with self.subTest(revision=revision), patch.object(api, "active_revision", return_value=revision), \
                    patch.object(wire, "serve") as serve, patch.object(wire, "discover") as discover:
                opts = ["--home", str(self.home), "--revision", revision]
                with self.assertRaises(ValueError):
                    await execute(parser().parse_args(["activate", "--vault", str(self.vault), "--lock", str(lock), *opts]))
                for mode in ("sample", "daily", "investigation", "demo"):
                    for action in (["client", "--out", str(change)], ["serve"]):
                        with self.assertRaises(ValueError):
                            await execute(parser().parse_args([*action, *opts, "--environment", mode]))
                self.assertFalse(change.exists())
                serve.assert_not_awaited()
                discover.assert_not_awaited()

    async def test_native_launch_and_aliases_denied_before_discovery(self) -> None:
        for command, args in (
            ("/tools/second-brain-mcp", []), ("/tools/second-brain", ["mcp"]),
            (sys.executable, ["-I", "-m", "second_brain.mcp_server"]),
            (sys.executable, ["-m", "second_brain", "mcp"]),
            (sys.executable, ["-Imsecond_brain.mcp_server"]),
            (sys.executable, ["-m", "second_brain_gateway", "serve"]),
            (sys.executable, ["/tools/second_brain/mcp_server.py"]),
            ("/opt/bin/uv", ["run", "/bin/second-brain-mcp"]),
        ):
            data = alias(context=False)
            data["config"]["sources"]["notes"]["server"] = {"command": command, "args": args, "cwd": "/tmp"}
            with self.subTest(args=args), patch.object(wire, "discover") as discover:
                with self.assertRaisesRegex(ValueError, "local_source"):
                    await pin(data["config"])
                with self.assertRaisesRegex(ValueError, "local_source"):
                    Bundle(data)
                discover.assert_not_awaited()

    def test_other_services_may_have_generic_names_and_private_env_references(self) -> None:
        data = alias(context=False)
        extra = alias(source="git", target="read_lines", context=False)
        for obj, secret in ((data, "ITEMS_TOKEN"), (extra, "CODE_TOKEN")):
            source, = obj["config"]["sources"].values()
            source["server"]["bearerEnv"] = secret
        data["config"]["sources"].update(extra["config"]["sources"])
        data["config"]["environments"]["repo"] = ["git__lookup"]
        data["catalog"].update(extra["catalog"])
        snapshot = Bundle(data)
        for mode, name, token in (("demo", "notes__lookup", "ITEMS_TOKEN"), ("repo", "git__lookup", "CODE_TOKEN")):
            self.assertEqual([x["name"] for x in snapshot.exposed(mode)], [name])
            entry, = changes(self.home, snapshot, mode, False)["changes"]
            self.assertEqual(entry["env_vars"], [token])
            self.assertNotIn("--vault", entry["args"])

    def test_rollback_restores_only_previous_external_permissions(self) -> None:
        prior, new = profile("one"), profile("two")
        prior.install(self.home, self.vault, "")
        state = api.status(self.home, self.vault)
        api.pause(self.home, self.vault, "logs", True, state["revision"])
        new.install(self.home, self.vault, prior.revision)
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            installed(self.home, prior.revision)
        prior.install(self.home, self.vault, new.revision)
        self.assertEqual(installed(self.home, prior.revision).exposed("sample"), prior.exposed("sample"))
        self.assertTrue(api.status(self.home, self.vault)["sources"][0]["paused"])
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            installed(self.home, new.revision)

    async def test_builder_schema_isolation_union_check_route_and_zero_calls(self) -> None:
        redact_text = {
            "ruleset": "text-v1",
            "categories": list(TEXT_V1_DEFAULT_CATEGORIES),
            "nationalIdProfiles": ["ru_snils", "ru_inn"],
            "maxDepth": 32,
            "maxDecodedBytes": 524288,
        }
        builder_rule = {
            "kind": "logs",
            "queryMode": "builder",
            "target": "query_loki_logs",
            "description": "Builder logs",
            "cost": 5,
            "responseFormat": "json",
            "redactText": redact_text,
            "values": {"datasourceUid": ["shop-loki"]},
            "window": {"start": "startRfc3339", "end": "endRfc3339", "seconds": 300},
            "rows": {"field": "limit", "maximum": 25},
            "queryField": "logql",
            "queryBuilder": {
                "engine": "logql",
                "version": "logql-builder-v1",
                "format": "json",
                "fixedLabels": {"environment": "shop-lab", "run_id": "demo-one"},
                "allowedServices": ["master-api"],
                "allowedFilters": {"operation": ["POST /orders"]},
                "requiredFilters": ["operation"],
            },
        }
        upstream_schema = {
            "type": "object",
            "required": ["datasourceUid", "startRfc3339", "endRfc3339", "limit", "logql"],
            "properties": {
                "datasourceUid": {"type": "string"},
                "startRfc3339": {"type": "string"},
                "endRfc3339": {"type": "string"},
                "limit": {"type": "integer", "maximum": 10},
                "logql": {"type": "string"},
            },
            "additionalProperties": False,
        }
        data = {
            "config": {
                "policyVersion": VERSION_V2,
                "profile": "ext-v2",
                "groups": {"obs": {"concurrency": 2, "perMinute": 30, "unitsPerMinute": 90}},
                "sources": {"logs": {"group": "obs", "server": {"url": "https://logs.example.test/mcp"},
                                     "tools": {"orders": builder_rule}}},
                "environments": {"delivery": ["logs__orders"]},
            },
            "catalog": {"logs__orders": {"name": "query_loki_logs", "inputSchema": upstream_schema}},
        }
        snapshot = Bundle(data)
        exposed, = snapshot.exposed("delivery")
        self.assertNotIn("logql", exposed["inputSchema"]["properties"])
        self.assertIn("service", exposed["inputSchema"]["properties"])
        self.assertIn("filters", exposed["inputSchema"]["properties"])

        # check_route inspects union of input_schema and upstream_schema (e.g. queryField="source_key")
        local_smuggle = json.loads(json.dumps(data))
        local_smuggle["config"]["sources"]["logs"]["tools"]["orders"]["target"] = "record_get"
        local_smuggle["config"]["sources"]["logs"]["tools"]["orders"]["queryField"] = "source_key"
        with self.assertRaisesRegex(ValueError, "local_source"):
            Profile.model_validate(local_smuggle["config"])

        # Catalog upstream_schema mismatches fail at Bundle init or prepare_call with 0 wire calls
        missing_logql = json.loads(json.dumps(data))
        del missing_logql["catalog"]["logs__orders"]["inputSchema"]["properties"]["logql"]
        with self.assertRaisesRegex(ValueError, "unknown_field"):
            Bundle(missing_logql)

        extra_req = json.loads(json.dumps(data))
        extra_req["catalog"]["logs__orders"]["inputSchema"]["required"].append("hidden_req")
        with self.assertRaisesRegex(ValueError, "missing_required"):
            Bundle(extra_req)

        snapshot.install(self.home, self.vault, "")
        rt = Runtime(self.home, snapshot, "delivery")
        with patch("second_brain_gateway.wire.call", new_callable=AsyncMock) as call:
            # limit=15 passes rule.rows(25) but violates upstream catalog maximum(10) -> schema, 0 calls
            res = await rt.invoke(
                "logs__orders",
                {
                    "datasourceUid": "shop-loki",
                    "startRfc3339": "2026-01-01T10:00:00Z",
                    "endRfc3339": "2026-01-01T10:02:00Z",
                    "limit": 15,
                    "service": "master-api",
                    "filters": {"operation": "POST /orders"},
                },
            )
            self.assertIn("gateway/schema.", str(res))
            bad_prep = await rt.invoke(
                "logs__orders",
                {
                    "datasourceUid": "shop-loki",
                    "startRfc3339": "2026-01-01T10:00:00Z",
                    "endRfc3339": "2026-01-01T10:02:00Z",
                    "limit": 5,
                    "service": "other",
                    "filters": {"operation": "POST /orders"},
                },
            )
            self.assertIn("gateway/scope.", str(bad_prep))
            call.assert_not_awaited()

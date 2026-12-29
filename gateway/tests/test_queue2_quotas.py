"""Queue 2 tests for R3.4 sessionUnits, environmentSessionUnits, --session-units, and Runtime budget."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from second_brain.gateway import api
from second_brain_gateway.bundle import Bundle
from second_brain_gateway.cli import parser
from second_brain_gateway.client_plan import build_client_plan
from second_brain_gateway.defaults import TEXT_V1_DEFAULT_CATEGORIES, VERSION, VERSION_V2
from second_brain_gateway.draft import draft
from second_brain_gateway.policy import Profile
from second_brain_gateway.runtime import Runtime


def _spec_v2(*, session_units: int | None = 20, env_units: dict[str, int] | None = None) -> dict:
    spec: dict = {
        "preset": VERSION_V2,
        "profile": "quotas",
        "groups": {"obs": "observability"},
        "sources": {
            "src": {
                "group": "obs",
                "server": {"url": "https://api.example.test/mcp"},
                "tools": {
                    "cheap": {"kind": "records", "description": "c", "scopeFields": ["team"], "values": {"team": ["a"]}},
                    "logs": {
                        "kind": "logs", "description": "l", "values": {"ds": ["loki"]},
                        "query": {"field": "q", "templates": ['{service="a"}']},
                        "window": {"start": "s", "end": "e"}, "rowsField": "limit",
                    },
                },
            },
        },
        "environments": {"env-a": ["src__cheap"], "env-b": ["src__cheap", "src__logs"]},
    }
    if session_units is not None:
        spec["sessionUnits"] = session_units
    if env_units is not None:
        spec["environmentSessionUnits"] = env_units
    return spec


def _manual_bundle(*, session_units: int | None = None, env_units: dict[str, int] | None = None) -> Bundle:
    redact_text = {
        "ruleset": "text-v1", "categories": list(TEXT_V1_DEFAULT_CATEGORIES),
        "nationalIdProfiles": ["ru_snils", "ru_inn"], "maxDepth": 32, "maxDecodedBytes": 524288,
    }
    cheap = {
        "kind": "records", "queryMode": "none", "target": "read", "description": "Read",
        "cost": 2, "cacheSeconds": 30, "responseFormat": "json", "redactText": redact_text,
        "scopeFields": ["team"], "values": {"team": ["a"]},
    }
    expensive = {
        "kind": "records", "queryMode": "none", "target": "read_big", "description": "Big",
        "cost": 5, "responseFormat": "json", "redactText": redact_text,
        "scopeFields": ["team"], "values": {"team": ["a"]},
    }
    config: dict = {
        "policyVersion": VERSION_V2, "profile": "manual-q",
        "groups": {"obs": {"concurrency": 2, "perMinute": 40, "unitsPerMinute": 100}},
        "sources": {"src": {"group": "obs", "server": {"url": "https://api.example.test/mcp"},
                            "tools": {"cheap": cheap, "expensive": expensive}}},
        "environments": {"env-a": ["src__cheap"], "env-b": ["src__cheap", "src__expensive"]},
    }
    if session_units is not None:
        config["sessionUnits"] = session_units
    if env_units is not None:
        config["environmentSessionUnits"] = env_units
    schema = {"type": "object", "required": ["team"], "properties": {"team": {"type": "string"}}}
    catalog = {
        "src__cheap": {"name": "read", "inputSchema": schema},
        "src__expensive": {"name": "read_big", "inputSchema": schema},
    }
    return Bundle({"config": config, "catalog": catalog})


class R34DraftAndProfileQuotaTests(unittest.TestCase):
    def test_draft_serializes_environment_session_units_only_when_non_empty(self) -> None:
        base_cfg = draft(_spec_v2())
        self.assertNotIn("environmentSessionUnits", base_cfg)
        self.assertEqual(base_cfg["sessionUnits"], 20)

        env_cfg = draft(_spec_v2(session_units=20, env_units={"env-a": 10, "env-b": 15}))
        self.assertEqual(env_cfg["environmentSessionUnits"], {"env-a": 10, "env-b": 15})
        p = Profile.model_validate(env_cfg)
        self.assertEqual(p.effective_session_units("env-a"), 10)
        self.assertEqual(p.effective_session_units("env-b"), 15)

        # v1 Spec also supports sessionUnits & environmentSessionUnits
        v1_spec = {
            "preset": VERSION, "profile": "v1q", "sessionUnits": 30,
            "environmentSessionUnits": {"dev": 10},
            "groups": {"g": "observability"},
            "sources": {"s": {"group": "g", "server": {"url": "https://a.test/mcp"}, "tools": {
                "m": {"kind": "metadata", "description": "m", "values": {"id": ["1"]}},
            }}},
            "environments": {"dev": ["s__m"]},
        }
        v1_cfg = draft(v1_spec)
        self.assertEqual(v1_cfg["sessionUnits"], 30)
        self.assertEqual(v1_cfg["environmentSessionUnits"], {"dev": 10})

    def test_profile_and_spec_quota_rejections(self) -> None:
        for bad_spec in (
            {**_spec_v2(), "sessionUnits": None},
            {**_spec_v2(), "sessionUnits": 0},
            {**_spec_v2(), "sessionUnits": True},
            _spec_v2(session_units=10, env_units={"missing": 5}),
            _spec_v2(session_units=10, env_units={"env-a": 11}),
            _spec_v2(session_units=10, env_units={"env-b": 4}),  # env-b has logs cost=5
            _spec_v2(session_units=10, env_units={"env-a": True}),
            _spec_v2(session_units=4),  # env-b has logs cost=5
        ):
            with self.subTest(bad_spec=bad_spec), self.assertRaises(ValueError):
                draft(bad_spec)

        # Manual profile validates same constraints
        with self.assertRaises(ValueError):
            _manual_bundle(session_units=None, env_units={"env-b": 4})


class R34RuntimeAndClientQuotaTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_processes_quota_exhaustion_cache_debit_and_overrides(self) -> None:
        with TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home, vault = base / "home", base / "vault"
            vault.mkdir()
            bundle = _manual_bundle(session_units=20, env_units={"env-a": 20, "env-b": 10})
            bundle.install(home, vault, "")

            # env-a has cost=2, N=20 -> 10 calls succeed (including cache hits!), 11th gets gateway/session_budget
            rt1 = Runtime(home, bundle, "env-a")
            rt2 = Runtime(home, bundle, "env-a")
            with patch("second_brain_gateway.wire.call", new_callable=AsyncMock) as call:
                call.return_value = {"structuredContent": {"ok": True}}
                for _ in range(10):
                    ok_res = await rt1.invoke("src__cheap", {"team": "a"})
                    self.assertFalse(ok_res.get("isError"), ok_res)
                self.assertEqual(call.await_count, 1)  # 9 cache hits still debited remaining!
                denied = await rt1.invoke("src__cheap", {"team": "a"})
                self.assertIn("gateway/session_budget.", str(denied))
                self.assertEqual(rt1.remaining, 0)

                # Separate Runtime process has its own session budget
                ok_rt2 = await rt2.invoke("src__cheap", {"team": "a"})
                self.assertFalse(ok_rt2.get("isError"))
                self.assertEqual(rt2.remaining, 18)

            status = api.status(home, vault)
            self.assertIn("session_budget", [e["reason"] for e in status["events"]])

            # CLI override --session-units narrows budget; cannot widen or go below min cost
            rt_narrow = Runtime(home, bundle, "env-b", session_units=6)
            self.assertEqual(rt_narrow.remaining, 6)
            for bad in (4, 11, 0, True, "6"):
                with self.assertRaisesRegex(ValueError, "^policy$"):
                    Runtime(home, bundle, "env-b", session_units=bad)  # type: ignore[arg-type]

            # Manual profile with sessionUnits=None: separate mode allows narrowing, subagent requires finite budget
            unlimited = _manual_bundle(session_units=None)
            unlimited.install(home, vault, bundle.revision)
            plan_sep, _ = build_client_plan(home, unlimited, "env-a")
            self.assertEqual(len(plan_sep["changes"]), 1)
            plan_narrow, _ = build_client_plan(home, unlimited, "env-a", session_units="6")
            self.assertEqual(plan_narrow["changes"][0]["args"][-2:], ["--session-units", "6"])
            with self.assertRaisesRegex(ValueError, "^policy$"):
                build_client_plan(home, unlimited, "env-a", mode="subagent", client="claude")
            plan_sub, _ = build_client_plan(home, unlimited, "env-a", mode="subagent", client="claude", session_units="6")
            self.assertEqual(plan_sub["isolation"], "isolated_subagent")


if __name__ == "__main__":
    unittest.main()

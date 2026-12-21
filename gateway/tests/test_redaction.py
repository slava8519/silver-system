"""Black-box acceptance, quality, ReDoS/load, and E2E tests for Gateway G1 redaction."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns
import tracemalloc
import unittest
from unittest.mock import AsyncMock, patch

from mcp import types
from second_brain.gateway import api
from second_brain_gateway.bundle import Bundle
from second_brain_gateway.cli import cases
from second_brain_gateway.defaults import TEXT_V1_ALL_CATEGORIES, VERSION, VERSION_V2, defaults
from second_brain_gateway.draft import draft
from second_brain_gateway.policy import Rule, RuleV2, compact
from second_brain_gateway.redaction import COMPILED_PATTERNS, PATTERNS, clean_text_v1
from second_brain_gateway.runtime import Runtime, clean


def _v2_rule_dict(**overrides: object) -> dict:
    base: dict = {
        "kind": "logs",
        "queryMode": "templates",
        "description": "Orders log search",
        "target": "query_loki_logs",
        "cost": 5,
        "timeout": 15,
        "cacheSeconds": 30,
        "maxBytes": 131072,
        "responseFormat": "json",
        "redact": ["authorization", "session_token"],
        "textFields": ["data[].line"],
        "redactText": {
            "ruleset": "text-v1",
            "categories": [
                "SECRET_BEARER",
                "SECRET_API_KEY",
                "SECRET_PRIVATE_KEY",
                "SECRET_CONN_STR",
                "CREDENTIAL_PASSWORD",
                "CREDENTIAL_COOKIE",
                "PII_EMAIL",
                "PII_PHONE",
                "PII_CARD",
                "PII_NATIONAL_ID",
            ],
            "customKeyNames": ["client_secret"],
            "nationalIdProfiles": ["ru_snils", "ru_inn"],
            "preserveHexIds": True,
            "maxDepth": 32,
            "maxDecodedBytes": 524288,
        },
        "values": {"datasourceUid": ["shop-loki"]},
        "window": {"start": "startRfc3339", "end": "endRfc3339", "seconds": 300},
        "rows": {"field": "limit", "maximum": 25},
        "query": {"field": "logql", "templates": ['{service="master-api"} |= "<<id>>"']},
    }
    for key, val in overrides.items():
        if key == "redactText" and isinstance(val, dict):
            base["redactText"] = {**base["redactText"], **val}
        else:
            base[key] = val
    return base


def _v2_bundle(rule_overrides: dict | None = None, server: dict | None = None) -> tuple[Bundle, str, dict]:
    tool_name = "logs__orders"
    rule_data = _v2_rule_dict(**(rule_overrides or {}))
    valid_args = {
        "datasourceUid": "shop-loki",
        "startRfc3339": "2026-01-01T10:00:00Z",
        "endRfc3339": "2026-01-01T10:04:00Z",
        "limit": 10,
        "logql": '{service="master-api"} |= "ord-123"',
    }
    upstream = {
        "name": "query_loki_logs",
        "inputSchema": {
            "type": "object",
            "required": ["datasourceUid", "startRfc3339", "endRfc3339", "limit", "logql"],
            "properties": {
                "datasourceUid": {"type": "string"},
                "startRfc3339": {"type": "string"},
                "endRfc3339": {"type": "string"},
                "limit": {"type": "integer", "maximum": 25},
                "logql": {"type": "string"},
            },
        },
    }
    config = {
        "policyVersion": VERSION_V2,
        "profile": "study",
        "groups": {"observability": {"concurrency": 2, "perMinute": 30, "unitsPerMinute": 90}},
        "sources": {
            "logs": {
                "group": "observability",
                "server": server or {"url": "https://example.test/mcp"},
                "tools": {"orders": rule_data},
            }
        },
        "environments": {"delivery": [tool_name]},
    }
    return Bundle({"config": config, "catalog": {tool_name: upstream}}), tool_name, valid_args


def _audit_re2_subset(pattern: str) -> list[str]:
    """Return RE2-compatibility violations for a regex pattern string."""
    issues: list[str] = []
    i = 0
    in_class = False
    group_stack: list[bool] = []
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\":
            if i + 1 < len(pattern) and pattern[i + 1].isdigit() and not in_class:
                issues.append(f"backref:\\{pattern[i + 1]}")
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
            i += 1
            continue
        if ch == "[":
            in_class = True
            i += 1
            continue
        if ch == "(":
            if pattern.startswith("(?=", i) or pattern.startswith("(?!", i):
                issues.append("lookahead")
            elif pattern.startswith("(?<=", i) or pattern.startswith("(?<!", i):
                issues.append("lookbehind")
            elif pattern.startswith("(?>", i):
                issues.append("atomic_group")
            elif pattern.startswith("(?", i) and i + 2 < len(pattern) and pattern[i + 2] == "(":
                issues.append("conditional_group")
            elif pattern.startswith("(?P=", i):
                issues.append("named_backref")
            group_stack.append(False)
            i += 1
            continue
        if ch == ")":
            has_inner_quant = group_stack.pop() if group_stack else False
            nxt = pattern[i + 1] if i + 1 < len(pattern) else ""
            if nxt in ("*", "+", "{") and has_inner_quant:
                issues.append("nested_quantifier")
            i += 1
            continue
        if ch in ("*", "+", "{"):
            nxt = pattern[i + 1] if i + 1 < len(pattern) else ""
            if nxt == "+":
                issues.append("possessive_quantifier")
            if group_stack:
                group_stack[-1] = True
        i += 1
    return issues


class Group1BackwardsCompatTests(unittest.IsolatedAsyncioTestCase):
    def test_v1_clean_bom_double_json_and_broken_nested_unchanged(self) -> None:
        v1_rule = Rule.model_validate({
            "description": "Legacy v1 rule",
            "cost": 1,
            "redact": ["token"],
            "values": {"service": ["shops"]},
        })
        inner = {"token": "secret-val", "ok": 7}
        payload = {"structuredContent": {"msg": json.dumps("\ufeff" + json.dumps(inner))}}
        res = clean(payload, v1_rule)
        self.assertNotIn("secret-val", json.dumps(res))
        self.assertNotIn("_meta", res)
        self.assertEqual(json.loads(json.loads(res["structuredContent"]["msg"])), {"ok": 7})
        with self.assertRaisesRegex(ValueError, "^redaction$"):
            clean({"structuredContent": {"msg": "\ufeff{broken"}}, v1_rule)

    async def test_v1_accounting_failed_retains_second_content_block(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home, vault = root / "home", root / "vault"
            vault.mkdir()
            v1_cfg = {
                "profile": "study",
                "groups": {"obs": {"concurrency": 2, "perMinute": 30, "unitsPerMinute": 90}},
                "sources": {
                    "logs": {
                        "group": "obs",
                        "server": {"url": "https://example.test/mcp"},
                        "tools": {"events": {"description": "v1", "cost": 1, "values": {"s": ["a"]}, "redact": ["t"]}},
                    }
                },
                "environments": {"delivery": ["logs__events"]},
            }
            cat = {
                "logs__events": {
                    "name": "events",
                    "inputSchema": {"type": "object", "required": ["s"], "properties": {"s": {"type": "string"}}},
                }
            }
            bundle = Bundle({"config": v1_cfg, "catalog": cat})
            bundle.install(home, vault, "")
            rt = Runtime(home, bundle, "delivery")
            with patch.object(api, "finish", side_effect=OSError("disk")), \
                    patch("second_brain_gateway.wire.call", return_value={"structuredContent": {"t": "sec", "ok": 1}}):
                out = await rt.invoke("logs__events", {"s": "a"})
            self.assertEqual(len(out["content"]), 2)
            self.assertIn("accounting_failed", out["content"][1]["text"])
            self.assertNotIn("_meta", out)
            self.assertEqual(defaults()["preset"], VERSION)
            self.assertEqual(defaults(VERSION_V2)["preset"], VERSION_V2)
            spec = json.loads((Path(__file__).resolve().parents[1] / "examples" / "bindings.json").read_text("utf-8"))
            self.assertNotIn("policyVersion", draft(spec))


class Group2StructureTests(unittest.TestCase):
    def test_redact_removal_sensitive_types_nulls_and_key_collisions(self) -> None:
        rule = RuleV2.model_validate(_v2_rule_dict())
        reply = {
            "structuredContent": {
                "session_token": "gone",
                "nested": [{"AUTHORIZATION": {"raw": "x"}}, {"password": 42, "secret": True}],
                "empty_pw": None,
                "access_token": "",
                "alice@example.com": "user-meta",
                "embedded": json.dumps({"session_token": "hide", "ok": 1}),
            }
        }
        out = clean(reply, rule)
        sc = out["structuredContent"]
        self.assertNotIn("session_token", sc)
        self.assertEqual(sc["nested"], [{}, {"password": "[REDACTED:CREDENTIAL_PASSWORD]", "secret": "[REDACTED:CREDENTIAL_PASSWORD]"}])
        self.assertIsNone(sc["empty_pw"])
        self.assertEqual(sc["access_token"], "")
        self.assertEqual(sc["[REDACTED:PII_EMAIL]"], "user-meta")
        self.assertEqual(json.loads(sc["embedded"]), {"ok": 1})
        self.assertEqual(
            out["_meta"]["second-brain/redactions"],
            {"FIELD_REMOVED": 3, "CREDENTIAL_PASSWORD": 2, "PII_EMAIL": 1},
        )
        # Key collision after key-name redaction must reject instead of overwriting silently
        with self.assertRaisesRegex(ValueError, "^redaction$"):
            clean({"structuredContent": {"a@example.com": 1, "b@example.com": 2}}, rule)

    def test_text_fields_vs_strict_nested_json(self) -> None:
        rule = RuleV2.model_validate(_v2_rule_dict(textFields=["data[].line"]))
        # Declared textFields: plain text falls back to text-v1; valid JSON parses recursively
        out = clean(
            {
                "structuredContent": {
                    "data": [
                        {"line": "[INFO] Bearer secret-token-123"},
                        {"line": json.dumps({"session_token": "drop", "msg": "hi alice@example.com"})},
                    ]
                }
            },
            rule,
        )
        self.assertEqual(out["structuredContent"]["data"][0]["line"], "[INFO] [REDACTED:SECRET_BEARER]")
        self.assertEqual(
            json.loads(out["structuredContent"]["data"][1]["line"]),
            {"msg": "hi [REDACTED:PII_EMAIL]"},
        )
        self.assertEqual(
            out["_meta"]["second-brain/redactions"],
            {"SECRET_BEARER": 1, "FIELD_REMOVED": 1, "PII_EMAIL": 1},
        )
        # Undeclared field with broken JSON fails strict redaction check
        with self.assertRaisesRegex(ValueError, "^redaction$"):
            clean({"structuredContent": {"payload": "{broken"}}, rule)

    def test_max_depth_and_max_decoded_bytes_boundaries(self) -> None:
        rule = RuleV2.model_validate(_v2_rule_dict())
        node_32: object = "ok"
        for _ in range(32):
            node_32 = {"k": node_32}
        self.assertEqual(clean({"structuredContent": node_32}, rule)["structuredContent"], node_32)

        node_33: object = "ok"
        for _ in range(33):
            node_33 = {"k": node_33}
        with self.assertRaisesRegex(ValueError, "^redaction$"):
            clean({"structuredContent": node_33}, rule)

        # maxDecodedBytes exact boundary vs +1 overflow on nested JSON
        n = 1
        while True:
            d3 = compact({"z": "z" * n})
            d2 = compact({"y": d3})
            d1 = compact({"x": d2})
            cand_outer = {"structuredContent": {"m": d1}}
            cost = len(compact(cand_outer).encode("utf-8")) + len(d1.encode("utf-8")) + len(d2.encode("utf-8")) + len(d3.encode("utf-8"))
            if cost >= 1024:
                break
            n += 1
        exact_rule = RuleV2.model_validate(_v2_rule_dict(maxBytes=1024, redactText={"maxDecodedBytes": cost}))
        self.assertEqual(clean(cand_outer, exact_rule)["structuredContent"]["m"], d1)
        over_d3 = compact({"z": "z" * (n + 1)})
        over_d2 = compact({"y": over_d3})
        over_d1 = compact({"x": over_d2})
        with self.assertRaisesRegex(ValueError, "^redaction$"):
            clean({"structuredContent": {"m": over_d1}}, exact_rule)


class Group3RepresentationsTests(unittest.TestCase):
    def test_table_representations_sanitization_and_invalid_inputs(self) -> None:
        json_rule = RuleV2.model_validate(_v2_rule_dict(textFields=[]))
        # Twin discarded, foreign _meta stripped
        out = clean(
            {
                "structuredContent": {"status": "ok"},
                "content": [{"type": "text", "text": "RAW SECRET Bearer abcdef1234", "_meta": {"x": 1}}],
                "_meta": {"upstream": "secret"},
            },
            json_rule,
        )
        self.assertEqual(out, {"structuredContent": {"status": "ok"}, "content": [{"type": "text", "text": '{"status":"ok"}'}]})

        # JSON without structuredContent: object or array single block ok; scalar or 2 blocks fail
        arr_out = clean({"content": [{"type": "text", "text": '[{"password":"pw"}]'}]}, json_rule)
        self.assertEqual(json.loads(arr_out["content"][0]["text"]), [{"password": "[REDACTED:CREDENTIAL_PASSWORD]"}])

        invalid_json_replies = (
            {"structuredContent": ["not", "a", "dict"]},
            {"structuredContent": {"ok": 1}, "content": [{"type": "image", "data": "abc"}]},
            {"content": [{"type": "text", "text": "123"}]},
            {"content": [{"type": "text", "text": "{}"}, {"type": "text", "text": "{}"}]},
            {"structuredContent": {"ok": "a\x00b"}},
            {"structuredContent": {"ok": "bad\ud800surrogate"}},
            {"structuredContent": {"ok": float("nan")}},
        )
        for bad in invalid_json_replies:
            with self.subTest(bad=repr(bad)), self.assertRaisesRegex(ValueError, "^redaction$"):
                clean(bad, json_rule)

        text_rule = RuleV2.model_validate(
            _v2_rule_dict(kind="metadata", queryMode="none", values={"uid": ["d"]}, window=None, rows=None, query=None,
                          responseFormat="text", redact=[], textFields=[])
        )
        with self.assertRaisesRegex(ValueError, "^redaction$"):
            clean({"structuredContent": {"x": 1}, "content": [{"type": "text", "text": "hi"}]}, text_rule)
        with self.assertRaisesRegex(ValueError, "^redaction$"):
            clean({"content": []}, text_rule)

    def test_text_mode_split_token_every_boundary(self) -> None:
        text_rule = RuleV2.model_validate(
            _v2_rule_dict(kind="metadata", queryMode="none", values={"uid": ["d"]}, window=None, rows=None, query=None,
                          responseFormat="text", redact=[], textFields=[])
        )
        secret = "ghp_0123456789abcdefghij"
        sample = f"prefix {secret} suffix"
        for split_idx in range(1, len(sample)):
            left, right = sample[:split_idx], sample[split_idx:]
            out = clean({"content": [{"type": "text", "text": left}, {"type": "text", "text": right}]}, text_rule)
            self.assertEqual(out["content"], [{"type": "text", "text": "prefix [REDACTED:SECRET_API_KEY] suffix"}])
            self.assertEqual(out["_meta"]["second-brain/redactions"], {"SECRET_API_KEY": 1})


class Group4QualityTests(unittest.TestCase):
    def _cfg(self, *, ip: bool = False, us_ssn: bool = False, custom: list[str] | None = None, preserve: bool = True) -> object:
        cats = list(TEXT_V1_ALL_CATEGORIES) if ip else [c for c in TEXT_V1_ALL_CATEGORIES if c != "PII_IP"]
        profs = ["ru_snils", "ru_inn", "us_ssn"] if us_ssn else ["ru_snils", "ru_inn"]
        rule = RuleV2.model_validate(_v2_rule_dict(redactText={
            "ruleset": "text-v1",
            "categories": cats,
            "customKeyNames": custom or [],
            "nationalIdProfiles": profs,
            "preserveHexIds": preserve,
        }))
        return rule.redactText

    def test_all_11_categories_positive_and_negative(self) -> None:
        cfg_default = self._cfg()
        cfg_all = self._cfg(ip=True, us_ssn=True, custom=["my_vault_pin"])
        cases_tbl = (
            # (cfg, input_text, expected_text, expected_counts)
            (cfg_default, "-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY----- ok", "[REDACTED:SECRET_PRIVATE_KEY] ok", {"SECRET_PRIVATE_KEY": 1}),
            (cfg_default, "pre -----BEGIN OPENSSH PRIVATE KEY-----\nbody_without_footer", "pre [REDACTED:SECRET_PRIVATE_KEY]", {"SECRET_PRIVATE_KEY": 1}),
            (cfg_default, "-----BEGIN CERTIFICATE-----\nMIIE\n-----END CERTIFICATE-----", "-----BEGIN CERTIFICATE-----\nMIIE\n-----END CERTIFICATE-----", {}),
            (cfg_default, "db=postgresql://svc:pw123@db.local:5432/app", "db=[REDACTED:SECRET_CONN_STR]", {"SECRET_CONN_STR": 1}),
            (cfg_default, "docs=https://example.com/v1/health", "docs=https://example.com/v1/health", {}),
            (cfg_default, "Authorization: Bearer tok_abc123", "Authorization: [REDACTED:SECRET_BEARER]", {"SECRET_BEARER": 1}),
            (cfg_default, "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.sig1234", "jwt [REDACTED:SECRET_BEARER]", {"SECRET_BEARER": 1}),
            (cfg_default, "Bearer token missing", "Bearer token missing", {}),
            (cfg_default, "ghp_0123456789abcdefghij api_key=mysecret", "[REDACTED:SECRET_API_KEY] api_key=[REDACTED:SECRET_API_KEY]", {"SECRET_API_KEY": 2}),
            (cfg_all, "password=s3cr3t my_vault_pin=9988", "password=[REDACTED:CREDENTIAL_PASSWORD] my_vault_pin=[REDACTED:CREDENTIAL_PASSWORD]", {"CREDENTIAL_PASSWORD": 2}),
            (cfg_default, 'password: str = ""', 'password: str = ""', {}),
            (cfg_default, "Set-Cookie: sid=abc123; HttpOnly", "Set-Cookie: [REDACTED:CREDENTIAL_COOKIE]", {"CREDENTIAL_COOKIE": 1}),
            (cfg_default, "PHPSESSID=xyz987; path=/", "PHPSESSID=[REDACTED:CREDENTIAL_COOKIE]; path=/", {"CREDENTIAL_COOKIE": 1}),
            (cfg_default, "mail alice.smith+1@example.org pkg@1.2.3", "mail [REDACTED:PII_EMAIL] pkg@1.2.3", {"PII_EMAIL": 1}),
            (cfg_default, "tel: +7 (999) 123-45-67 at 2026-01-01T10:00:00Z 1767261600000000000", "tel: [REDACTED:PII_PHONE] at 2026-01-01T10:00:00Z 1767261600000000000", {"PII_PHONE": 1}),
            (cfg_default, "card 4111-1111-1111-1111 bad 4111-1111-1111-1112", "card [REDACTED:PII_CARD] bad 4111-1111-1111-1112", {"PII_CARD": 1}),
            (cfg_default, "snils 112-233-445 95 bad 112-233-445 96", "snils [REDACTED:PII_NATIONAL_ID] bad 112-233-445 96", {"PII_NATIONAL_ID": 1}),
            (cfg_default, "ИНН 7707083893 и ИНН 500100732259 vs ИНН 7707083894", "ИНН [REDACTED:PII_NATIONAL_ID] и ИНН [REDACTED:PII_NATIONAL_ID] vs ИНН 7707083894", {"PII_NATIONAL_ID": 2}),
            (cfg_all, "ssn 123-45-6789 vs 000-45-6789", "ssn [REDACTED:PII_NATIONAL_ID] vs 000-45-6789", {"PII_NATIONAL_ID": 1}),
            (cfg_default, "ip 10.20.30.40 and 2001:db8::1", "ip 10.20.30.40 and 2001:db8::1", {}),
            (cfg_all, "ip 10.20.30.40 and 2001:db8::1 bad 010.0.0.1", "ip [REDACTED:PII_IP] and [REDACTED:PII_IP] bad 010.0.0.1", {"PII_IP": 2}),
        )
        for cfg, src, exp_text, exp_counts in cases_tbl:
            with self.subTest(src=src):
                actual_text, actual_counts = clean_text_v1(src, cfg)
                self.assertEqual(actual_text, exp_text)
                self.assertEqual(actual_counts, exp_counts)

    def test_preserve_hex_ids_overlap_priority_and_check_control_cases(self) -> None:
        cfg = self._cfg(ip=True)
        diag = (
            f"run_id=demo-1 trace_id={'a'*32} span_id={'b'*16} "
            f"commit_sha={'c'*40} sha256={'d'*64}"
        )
        out_diag, cnt_diag = clean_text_v1(diag, cfg)
        self.assertEqual(out_diag, diag)
        self.assertEqual(cnt_diag, {})

        # Sensitive field masks even a 32-hex value
        rule = RuleV2.model_validate(_v2_rule_dict())
        masked = clean({"structuredContent": {"token": "a" * 32, "trace_id": "a" * 32}}, rule)
        self.assertEqual(masked["structuredContent"]["token"], "[REDACTED:SECRET_API_KEY]")
        self.assertEqual(masked["structuredContent"]["trace_id"], "a" * 32)

        # Overlap priority: private key swallows embedded conn_str/email/password into 1 span
        overlap = "-----BEGIN RSA PRIVATE KEY-----\npostgresql://u:p@h/db\n-----END RSA PRIVATE KEY-----"
        self.assertEqual(clean_text_v1(overlap, cfg), ("[REDACTED:SECRET_PRIVATE_KEY]", {"SECRET_PRIVATE_KEY": 1}))

        # Exact § 3.4 check control cases
        bundle_strict, tool_name, valid_args = _v2_bundle({"textFields": []})
        bundle_lines, _, _ = _v2_bundle({"textFields": ["data[].line"]})
        check_strict = {
            "cases": [{"tool": tool_name, "arguments": valid_args, "expect": "allow"}],
            "redactionCases": [
                {
                    "tool": tool_name,
                    "reply": {
                        "structuredContent": {"session_token": "demo", "password": 42, "status": "ok"},
                        "content": [{"type": "text", "text": "old text copy"}],
                    },
                    "expectResult": {
                        "structuredContent": {"password": "[REDACTED:CREDENTIAL_PASSWORD]", "status": "ok"},
                        "content": [{"type": "text", "text": '{"password":"[REDACTED:CREDENTIAL_PASSWORD]","status":"ok"}'}],
                        "_meta": {"second-brain/redactions": {"FIELD_REMOVED": 1, "CREDENTIAL_PASSWORD": 1}},
                    },
                },
                {"tool": tool_name, "reply": {"structuredContent": {"line": "[INFO] demo"}}, "expectError": "redaction"},
            ],
        }
        self.assertTrue(cases(bundle_strict, "delivery", check_strict)["ok"])

        check_lines = {
            "cases": [{"tool": tool_name, "arguments": valid_args, "expect": "allow"}],
            "redactionCases": [
                {"tool": tool_name, "reply": {"structuredContent": {"payload": "{broken"}}, "expectError": "redaction"},
                {
                    "tool": tool_name,
                    "reply": {"structuredContent": {"data": [{"line": "[INFO] Bearer secret-token-123"}]}},
                    "expectResult": {
                        "structuredContent": {"data": [{"line": "[INFO] [REDACTED:SECRET_BEARER]"}]},
                        "content": [{"type": "text", "text": '{"data":[{"line":"[INFO] [REDACTED:SECRET_BEARER]"}]}'}],
                        "_meta": {"second-brain/redactions": {"SECRET_BEARER": 1}},
                    },
                },
            ],
        }
        self.assertTrue(cases(bundle_lines, "delivery", check_lines)["ok"])

    def test_challenger_hex_secret_precedence_and_typed_empty_containers(self) -> None:
        cfg = self._cfg(ip=True, preserve=True)
        tid, sid, sha = "a" * 32, "4111111111111111", "f" * 64
        secret_with_hex = (
            (f"-----BEGIN PRIVATE KEY-----\ntrace_id={tid}\nBODY", "[REDACTED:SECRET_PRIVATE_KEY]", {"SECRET_PRIVATE_KEY": 1}),
            (f"-----BEGIN RSA PRIVATE KEY-----\nsha256={sha}\n-----END RSA PRIVATE KEY-----", "[REDACTED:SECRET_PRIVATE_KEY]", {"SECRET_PRIVATE_KEY": 1}),
            (f"-----BEGIN PGP PRIVATE KEY BLOCK-----\ntrace_id={tid}\n-----END PGP PRIVATE KEY BLOCK-----", "[REDACTED:SECRET_PRIVATE_KEY]", {"SECRET_PRIVATE_KEY": 1}),
            (f"Cookie: session=supersecret123; trace_id={tid}", "Cookie: [REDACTED:CREDENTIAL_COOKIE]", {"CREDENTIAL_COOKIE": 1}),
            (f"Authorization: CustomSecretToken trace_id={tid}", "Authorization: [REDACTED:SECRET_BEARER]", {"SECRET_BEARER": 1}),
            (f"https://alice:hunter2@db.example.com/logs?trace_id={tid}", "[REDACTED:SECRET_CONN_STR]", {"SECRET_CONN_STR": 1}),
            (f"https://alice:hunter2@localhost:5432/logs?trace_id={tid}", "[REDACTED:SECRET_CONN_STR]", {"SECRET_CONN_STR": 1}),
            (f"span_id={sid}", f"span_id={sid}", {}),
            ("password: dict[str, str] = {}", "password: dict[str, str] = {}", {}),
            ("password: list[str] = []", "password: list[str] = []", {}),
            ('password: str = "s3cr3t"', 'password: str = "[REDACTED:CREDENTIAL_PASSWORD]"', {"CREDENTIAL_PASSWORD": 1}),
            ('password: dict[str, str] = {"k": "v"}', 'password: dict[str, str] = [REDACTED:CREDENTIAL_PASSWORD]"v"}', {"CREDENTIAL_PASSWORD": 1}),
        )
        for src, exp_text, exp_counts in secret_with_hex:
            with self.subTest(src=src):
                if src.startswith("password: dict") and "v" in src:
                    out_txt, out_cnt = clean_text_v1(src, cfg)
                    self.assertNotIn("hunter2", out_txt)
                    self.assertEqual(out_cnt, exp_counts)
                else:
                    self.assertEqual(clean_text_v1(src, cfg), (exp_text, exp_counts))


class Group5LoadAndReDoSTests(unittest.TestCase):
    def test_static_re2_subset_audit_and_redos_adversarial_inputs(self) -> None:
        self.assertIs(PATTERNS, COMPILED_PATTERNS)
        for name, compiled in COMPILED_PATTERNS.items():
            with self.subTest(pattern=name):
                self.assertEqual(_audit_re2_subset(compiled.pattern), [], msg=f"{name}: {compiled.pattern}")

        cfg = RuleV2.model_validate(_v2_rule_dict(redactText={"categories": list(TEXT_V1_ALL_CATEGORIES)})).redactText
        adversarial = (
            "https://" + "a:b" * 12000 + " ",
            "Authorization: " + "Bearer " * 6000,
            "a." * 10000 + "@example.com",
            "+1" + "-123" * 8000,
            "4" + "1-" * 10000,
            "2001:" * 8000,
            "Cookie: " + "a=b; " * 8000,
            "sk-proj-" + "a" * 30000 + "!",
        )
        for payload in adversarial:
            t0 = perf_counter_ns()
            clean_text_v1(payload, cfg)
            elapsed_ms = (perf_counter_ns() - t0) / 1e6
            self.assertLess(elapsed_ms, 100.0)

    def test_benchmarks_64k_maxbytes_many_fields_unclosed_and_memory(self) -> None:
        rule_64k = RuleV2.model_validate(_v2_rule_dict(maxBytes=131072, textFields=["data[].line"]))
        text_rule = RuleV2.model_validate(
            _v2_rule_dict(kind="metadata", queryMode="none", values={"uid": ["d"]}, window=None, rows=None, query=None,
                          responseFormat="text", redact=[], textFields=[], maxBytes=131072)
        )
        scenarios = (
            ("json_64k_clean", rule_64k, {"structuredContent": {"data": [{"line": "ok " * 10000}]}}),
            ("json_128k_route_near_max", rule_64k, {"structuredContent": {"data": [{"line": "x" * 60000 + " Bearer abc123"}]}}),
            ("text_128k_route_near_max", text_rule, {"content": [{"type": "text", "text": "x" * 124000 + " Bearer abc123"}]}),
            ("json_500_fields", rule_64k, {"structuredContent": {f"k{i}": f"v{i}" for i in range(500)}}),
            ("text_64k_empty_matches", text_rule, {"content": [{"type": "text", "text": "trace_id=" + "a" * 32 + " " * 64000}]}),
            ("text_64k_unclosed_key", text_rule, {"content": [{"type": "text", "text": "-----BEGIN PRIVATE KEY-----\n" + "A" * 64000}]}),
        )
        tracemalloc.start()
        try:
            for name, rule_obj, reply in scenarios:
                samples_ms: list[float] = []
                for _ in range(15):
                    t0 = perf_counter_ns()
                    clean(reply, rule_obj)
                    samples_ms.append((perf_counter_ns() - t0) / 1e6)
                samples_ms.sort()
                median_ms = samples_ms[len(samples_ms) // 2]
                p95_ms = samples_ms[int(len(samples_ms) * 0.95)]
                self.assertLess(median_ms, 80.0, name)
                self.assertLess(p95_ms, 150.0, name)
            _, peak_bytes = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLess(peak_bytes, 16 * 1024 * 1024)


class Group6EndToEndRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_wire_clean_cache_meta_merge_accounting_failed_and_cancel(self) -> None:
        import sys

        stdio_upstream = """
import json, sys
tool = json.loads(sys.argv[1])
hello = {"protocolVersion": "2025-03-26", "serverInfo": {"name": "stub", "version": "1"}, "capabilities": {"tools": {}}}
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    if msg["method"] == "initialize":
        res = hello
    elif msg["method"] == "tools/list":
        res = {"tools": [tool]}
    elif msg["method"] == "tools/call":
        res = {
            "structuredContent": {"session_token": "s", "password": 42, "ok": 1},
            "content": [{"type": "text", "text": "RAW_TWIN_SECRET"}],
            "_meta": {"foreign": "strip-me"},
        }
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": res}), flush=True)
"""
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home, vault = root / "home", root / "vault"
            vault.mkdir()
            bundle, tool_name, valid_args = _v2_bundle(
                {"cacheSeconds": 30, "maxBytes": 2048, "redactText": {"maxDecodedBytes": 8192}},
            )
            upstream_tool = json.dumps(bundle.catalog[tool_name])
            bundle, tool_name, valid_args = _v2_bundle(
                {"cacheSeconds": 30, "maxBytes": 2048, "redactText": {"maxDecodedBytes": 8192}},
                server={"command": sys.executable, "args": ["-c", stdio_upstream, upstream_tool], "cwd": str(root)},
            )
            bundle.install(home, vault, "")
            rt = Runtime(home, bundle, "delivery")

            # Real stdio wire.call -> clean -> cache -> CallToolResult validation
            first = await rt.invoke(tool_name, valid_args)
            validated_first = types.CallToolResult.model_validate(first)
            self.assertFalse(validated_first.isError)
            self.assertEqual(first["structuredContent"], {"password": "[REDACTED:CREDENTIAL_PASSWORD]", "ok": 1})
            self.assertEqual(first["_meta"]["second-brain/redactions"], {"FIELD_REMOVED": 1, "CREDENTIAL_PASSWORD": 1})
            self.assertNotIn("RAW_TWIN_SECRET", json.dumps(first))
            self.assertNotIn("foreign", json.dumps(first))

            # Cache hit merges _meta (keeps redactions + adds cacheAgeSeconds) without calling wire.call
            with patch("second_brain_gateway.wire.call", new_callable=AsyncMock) as call:
                second = await rt.invoke(tool_name, valid_args)
                types.CallToolResult.model_validate(second)
                self.assertEqual(second["_meta"]["second-brain/redactions"], {"FIELD_REMOVED": 1, "CREDENTIAL_PASSWORD": 1})
                self.assertIn("second-brain/cacheAgeSeconds", second["_meta"])
                call.assert_not_awaited()

            # accounting_failed on v2 puts warning in _meta, keeps 1 content block, and does not cache
            args_acct = {**valid_args, "limit": 9}
            with patch.object(api, "finish", side_effect=OSError("disk")), \
                    patch("second_brain_gateway.wire.call", new_callable=AsyncMock) as call:
                call.return_value = {"structuredContent": {"password": 99, "ok": 2}}
                acct_out = await rt.invoke(tool_name, args_acct)
                types.CallToolResult.model_validate(acct_out)
                self.assertEqual(len(acct_out["content"]), 1)
                self.assertIn("accounting_failed", acct_out["_meta"]["second-brain/warning"])
                self.assertEqual(acct_out["_meta"]["second-brain/redactions"], {"CREDENTIAL_PASSWORD": 1})
                self.assertEqual(len(rt.cache), 1)

            # Errors and cancellation leave no partial output or raw data in cache/status
            args_err = {**valid_args, "limit": 8}
            with patch("second_brain_gateway.wire.call", return_value={"structuredContent": {"payload": "{broken-RAW_SECRET"}}):
                err_out = await rt.invoke(tool_name, args_err)
                self.assertTrue(err_out["isError"])
                self.assertIn("gateway/redaction", err_out["content"][0]["text"])
                self.assertNotIn("RAW_SECRET", json.dumps(err_out))
            with patch("second_brain_gateway.wire.call", side_effect=asyncio.CancelledError):
                with self.assertRaises(asyncio.CancelledError):
                    await rt.invoke(tool_name, {**valid_args, "limit": 7})
            status_rep = api.status(home, vault)
            self.assertNotIn("RAW_SECRET", json.dumps(status_rep))
            self.assertEqual(len(rt.cache), 1)


if __name__ == "__main__":
    unittest.main()

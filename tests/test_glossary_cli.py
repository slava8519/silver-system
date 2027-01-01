"""Interface-level tests for `glossary` and `personalization` CLI commands (D08 + SPEC §3.2)."""

from __future__ import annotations

import argparse
from io import BytesIO, TextIOWrapper
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
import unittest
from unittest.mock import patch
import uuid

from second_brain.core import storage
from second_brain.interfaces.cli import glossary_cli, personalization_cli, runner
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli
else:
    from cli_test_helpers import run_cli


def _find_glossary_subparsers(root_cmd: str) -> tuple[argparse.ArgumentParser, dict[str, argparse.ArgumentParser]]:
    parser = runner.command_line()
    for action in parser._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        if root_cmd == "glossary":
            g_parser = action.choices.get("glossary")
            assert g_parser is not None
            for g_act in g_parser._actions:
                if isinstance(g_act, argparse._SubParsersAction):
                    return g_parser, dict(g_act.choices)
        elif root_cmd == "personalization":
            p_parser = action.choices.get("personalization")
            assert p_parser is not None
            for p_act in p_parser._actions:
                if not isinstance(p_act, argparse._SubParsersAction):
                    continue
                g_parser = p_act.choices.get("glossary")
                assert g_parser is not None
                for g_act in g_parser._actions:
                    if isinstance(g_act, argparse._SubParsersAction):
                        return g_parser, dict(g_act.choices)
    raise AssertionError(f"glossary subparsers not registered under {root_cmd}")


class GlossaryCLITests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault")

    def test_d08_registration_raw_formatter_one_line_json_epilogs_and_p5_removed(self) -> None:
        for parent_name in ("glossary", "personalization"):
            g_parser, subs = _find_glossary_subparsers(parent_name)
            self.assertEqual(g_parser.formatter_class, argparse.RawDescriptionHelpFormatter)
            # GL-A16 added `migrate-v1`; Stage 3 added `triage-stage` and `reject-proposed`.
            self.assertEqual(
                set(subs),
                {"lookup", "search", "preview", "propose", "receipt", "check", "migrate-v1", "triage-stage", "reject-proposed"},
            )
            for name, sub in subs.items():
                self.assertEqual(sub.formatter_class, argparse.RawDescriptionHelpFormatter, (parent_name, name))
                help_text = sub.format_help()
                json_lines = [line.strip() for line in help_text.splitlines() if line.strip().startswith("{")]
                self.assertTrue(json_lines, (parent_name, name, help_text))
                parsed = json.loads(json_lines[0])
                self.assertIsInstance(parsed, dict)

        # Verify P5 CLI actions (`resolve`, `propose`, `receipt` directly under `personalization`) are gone.
        parser = runner.command_line()
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                p_parser = action.choices["personalization"]
                for p_act in p_parser._actions:
                    if isinstance(p_act, argparse._SubParsersAction):
                        self.assertEqual(set(p_act.choices), {"context", "glossary", "check"})

    def test_lookup_stdin_and_convenience_flags_routing_and_compact_json(self) -> None:
        expected = {
            "status": "ok",
            "revision": "a" * 64,
            "dataOnly": True,
            "matches": [
                {
                    "index": 0,
                    "term": "Release Gate",
                    "matchedBy": "alias",
                    "status": "active",
                    "definition": "Контрольная точка готовности перед выкладкой.",
                    "outputForm": "Release Gate",
                    "question": None,
                    "scope": "direction",
                    "scopeId": "it-dir",
                    "id": str(uuid.uuid4()),
                },
                {
                    "index": 1,
                    "term": "Изо Е Супер",
                    "matchedBy": "alias",
                    "status": "proposed",
                    "definition": "",
                    "outputForm": None,
                    "question": "Уточнить дозировку в формуле",
                    "scope": "vault",
                    "scopeId": None,
                    "id": str(uuid.uuid4()),
                },
            ],
            "unknown": ["неизвестный"],
        }
        seen: list[dict[str, Any]] = []

        def fake_lookup(root: Path, payload: dict[str, Any]) -> dict[str, Any]:
            self.assertEqual(root, self.root.resolve())
            seen.append(dict(payload))
            return expected

        with patch.object(vault_api, "glossary_lookup", fake_lookup, create=True):
            # 1. Top-level `glossary lookup --stdin`
            req = {"terms": ["РГ", "изо е", "неизвестный"], "directionId": "it-dir", "includeProposed": True}
            res1 = run_cli(self.root, "glossary", "lookup", "--stdin", stdin=json.dumps(req), json_flag=True)
            self.assertEqual(res1.returncode, 0, res1.stderr)
            self.assertNotIn("\n  ", res1.stdout.strip())
            self.assertEqual(json.loads(res1.stdout), expected)

            # 2. Alias `personalization glossary lookup` with convenience flags
            res2 = run_cli(
                self.root,
                "personalization",
                "glossary",
                "lookup",
                "--term",
                "РГ",
                "--term",
                "ТТ",
                "--direction-id",
                "personal-dir",
                "--project-id",
                "proj-1",
                "--include-proposed",
                json_flag=True,
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            self.assertEqual(json.loads(res2.stdout), expected)

        self.assertEqual(seen[0], req)
        self.assertEqual(
            seen[1],
            {
                "terms": ["РГ", "ТТ"],
                "directionId": "personal-dir",
                "projectId": "proj-1",
                "includeProposed": True,
            },
        )

    def test_search_preview_propose_receipt_and_check_dispatch(self) -> None:
        rid = str(uuid.uuid4())
        rev = "b" * 64
        calls: list[tuple[str, Any]] = []

        def fake_search(_root: Path, payload: dict[str, Any]) -> dict[str, Any]:
            calls.append(("search", payload))
            return {"status": "ok", "items": [], "total": 0, "nextOffset": None, "dataOnly": True}

        def fake_preview(_root: Path, payload: dict[str, Any]) -> dict[str, Any]:
            calls.append(("preview", payload))
            return {"status": "preview", "revision": rev, "dataOnly": True, "conflicts": [], "change": payload["change"]}

        def fake_propose(_root: Path, payload: dict[str, Any], *, channel: str = "cli") -> dict[str, Any]:
            calls.append(("propose", (payload, channel)))
            return {"status": "proposed", "id": str(uuid.uuid4()), "revision": rev, "deduplicated": False}

        def fake_receipt(_root: Path, payload: dict[str, Any]) -> dict[str, Any]:
            calls.append(("receipt", payload))
            return {"status": "proposed", "id": str(uuid.uuid4()), "revision": rev, "requestId": payload["requestId"]}

        def fake_check(_root: Path) -> dict[str, Any]:
            calls.append(("check", None))
            return {"status": "needs_review", "counts": {"active": 2, "proposed": 1, "archived": 0}, "issues": ["glossary.changed_card"], "legacyP5Count": 1}

        with (
            patch.object(vault_api, "glossary_search", fake_search, create=True),
            patch.object(vault_api, "glossary_preview", fake_preview, create=True),
            patch.object(vault_api, "glossary_propose", fake_propose, create=True),
            patch.object(vault_api, "glossary_receipt", fake_receipt, create=True),
            patch.object(vault_api, "glossary_check", fake_check, create=True),
        ):
            r_search = run_cli(
                self.root,
                "glossary",
                "search",
                "--query",
                "Iso E",
                "--scope",
                "direction",
                "--scope-id",
                "perfumery",
                "--status",
                "all",
                "--limit",
                "10",
                "--offset",
                "5",
                json_flag=True,
            )
            self.assertEqual(r_search.returncode, 0, r_search.stderr)

            prev_in = {"audience": "owner", "change": {"action": "save_term", "term": "Iso E Super", "definition": "Аромат", "scope": "vault"}}
            r_prev = run_cli(self.root, "glossary", "preview", "--stdin", stdin=json.dumps(prev_in), json_flag=True)
            self.assertEqual(r_prev.returncode, 0, r_prev.stderr)
            self.assertIs(json.loads(r_prev.stdout).get("dataOnly"), True)

            prop_in = {"audience": "owner", "revision": rev, "requestId": rid, "change": prev_in["change"]}
            r_prop = run_cli(self.root, "personalization", "glossary", "propose", "--stdin", stdin=json.dumps(prop_in), json_flag=True)
            self.assertEqual(r_prop.returncode, 0, r_prop.stderr)

            r_rcpt_flag = run_cli(self.root, "glossary", "receipt", "--request-id", rid, json_flag=True)
            self.assertEqual(r_rcpt_flag.returncode, 0, r_rcpt_flag.stderr)

            r_rcpt_stdin = run_cli(self.root, "glossary", "receipt", "--stdin", stdin=json.dumps({"audience": "owner", "requestId": rid}), json_flag=True)
            self.assertEqual(r_rcpt_stdin.returncode, 0, r_rcpt_stdin.stderr)

            # `glossary check` exits 1 when status != "ok"
            r_chk = run_cli(self.root, "glossary", "check", json_flag=True)
            self.assertEqual(r_chk.returncode, 1)
            self.assertEqual(json.loads(r_chk.stdout)["status"], "needs_review")

            # `personalization glossary check` also exits 1 when status != "ok"
            r_alias_chk = run_cli(self.root, "personalization", "glossary", "check", json_flag=True)
            self.assertEqual(r_alias_chk.returncode, 1)
            self.assertEqual(json.loads(r_alias_chk.stdout)["status"], "needs_review")

        self.assertEqual(calls[0], ("search", {"limit": 10, "offset": 5, "query": "Iso E", "scope": "direction", "scopeId": "perfumery", "status": "all"}))
        self.assertEqual(calls[1], ("preview", prev_in))
        self.assertEqual(calls[2], ("propose", (prop_in, "cli")))
        self.assertEqual(calls[3], ("receipt", {"audience": "owner", "requestId": rid}))
        self.assertEqual(calls[4], ("receipt", {"audience": "owner", "requestId": rid}))

    def test_personalization_check_combines_glossary_and_context_statuses(self) -> None:
        clean_ctx = {"status": "ok", "complete": True, "issues": []}
        clean_gl = {"status": "ok", "counts": {"active": 0, "proposed": 0, "archived": 0}, "issues": [], "legacyP5Count": 2}
        with (
            patch.object(vault_api, "glossary_check", return_value=clean_gl, create=True),
            patch.object(vault_api, "context_check", return_value=clean_ctx),
        ):
            res_ok = run_cli(self.root, "personalization", "check", json_flag=True)
            self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
            out_ok = json.loads(res_ok.stdout)
            self.assertEqual(out_ok["status"], "ok")
            self.assertEqual(out_ok["issues"], [])
            self.assertEqual(out_ok["legacyP5Count"], 2)

        bad_gl = {"status": "needs_review", "counts": {"active": 1, "proposed": 0, "archived": 0}, "issues": ["glossary.changed_card"], "legacyP5Count": 0}
        bad_ctx = {"status": "needs_review", "complete": True, "issues": [{"code": "context.invalid_scope"}]}
        with (
            patch.object(vault_api, "glossary_check", return_value=bad_gl, create=True),
            patch.object(vault_api, "context_check", return_value=bad_ctx),
        ):
            res_bad = run_cli(self.root, "personalization", "check", json_flag=True)
            self.assertEqual(res_bad.returncode, 1)
            out_bad = json.loads(res_bad.stdout)
            self.assertEqual(out_bad["status"], "needs_review")
            self.assertEqual(out_bad["issues"], ["context.invalid_scope", "glossary.changed_card"])

        dmg_gl = {"status": "damaged", "counts": {"active": 0, "proposed": 0, "archived": 0}, "issues": ["glossary.damaged"], "legacyP5Count": 0}
        with (
            patch.object(vault_api, "glossary_check", return_value=dmg_gl, create=True),
            patch.object(vault_api, "context_check", return_value=clean_ctx),
        ):
            res_dmg = run_cli(self.root, "personalization", "check", json_flag=True)
            self.assertEqual(res_dmg.returncode, 1)
            self.assertEqual(json.loads(res_dmg.stdout)["status"], "damaged")

    def test_d08_static_hints_never_echo_user_input_and_reject_bad_json(self) -> None:
        canaries = [
            ("lookup", "not json CANARY_RAW_1", "CANARY_RAW_1"),
            ("lookup", '{"terms":["CANARY_DUP"],"terms":["x"]}', "CANARY_DUP"),
            ("lookup", '{"terms":[NaN]}', "NaN"),
            ("preview", '["CANARY_LIST"]', "CANARY_LIST"),
            ("propose", '{"audience":"CANARY_AUD"}', "CANARY_AUD"),
        ]
        for action, raw_stdin, canary in canaries:
            with self.subTest(action=action, canary=canary):
                with patch.object(vault_api, "glossary_propose", side_effect=ValueError(f"invalid_fields: {canary}"), create=True):
                    res = run_cli(self.root, "glossary", action, "--stdin", stdin=raw_stdin, json_flag=True)
                self.assertEqual(res.returncode, 1)
                self.assertTrue(res.stderr.strip().startswith("invalid_fields:"), res.stderr)
                self.assertNotIn(canary, res.stderr)

        # Convenience flag validation & mixing --stdin + --term rejected without echo.
        res_mix = run_cli(self.root, "glossary", "lookup", "--stdin", "--term", "CANARY_MIX", stdin='{"terms":["x"]}', json_flag=True)
        self.assertEqual(res_mix.returncode, 1)
        self.assertTrue(res_mix.stderr.startswith("invalid_fields:"))
        self.assertNotIn("CANARY_MIX", res_mix.stderr)

        res_scope = run_cli(self.root, "glossary", "search", "--scope", "vault", "--scope-id", "CANARY_SCOPE_ID", json_flag=True)
        self.assertEqual(res_scope.returncode, 1)
        self.assertTrue(res_scope.stderr.startswith("invalid_scope:"))
        self.assertNotIn("CANARY_SCOPE_ID", res_scope.stderr)

        # Oversized stdin (> 65536 bytes) raises payload_too_large.
        oversized = b'{"terms":["' + (b"a" * 65540) + b'"]}'
        with patch("sys.stdin", TextIOWrapper(BytesIO(oversized), encoding="utf-8")):
            with self.assertRaisesRegex(ValueError, "^payload_too_large$"):
                glossary_cli.run(self.root, argparse.Namespace(glossary_action="lookup", stdin=True))
        with self.assertRaisesRegex(ValueError, "^invalid_fields$"):
            personalization_cli.run(self.root, argparse.Namespace(command="personalization", action="unknown"))

    def test_migrate_v1_cli_dispatch_validation_and_real_preview_data_only(self) -> None:
        real_prev = run_cli(
            self.root,
            "glossary",
            "preview",
            "--stdin",
            stdin=json.dumps({"audience": "owner", "change": {"action": "save_term", "term": "RG", "definition": "Release Gate", "scope": "vault"}}),
            json_flag=True,
        )
        self.assertEqual(real_prev.returncode, 0, real_prev.stderr)
        self.assertIs(json.loads(real_prev.stdout).get("dataOnly"), True)

        calls: list[tuple[str, Any]] = []
        with (
            patch.object(vault_api, "glossary_migrate_v1_preview", lambda r: calls.append(("preview", r)) or {"status": "ok", "migratable": 0}, create=True),
            patch.object(vault_api, "glossary_migrate_v1_apply", lambda r, *, backup_dir: calls.append(("apply", r, backup_dir)) or {"status": "ok", "migrated": 0}, create=True),
            patch.object(vault_api, "glossary_migrate_v1_rollback", lambda r, *, backup_dir: calls.append(("rollback", r, backup_dir)) or {"status": "ok"}, create=True),
        ):
            r1 = run_cli(self.root, "glossary", "migrate-v1", json_flag=True)
            self.assertEqual(r1.returncode, 0, r1.stderr)
            r2 = run_cli(self.root, "glossary", "migrate-v1", "--apply", "--backup-dir", "/tmp/bk-cli", json_flag=True)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            r3 = run_cli(self.root, "personalization", "glossary", "migrate-v1", "--rollback", "/tmp/bk-cli", json_flag=True)
            self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertEqual([c[0] for c in calls], ["preview", "apply", "rollback"])

        for bad_args in (
            ("glossary", "migrate-v1", "--apply"),
            ("glossary", "migrate-v1", "--apply", "--rollback", "/tmp/bk"),
            ("glossary", "migrate-v1", "--rollback", "/tmp/bk", "--backup-dir", "/tmp/bk2"),
            ("glossary", "migrate-v1", "--backup-dir", "/tmp/bk"),
        ):
            res = run_cli(self.root, *bad_args, json_flag=True)
            self.assertEqual(res.returncode, 1, bad_args)
            self.assertTrue(res.stderr.startswith("invalid_fields:"), (bad_args, res.stderr))


if __name__ == "__main__":
    unittest.main()

"""Audit remediation tests for Milestone 1B: D08 CLI/skills, D09 uncertainty rules, and Contract Exceptions #2/#3."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Any
import unittest
from unittest.mock import patch

from second_brain.interfaces.cli import context_skills_cli, runner
from second_brain.vault import api as vault_api
from tools import build_package

if __package__:
    from .cli_test_helpers import run_cli
    from .context_skills_fixture import FIXED_NOW, build_context_skills_vault
else:
    from cli_test_helpers import run_cli
    from context_skills_fixture import FIXED_NOW, build_context_skills_vault


ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = ROOT / "docs/context-skills-contract.md"
CLI_MODULE_PATH = ROOT / "second_brain/interfaces/cli/context_skills_cli.py"
SKILLS_DIR = ROOT / ".agents/skills"

SUBCOMMANDS = ("candidates", "resolve", "verify", "preview", "propose", "lint", "apply", "migration-stage", "receipt", "check")
STOP_STATUSES = ("conflict", "uncertain", "needs_review", "damaged", "over_budget")
FORBIDDEN_VERBATIM_C06 = (
    "ближайшей поставки",
    "внутренняя она или публичная",
    "Пока неизвестно, внутренняя",
)


def _fixed_clock(moment_utc: str) -> type[datetime]:
    moment = datetime.strptime(moment_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> _Clock:
            dt = moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)
            return cls(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second, dt.microsecond, dt.tzinfo)

    return _Clock


def _find_context_subparsers() -> tuple[argparse.ArgumentParser, dict[str, argparse.ArgumentParser]]:
    root_parser = runner.command_line()
    for action in root_parser._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        pers_parser = action.choices.get("personalization")
        if pers_parser is None:
            continue
        for p_act in pers_parser._actions:
            if not isinstance(p_act, argparse._SubParsersAction):
                continue
            ctx_parser = p_act.choices.get("context")
            if ctx_parser is None:
                continue
            for c_act in ctx_parser._actions:
                if isinstance(c_act, argparse._SubParsersAction):
                    return ctx_parser, dict(c_act.choices)
    raise AssertionError("personalization context subparsers not registered")


class ContextSkillsAuditCLISkillsTests(unittest.TestCase):
    def test_d08_help_epilogs_have_one_line_json_templates_and_dict_votes(self) -> None:
        ctx_parser, subparsers = _find_context_subparsers()
        self.assertEqual(ctx_parser.formatter_class, argparse.RawDescriptionHelpFormatter)
        self.assertEqual(set(subparsers), set(SUBCOMMANDS) | {"packs"})

        for name in SUBCOMMANDS:
            sub = subparsers[name]
            self.assertEqual(sub.formatter_class, argparse.RawDescriptionHelpFormatter, name)
            help_text = sub.format_help()
            json_lines = [line.strip() for line in help_text.splitlines() if line.strip().startswith("{")]
            self.assertTrue(json_lines, f"Missing 1-line JSON template in --help for {name}:\n{help_text}")
            parsed = json.loads(json_lines[0])
            self.assertIsInstance(parsed, dict, name)
            if name in ("resolve", "verify"):
                self.assertIn("votes", parsed, name)
                self.assertIsInstance(parsed["votes"], dict, name)
                self.assertEqual(parsed["votes"], {}, name)
                self.assertNotIsInstance(parsed["votes"], list, name)
                self.assertIn("never array", help_text)
                self.assertIn('"votes":{}', json_lines[0])

        proc = subprocess.run(
            [sys.executable, "-m", "second_brain", "--vault", ".", "personalization", "context", "resolve", "--help"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=15,
            encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('"votes":{}', proc.stdout)

    def test_d08_cli_invalid_fields_and_invalid_decisions_hints_without_echo(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, targets = fx["root"], fx["targets"]

            rev = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
            sk_res = vault_api.context_owner_apply(
                root,
                {"action": "save_skill", "skill": {"title": "CanarySkillTitle881", "body": "CanarySkillBody882."}},
                rev,
                now=FIXED_NOW,
            )
            skill_id = str(sk_res["affected"][0]["id"])
            rev2 = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
            vault_api.context_owner_apply(
                root,
                {
                    "action": "save_binding",
                    "binding": {
                        "skillId": skill_id,
                        "target": targets["P"],
                        "coverage": "self",
                        "operations": ["analyze"],
                        "purpose": "owner",
                        "match": "when",
                        "condition": "CanaryCondText883",
                    },
                },
                rev2,
                now=FIXED_NOW,
            )

            cand_res = run_cli(
                root,
                "personalization",
                "context",
                "candidates",
                "--stdin",
                stdin=json.dumps({"target": targets["P"], "operation": "analyze", "audience": "owner", "purpose": "owner"}),
                json_flag=True,
            )
            self.assertEqual(cand_res.returncode, 0, cand_res.stderr)
            cur_rev = json.loads(cand_res.stdout)["revision"]

            bad_fields_cases: list[tuple[str, str, str, tuple[str, ...]]] = [
                ("candidates", "not json CANARY_RAW_901", "CANARY_RAW_901", ("target", "operation", "audience", "purpose")),
                ("candidates", '["CANARY_LIST_902"]', "CANARY_LIST_902", ("target", "operation")),
                (
                    "candidates",
                    json.dumps({"target": targets["P"], "operation": "CANARY_OP_903", "audience": "owner", "purpose": "owner"}),
                    "CANARY_OP_903",
                    ("operation", "analyze", "answer", "change", "create", "intake", "prepare", "report"),
                ),
                (
                    "candidates",
                    json.dumps({"target": targets["P"], "operation": "analyze", "audience": "owner", "purpose": "owner", "extra": "CANARY_KEY_904"}),
                    "CANARY_KEY_904",
                    ("target", "operation", "withoutPersonalization", "skipSkillIds"),
                ),
                (
                    "resolve",
                    json.dumps({"target": targets["P"], "operation": "analyze", "audience": "owner", "purpose": "owner", "revision": cur_rev, "votes": ["CANARY_ARR_905"]}),
                    "CANARY_ARR_905",
                    ("votes", "JSON object", "revision"),
                ),
                ("check", json.dumps({"extra": "CANARY_CHK_906"}), "CANARY_CHK_906", ("{}",)),
            ]
            for action, raw_stdin, canary, expected_tokens in bad_fields_cases:
                with self.subTest(action=action, canary=canary):
                    res = run_cli(root, "personalization", "context", action, "--stdin", stdin=raw_stdin, json_flag=True)
                    self.assertNotEqual(res.returncode, 0)
                    err = res.stderr.strip()
                    self.assertTrue(err.startswith("invalid_fields:"), err)
                    self.assertNotIn(canary, err)
                    for tok in expected_tokens:
                        self.assertIn(tok, err)

            # Subprocess verification for invalid_decisions with no input/canary echo
            bad_vote_payload = json.dumps({
                "target": targets["P"],
                "operation": "analyze",
                "audience": "owner",
                "purpose": "owner",
                "revision": cur_rev,
                "votes": {"not-even-a-binding": "CANARY_VOTE_907"},
            })
            proc = subprocess.run(
                [sys.executable, "-m", "second_brain", "--vault", str(root), "--json", "personalization", "context", "resolve", "--stdin"],
                input=bad_vote_payload,
                capture_output=True,
                text=True,
                timeout=15,
                encoding="utf-8",
            )
            self.assertNotEqual(proc.returncode, 0)
            err_dec = proc.stderr.strip()
            self.assertTrue(err_dec.startswith("invalid_decisions:"), err_dec)
            for forbidden in ("CANARY_VOTE_907", "not-even-a-binding", "CanarySkillTitle881", "CanarySkillBody882", "CanaryCondText883"):
                self.assertNotIn(forbidden, err_dec)
            for tok in ("votes", "yes", "no", "unclear", "when"):
                self.assertIn(tok, err_dec)

            # Direct run() checks for missing --stdin or oversized payload
            with self.assertRaisesRegex(ValueError, r"^invalid_fields:"):
                context_skills_cli.run(root, argparse.Namespace(context_action="candidates", stdin=False))

    def test_d08_d09_skills_size_budgets_templates_stop_rules_and_no_domain_hardcode(self) -> None:
        record_path = SKILLS_DIR / "brain-record/SKILL.md"
        plan_path = SKILLS_DIR / "brain-plan/SKILL.md"
        personalize_path = SKILLS_DIR / "brain-personalize/SKILL.md"
        ref_path = SKILLS_DIR / "brain-personalize/references/context-skills.md"

        record_bytes = record_path.read_bytes()
        plan_bytes = plan_path.read_bytes()
        self.assertLessEqual(len(record_bytes), 6144, f"brain-record/SKILL.md too large: {len(record_bytes)} B")
        self.assertLessEqual(len(plan_bytes), 6144, f"brain-plan/SKILL.md too large: {len(plan_bytes)} B")

        for label, path in (
            ("brain-record", record_path),
            ("brain-plan", plan_path),
            ("brain-personalize", personalize_path),
            ("context-skills.md", ref_path),
        ):
            text = path.read_text(encoding="utf-8")
            with self.subTest(skill=label):
                for token in ("candidates", "resolve", '"target"', '"operation"', '"audience"', '"purpose"', '"votes":{}'):
                    self.assertIn(token, text, f"{label} missing {token}")
                for status in STOP_STATUSES:
                    self.assertIn(status, text, f"{label} missing stop status {status}")
                self.assertIn("invalid_fields", text, label)
                self.assertIn("invalid_decisions", text, label)
                self.assertRegex(text, r"rc\s*!=\s*0", label)
                for phrase in FORBIDDEN_VERBATIM_C06:
                    self.assertNotIn(phrase, text, f"{label} contains verbatim C06 text: {phrase}")

        # D09 domain-agnostic distinction in brain-personalize skill + reference
        pers_text = personalize_path.read_text(encoding="utf-8")
        ref_text = ref_path.read_text(encoding="utf-8")
        for label, text in (("brain-personalize", pers_text), ("context-skills.md", ref_text)):
            self.assertIn("unclear", text, label)
            self.assertIn("condition", text, label)
            self.assertIn("premise", text.lower(), label)
            self.assertIn("yes", text, label)
            # Ensure no hardcoded domain-specific guidance leaked into D09 wording
            for domain_word in ("парфюм", "аромат", "флакон", "релиз в магазин", "поездка к озеру"):
                self.assertNotIn(domain_word, text.lower(), f"{label} hardcodes domain term: {domain_word}")

        # Ensure CLI module itself has zero C06/domain strings
        cli_text = CLI_MODULE_PATH.read_text(encoding="utf-8")
        for phrase in FORBIDDEN_VERBATIM_C06:
            self.assertNotIn(phrase, cli_text)

        # Ensure package build succeeds cleanly with updated skills (in temp dir, not modifying dist/)
        with TemporaryDirectory() as tmp:
            out_zip = Path(tmp) / "check.zip"
            build_package.build_package(ROOT, out_zip)
            self.assertTrue(out_zip.is_file())

    def test_contract_documents_exceptions_2_and_3(self) -> None:
        contract = CONTRACT_PATH.read_text(encoding="utf-8")

        # Exception #2: reconcile(accept_edit) always creates v+1 and enforces strict int schema_version == 1
        self.assertIn("accept_edit", contract)
        self.assertIn("v+1", contract)
        self.assertIn("schema_version == 1", contract)
        self.assertIn("bool", contract)

        # Exception #3: core/storage.py:165-238 supported scalar YAML frontmatter contract
        self.assertIn("core/storage.py:165-238", contract)
        for token in ("без пробела перед двоеточием", "однострочные скалярные значения", "null", "~"):
            self.assertIn(token, contract)
        for sigil in ("#", "|", ">", "[", "{", "!", "*", "&"):
            self.assertIn(sigil, contract)


if __name__ == "__main__":
    unittest.main()

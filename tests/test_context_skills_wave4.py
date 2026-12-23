"""Wave 4 regression and acceptance tests for CS-13, CS-18, CS-19, CS-20."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Any
import unittest
from unittest.mock import patch

from second_brain.core import storage
from second_brain.planning.api import Planning
from second_brain.reports import weekly_report
from second_brain.vault import api as vault_api
from second_brain.vault.context_targets import ContextScopeError

if __package__:
    from .cli_test_helpers import run_cli
    from .context_skills_fixture import FIXED_NOW, build_context_skills_vault
else:
    from cli_test_helpers import run_cli
    from context_skills_fixture import FIXED_NOW, build_context_skills_vault


class _NoZDatetime(datetime):
    @classmethod
    def fromisoformat(cls, date_string: str) -> _NoZDatetime:
        if date_string.endswith(("Z", "z")):
            raise ValueError(f"Invalid isoformat string: {date_string!r}")
        dt = datetime.fromisoformat(date_string)
        return cls(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second, dt.microsecond, dt.tzinfo)


def _find_card(root: Path, rec_id: str) -> Path:
    try:
        return storage.find_record(root, rec_id)
    except FileNotFoundError:
        pat = re.compile(rf'''(?m)^id:\s*["']?{re.escape(rec_id)}["']?\s*$''')
        for folder in ("Tasks", "Reports", "OKR", "Plans", "Settings/Formats"):
            base = root / folder
            if not base.is_dir():
                continue
            for candidate in sorted(base.rglob("*.md")):
                if pat.search(candidate.read_text(encoding="utf-8")):
                    return candidate
        raise AssertionError(f"Record not found: {rec_id}")


def _rewrite_frontmatter_key(path: Path, key: str, replacement: str | None) -> None:
    text = path.read_text(encoding="utf-8")
    pattern = re.compile(rf"(?m)^{re.escape(key)}:.*\n")
    if not pattern.search(text):
        raise AssertionError(f"Key {key!r} not found in {path}")
    updated = pattern.sub("" if replacement is None else f"{replacement}\n", text, count=1)
    path.write_text(updated, encoding="utf-8")


def _seed_active_rule(root: Path, target: dict[str, Any], title: str) -> None:
    rev = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
    vault_api.context_owner_apply(
        root,
        {
            "action": "save_pair",
            "skill": {"title": title, "body": "Проверяй контекст."},
            "binding": {
                "target": target,
                "coverage": "subtree",
                "operations": ["analyze"],
                "purpose": "owner",
                "match": "always",
            },
        },
        rev,
        now=FIXED_NOW,
    )


class ContextSkillsWave4Tests(unittest.TestCase):
    def test_weekly_review_iso_z_suffix_cross_python_cs13(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            wr_id = fx["ids"]["weekly_review_a"]
            wr_target = fx["targets"]["weekly_review_a"]
            wr_path = _find_card(root, wr_id)
            _seed_active_rule(root, fx["targets"]["closed_plan"], "Закрытый план")
            _seed_active_rule(root, wr_target, "Правило недельного обзора")

            for suffix in ("Z", "z"):
                with self.subTest(suffix=suffix):
                    ts = f"2026-05-10T12:00:00{suffix}"
                    text = wr_path.read_text(encoding="utf-8")
                    if re.search(r"(?m)^closed_at:", text):
                        _rewrite_frontmatter_key(wr_path, "closed_at", f'closed_at: "{ts}"')
                    else:
                        wr_path.write_text(text.replace("\n---\n", f'\nclosed_at: "{ts}"\n---\n', 1), encoding="utf-8")
                    rec, _ = storage.parse_record(wr_path, wr_path.read_bytes(), kinds=("weekly_review",), optional_scalars=("plan_id", "period_start", "period_end", "timezone", "closed_at"))
                    self.assertTrue(str(rec.get("closed_at", "")).endswith(suffix), rec)

                    with patch("second_brain.vault.context_targets.datetime", _NoZDatetime), patch(
                        "second_brain.reports.weekly_report.datetime", _NoZDatetime
                    ):
                        chain = vault_api.context_target_chain(root, wr_target)
                        self.assertEqual(chain["chain"], [wr_target, fx["targets"]["closed_plan"], {"kind": "vault"}])
                        cands = vault_api.context_candidates(
                            root,
                            {"target": wr_target, "operation": "analyze", "audience": "owner", "purpose": "owner"},
                            now=FIXED_NOW,
                        )
                        self.assertEqual(cands["status"], "ok")
                        self.assertEqual(len(cands["candidates"]), 2)
                        self.assertEqual(vault_api.context_check(root)["status"], "ok")
                        self.assertEqual(vault_api.check_vault(root)["status"], "ok")
                        catalog_items, _ = weekly_report.issue_catalog(root)
                        self.assertTrue(any(item["id"] == wr_id for item in catalog_items))

    def test_non_scalar_yaml_parent_fields_rejected_cs18(self) -> None:
        cases = (
            ("task_list_project", "T", "project", lambda ids: f'project: ["{ids["P"]}"]'),
            ("task_null_project", "T", "project", lambda _ids: "project: null"),
            ("project_multiline_direction", "P", "direction", lambda ids: f'direction:\n  - "{ids["IT"]}"'),
            ("issue_list_series", "report_issue_a", "series_id", lambda ids: f'series_id: ["{ids["report_series_a"]}"]'),
            ("kr_list_objective", "kr_linked", "objective_id", lambda ids: f'objective_id: ["{ids["objective_a"]}"]'),
            ("weekly_list_plan", "weekly_review_a", "plan_id", lambda ids: f'plan_id: ["{ids["closed_plan"]}"]'),
        )
        for label, target_key, yaml_key, make_line in cases:
            with self.subTest(case=label), TemporaryDirectory() as tmp:
                fx = build_context_skills_vault(Path(tmp) / "vault")
                root = fx["root"]
                _seed_active_rule(root, {"kind": "vault"}, "Общее хранилище")
                card_path = _find_card(root, fx["ids"][target_key])
                _rewrite_frontmatter_key(card_path, yaml_key, make_line(fx["ids"]))

                with self.assertRaises(ContextScopeError):
                    vault_api.context_target_chain(root, fx["targets"][target_key])
                cands = vault_api.context_candidates(
                    root,
                    {"target": fx["targets"][target_key], "operation": "analyze", "audience": "owner", "purpose": "owner"},
                    now=FIXED_NOW,
                )
                self.assertEqual(cands["status"], "invalid_scope", (label, cands))

    def test_report_issue_and_series_structural_validation_cs19(self) -> None:
        mutations = (
            ("issue_missing_template_id", "report_issue_a", "template_id", None),
            ("issue_bad_template_version", "report_issue_a", "template_version", "template_version: 999"),
            ("series_missing_template_id", "report_series_a", "template_id", None),
            ("series_missing_cadence", "report_series_a", "cadence", None),
            ("series_missing_period_start", "report_series_a", "period_start", None),
            ("series_unknown_template", "report_series_a", "template_id", "template_id: missing-tpl-id"),
        )
        for label, target_key, yaml_key, replacement in mutations:
            with self.subTest(case=label), TemporaryDirectory() as tmp:
                fx = build_context_skills_vault(Path(tmp) / "vault")
                root = fx["root"]
                card_path = _find_card(root, fx["ids"][target_key])
                _rewrite_frontmatter_key(card_path, yaml_key, replacement)

                with self.assertRaises(ContextScopeError):
                    vault_api.context_target_chain(root, fx["targets"][target_key])
                cands = vault_api.context_candidates(
                    root,
                    {"target": fx["targets"][target_key], "operation": "analyze", "audience": "owner", "purpose": "owner"},
                    now=FIXED_NOW,
                )
                self.assertEqual(cands["status"], "invalid_scope", (label, cands))

    def test_gantt_group_card_id_exposure_and_round_trip_cs20(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            plan_a = fx["ids"]["plan_a"]
            q_id = fx["ids"]["Q"]

            # 1. Fixture targets["gantt_group_a"] now stores cardId and resolves directly without group_card_id workaround
            resolved = vault_api.context_target_chain(root, fx["targets"]["gantt_group_a"])
            self.assertEqual(
                resolved["chain"],
                [fx["targets"]["gantt_group_a"], fx["targets"]["plan_a"], {"kind": "vault"}],
            )

            # 2. Virtual (stored=False) group omits cardId from gantt-row; gantt-edit creates card & returns cardId
            planning = Planning(root)
            task_q = planning.create_task("Задача Q для виртуальной группы", project=q_id, due="2026-05-19", request_id="w4-tq")
            planning.add_task(plan_a, task_q["id"])
            group_key = f"project/{q_id}"

            row_res = run_cli(root, "gantt-row", group_key, "--plan", plan_a, "--kind", "group")
            self.assertEqual(row_res.returncode, 0, row_res.stderr)
            row_before = json.loads(row_res.stdout)
            self.assertIs(row_before["stored"], False)
            self.assertNotIn("cardId", row_before)

            src_quote = "Текст источника для группы Q."
            src = storage.create(root, "note", "Основание группы Q", src_quote, request_id="w4-src-q")
            src_rel = src.relative_to(root).as_posix()
            src_line = next(i + 1 for i, ln in enumerate(src.read_text(encoding="utf-8").splitlines()) if ln == src_quote)
            edit_payload = {
                "id": group_key,
                "planId": plan_a,
                "kind": "group",
                "revision": row_before["revision"],
                "field": "brief",
                "text": "Сводка Q. • Сделано: добавлена задача Q.",
                "sources": [{"path": src_rel, "line": src_line, "quote": src_quote}],
            }
            edit_res = run_cli(root, "gantt-edit", stdin=json.dumps(edit_payload, ensure_ascii=False))
            self.assertEqual(edit_res.returncode, 0, edit_res.stderr)
            saved = json.loads(edit_res.stdout)
            self.assertIn("cardId", saved)

            row_after = json.loads(run_cli(root, "gantt-row", group_key, "--plan", plan_a, "--kind", "group").stdout)
            self.assertIs(row_after["stored"], True)
            self.assertEqual(row_after["cardId"], saved["cardId"])

            group_target = {"kind": "gantt_group", "id": saved["cardId"]}
            _seed_active_rule(root, group_target, "Правило сохранённой группы Q")
            cands = vault_api.context_candidates(
                root,
                {"target": group_target, "operation": "analyze", "audience": "owner", "purpose": "owner"},
                now=FIXED_NOW,
            )
            self.assertEqual(cands["status"], "ok")
            self.assertEqual(cands["candidates"][0]["title"], "Правило сохранённой группы Q")


if __name__ == "__main__":
    unittest.main()

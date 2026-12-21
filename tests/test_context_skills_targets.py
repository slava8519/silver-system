"""CS1.C black-box acceptance & regression tests for context target chains (A03, A04, A11)."""

from __future__ import annotations

import ast
import hashlib
import inspect
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Any, cast
import unittest

from second_brain.core import storage
from second_brain.okr.api import KeyResults
from second_brain.people import api as people_api
from second_brain.planning import api as planning_api
from second_brain.reports import api as reports_api
from second_brain.vault import api as vault_api

if __package__:
    from .context_skills_fixture import BUILTIN_TEMPLATE_ID, build_context_skills_vault, build_dual_colliding_vaults
else:
    from context_skills_fixture import BUILTIN_TEMPLATE_ID, build_context_skills_vault, build_dual_colliding_vaults


HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
ALL_16_TARGET_KINDS = frozenset({
    "vault", "direction", "project", "task", "note", "source", "person", "team",
    "plan", "objective", "key_result", "gantt_group", "weekly_review",
    "report_issue", "report_series", "report_template",
})
PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "second_brain"


def _write_card(path: Path, fields: dict[str, Any], body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in fields.items())
    text = f"---\n{header}---\n{body}"
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    return path


def _patch_frontmatter(path: Path, updates: dict[str, Any] | None = None, *, remove: tuple[str, ...] = ()) -> None:
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    end = next(i for i in range(1, len(lines)) if lines[i].rstrip("\r\n") in ("---", "..."))
    kept: list[str] = []
    seen: set[str] = set()
    updates = updates or {}
    for line in lines[1:end]:
        key, sep, _ = line.partition(":")
        if sep and key in remove:
            continue
        if sep and key in updates:
            kept.append(f"{key}: {json.dumps(updates[key], ensure_ascii=False)}\n")
            seen.add(key)
        else:
            kept.append(line)
    for key, value in updates.items():
        if key not in seen:
            kept.append(f"{key}: {json.dumps(value, ensure_ascii=False)}\n")
    path.write_text("".join([lines[0], *kept, *lines[end:]]), encoding="utf-8")


def _snapshot_files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _find_card_by_id(root: Path, folder: str, identifier: str) -> Path:
    for path in sorted((root / folder).rglob("*.md")):
        if f'id: "{identifier}"' in path.read_text(encoding="utf-8"):
            return path
    raise AssertionError(f"Card {identifier!r} not found under {folder!r}")


class ContextSkillsTargetsTests(unittest.TestCase):
    def _resolve(self, root: Path, target: Any) -> dict[str, Any]:
        return cast("dict[str, Any]", vault_api.context_target_chain(root, target))

    def _assert_invalid_scope(self, root: Path, target: Any) -> None:
        with self.assertRaises(vault_api.ContextScopeError) as ctx:
            vault_api.context_target_chain(root, target)
        self.assertIsInstance(ctx.exception, ValueError)
        self.assertEqual(getattr(ctx.exception, "code", None), "invalid_scope")

    def _assert_chain(self, res: dict[str, Any], expected_chain: list[dict[str, Any]]) -> None:
        self.assertTrue({"target", "chain", "scopeFingerprint", "revisions"} <= set(res.keys()))
        self.assertEqual(res["target"], expected_chain[0])
        self.assertEqual(res["chain"], expected_chain)
        self.assertEqual(res["chain"][-1], {"kind": "vault"})
        serialized = [json.dumps(node, sort_keys=True, ensure_ascii=False) for node in res["chain"]]
        self.assertEqual(len(serialized), len(set(serialized)))
        self.assertRegex(res["scopeFingerprint"], HEX64_RE)
        self.assertIsInstance(res["revisions"], list)

    def test_all_16_target_kinds_matrix_and_zero_writes(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, ids, targets = fx["root"], fx["ids"], fx["targets"]

            proj_nodir_id = str(storage.read_record(
                storage.create(root, "project", "Проект без направления", "Описание.", request_id="cs1-proj-nodir")
            )["id"])
            note_nodir_id = str(storage.read_record(
                storage.create(root, "note", "Заметка без направления", "Текст.", request_id="cs1-note-nodir")
            )["id"])
            analysis_body = (
                "## Вопрос\nПочему выросла задержка?\n\n## Вывод\nПик нагрузки.\n\n"
                "## Основания\nЗамер Blue.\n\n## Ограничения\nКороткое окно.\n\n"
                f"## Следующая проверка\nПовтор.\n\n## Связи\n- environment: {ids['Blue']}\n"
            )
            analysis_id = str(storage.read_record(
                storage.create(root, "note", "Разбор Blue", analysis_body,
                               direction=ids["IT"], aliases=["analysis/v1"], request_id="cs1-analysis-blue")
            )["id"])
            env_nodir_body = (
                "## Назначение\nАвтономный стенд.\n\n## Границы\nТолько чтение.\n\n"
                "## Источники\n- mcp: logs — Журналы сервиса.\n\n## Сопоставление\nПо ID.\n\n## Связи и проверка\nНет.\n"
            )
            env_nodir_id = str(storage.read_record(
                storage.create(root, "note", "EnvNoDir", env_nodir_body,
                               aliases=["environment/v1"], request_id="cs1-env-nodir")
            )["id"])
            task_nodir = planning_api.Planning(root).create_task(
                "Задача без проекта и направления", due="2026-05-22", request_id="cs1-task-nodir",
            )
            issue_oneoff = reports_api.save_issue(
                root, title="Разовый выпуск",
                body="## Статус\n\nПроверили модули.\n\n## Риски\n\nРисков нет.",
                template_id=ids["report_template_custom"], template_version=2, request_id="cs1-issue-oneoff",
            )

            before_snapshot = _snapshot_files(root)
            groups_before = sorted((root / "Plans/Groups").rglob("*.md"))

            saved_group_id = planning_api.group_card_id(ids["plan_a"], ids["gantt_group_a_key"])
            v_node, it_node, perf_node, p_node = {"kind": "vault"}, targets["IT"], targets["Perf"], targets["P"]
            cases: list[tuple[dict[str, Any], list[dict[str, Any]]]] = [
                (v_node, [v_node]),
                (it_node, [it_node, v_node]),
                (targets["Home"], [targets["Home"], v_node]),
                (perf_node, [perf_node, v_node]),
                (p_node, [p_node, it_node, v_node]),
                ({"kind": "project", "id": proj_nodir_id}, [{"kind": "project", "id": proj_nodir_id}, v_node]),
                (targets["T"], [targets["T"], p_node, it_node, v_node]),
                (targets["T_direct"], [targets["T_direct"], it_node, v_node]),
                (targets["M"], [targets["M"], p_node, it_node, v_node]),
                ({"kind": "task", "id": task_nodir["id"]}, [{"kind": "task", "id": task_nodir["id"]}, v_node]),
                (targets["Sample"], [targets["Sample"], perf_node, v_node]),
                (targets["Blue"], [targets["Blue"], it_node, v_node]),
                ({"kind": "note", "id": analysis_id}, [{"kind": "note", "id": analysis_id}, it_node, v_node]),
                ({"kind": "note", "id": note_nodir_id}, [{"kind": "note", "id": note_nodir_id}, v_node]),
                (targets["Blue:metrics"], [targets["Blue:metrics"], targets["Blue"], it_node, v_node]),
                (targets["Green:metrics"], [targets["Green:metrics"], targets["Green"], it_node, v_node]),
                (
                    {"kind": "source", "id": env_nodir_id, "sourceKey": "logs"},
                    [{"kind": "source", "id": env_nodir_id, "sourceKey": "logs"}, {"kind": "note", "id": env_nodir_id}, v_node],
                ),
                (targets["person_a"], [targets["person_a"], v_node]),
                (targets["person_namesake"], [targets["person_namesake"], v_node]),
                (targets["team_child"], [targets["team_child"], v_node]),
                (targets["plan_a"], [targets["plan_a"], v_node]),
                (targets["closed_plan"], [targets["closed_plan"], v_node]),
                (targets["objective_a"], [targets["objective_a"], it_node, v_node]),
                (targets["kr_standalone"], [targets["kr_standalone"], it_node, v_node]),
                (targets["kr_linked"], [targets["kr_linked"], targets["objective_a"], it_node, v_node]),
                ({"kind": "gantt_group", "id": saved_group_id}, [{"kind": "gantt_group", "id": saved_group_id}, targets["plan_a"], v_node]),
                (targets["weekly_review_a"], [targets["weekly_review_a"], targets["closed_plan"], v_node]),
                (targets["report_series_a"], [targets["report_series_a"], v_node]),
                (targets["report_issue_a"], [targets["report_issue_a"], targets["report_series_a"], v_node]),
                ({"kind": "report_issue", "id": issue_oneoff["id"]}, [{"kind": "report_issue", "id": issue_oneoff["id"]}, v_node]),
                (targets["report_template_custom_v1"], [targets["report_template_custom_v1"], v_node]),
                (targets["report_template_custom_v2"], [targets["report_template_custom_v2"], v_node]),
                (targets["report_template_builtin_v1"], [targets["report_template_builtin_v1"], v_node]),
            ]

            resolved: dict[str, dict[str, Any]] = {}
            seen_kinds: set[str] = set()
            for target, expected_chain in cases:
                with self.subTest(target=target):
                    res = self._resolve(root, target)
                    self._assert_chain(res, expected_chain)
                    seen_kinds.add(target["kind"])
                    resolved[json.dumps(target, sort_keys=True)] = res

            self.assertEqual(seen_kinds, ALL_16_TARGET_KINDS)

            t_res = resolved[json.dumps(targets["T"], sort_keys=True)]
            self.assertNotIn(targets["plan_a"], t_res["chain"])
            self.assertNotIn(targets["plan_b"], t_res["chain"])
            self.assertNotIn(targets["plan_a"], resolved[json.dumps(targets["objective_a"], sort_keys=True)]["chain"])
            self.assertNotIn(targets["team_a"], resolved[json.dumps(targets["person_a"], sort_keys=True)]["chain"])
            self.assertNotIn(targets["team_parent"], resolved[json.dumps(targets["team_child"], sort_keys=True)]["chain"])

            blue_src = resolved[json.dumps(targets["Blue:metrics"], sort_keys=True)]
            green_src = resolved[json.dumps(targets["Green:metrics"], sort_keys=True)]
            self.assertNotEqual(blue_src["chain"], green_src["chain"])
            self.assertNotEqual(blue_src["scopeFingerprint"], green_src["scopeFingerprint"])

            self.assertNotEqual(
                resolved[json.dumps(targets["report_template_custom_v1"], sort_keys=True)]["scopeFingerprint"],
                resolved[json.dumps(targets["report_template_custom_v2"], sort_keys=True)]["scopeFingerprint"],
            )

            unsaved_group_id = planning_api.group_card_id(ids["plan_a"], f"project/{ids['Q']}")
            self._assert_invalid_scope(root, {"kind": "gantt_group", "id": unsaved_group_id})

            self.assertEqual(sorted((root / "Plans/Groups").rglob("*.md")), groups_before)
            self.assertFalse(reports_api.template_path(root, BUILTIN_TEMPLATE_ID, 1).exists())
            self.assertFalse((root / "Settings/Workflows/Context").exists())
            self.assertFalse((root / "Settings/State/preferences/context").exists())
            self.assertFalse((root / ".second-brain").exists())
            self.assertFalse(storage.tx_journal(root).exists())
            self.assertEqual(_snapshot_files(root), before_snapshot)

    def test_invalid_target_schemas_and_source_key_rules(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, ids = fx["root"], fx["ids"]

            blue_rec = storage.read_record(storage.find_record(root, ids["Blue"]))
            long_key = "k" * 65
            extended_body = blue_rec["body"].replace(
                "- mcp: metrics — Метрики задержек и ошибок сервиса Blue.",
                (
                    "- mcp: metrics — Метрики задержек и ошибок сервиса Blue.\n"
                    "- metrics-lab — Лабораторный источник.\n"
                    "- context: ctxonly | inst | res | current | 2026-05-01 | Без mcp\n"
                    f"- mcp: {long_key} — Длинный ключ"
                ),
            )
            storage.edit(root, ids["Blue"], blue_rec["revision"], {"body": extended_body})

            analysis_id = str(storage.read_record(storage.create(
                root, "note", "Разбор с фальшивым источником",
                "## Вопрос\nQ\n\n## Вывод\nA\n\n## Основания\nB\n\n"
                "## Источники\n- mcp: metrics — Не окружение.\n\n"
                f"## Ограничения\nC\n\n## Следующая проверка\nD\n\n## Связи\n- environment: {ids['Blue']}\n",
                direction=ids["IT"], aliases=["analysis/v1"], request_id="cs1-analysis-fake-src",
            ))["id"])
            unknown_marker_id = str(storage.read_record(storage.create(
                root, "note", "Неизвестный маркер",
                "## Назначение\nP\n\n## Границы\nS\n\n## Источники\n- mcp: metrics — Неизвестная версия.\n",
                direction=ids["IT"], aliases=["environment/v2"], request_id="cs1-env-v2",
            ))["id"])

            bad_targets: list[Any] = [
                None, [], "vault", {}, {"id": ids["IT"]}, {"kind": "unknown", "id": ids["IT"]},
                {"kind": "vault", "id": "x"}, {"kind": "vault", "extra": 1},
                {"kind": "direction", "id": ids["IT"], "extra": 1},
                {"kind": "source", "id": ids["Blue"], "sourceKey": "metrics", "extra": 1},
                {"kind": "report_template", "id": BUILTIN_TEMPLATE_ID, "version": 1, "extra": 1},
                {"kind": "report_template", "id": BUILTIN_TEMPLATE_ID, "version": True},
                {"kind": "report_template", "id": BUILTIN_TEMPLATE_ID, "version": False},
                {"kind": "report_template", "id": BUILTIN_TEMPLATE_ID, "version": 0},
                {"kind": "report_template", "id": BUILTIN_TEMPLATE_ID, "version": -1},
                {"kind": "report_template", "id": BUILTIN_TEMPLATE_ID, "version": "1"},
                {"kind": "report_template", "id": BUILTIN_TEMPLATE_ID},
                {"kind": "report_template", "id": BUILTIN_TEMPLATE_ID, "version": 2},
                {"kind": "report_template", "id": "missing-template", "version": 1},
                {"kind": "direction", "id": ""}, {"kind": "direction", "id": "   "},
                {"kind": "direction", "id": 123}, {"kind": "direction", "id": "bad\nid"},
                {"kind": "direction", "id": "bad\rid"}, {"kind": "direction", "id": "bad\x00id"},
                {"kind": "direction", "id": "bad\x1fid"}, {"kind": "direction", "id": "bad\x7fid"},
                {"kind": "direction", "id": "a" * 129},
                {"kind": "source", "id": ids["Blue"], "sourceKey": ""},
                {"kind": "source", "id": ids["Blue"], "sourceKey": "bad key"},
                {"kind": "source", "id": ids["Blue"], "sourceKey": "metrics\n"},
                {"kind": "source", "id": ids["Blue"], "sourceKey": long_key},
                {"kind": "source", "id": ids["Blue"], "sourceKey": "metrics-lab"},
                {"kind": "source", "id": ids["Blue"], "sourceKey": "ctxonly"},
                {"kind": "source", "id": ids["Blue"], "sourceKey": "missing"},
                {"kind": "source", "id": ids["Sample"], "sourceKey": "metrics"},
                {"kind": "source", "id": analysis_id, "sourceKey": "metrics"},
                {"kind": "source", "id": unknown_marker_id, "sourceKey": "metrics"},
                {"kind": "note", "id": ids["P"]}, {"kind": "person", "id": ids["team_a"]},
                {"kind": "team", "id": ids["person_a"]}, {"kind": "person", "id": "missing-person"},
                {"kind": "team", "id": "missing-team"},
            ]
            for bad in bad_targets:
                with self.subTest(target=bad):
                    self._assert_invalid_scope(root, bad)

    def test_forbidden_parent_transitions_and_broken_cards(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, ids = fx["root"], fx["ids"]
            planning, okr = planning_api.Planning(root), KeyResults(root)

            proj_nodir_id = str(storage.read_record(
                storage.create(root, "project", "Без направления", "Текст.", request_id="cs1-p-nodir")
            )["id"])
            t_proj_nodir = planning.create_task(
                "Задача с направлением в проекте без направления",
                project=proj_nodir_id, direction=ids["IT"], due="2026-05-20", request_id="cs1-t-proj-nodir",
            )
            t_mismatch = planning.create_task(
                "Задача с чужим направлением", project=ids["P"], due="2026-05-20", request_id="cs1-t-mismatch",
            )
            _patch_frontmatter(_find_card_by_id(root, "Tasks", t_mismatch["id"]), {"direction": ids["Home"]})
            t_missing_proj = planning.create_task(
                "Задача с пропавшим проектом", direction=ids["IT"], due="2026-05-20", request_id="cs1-t-missing-proj",
            )
            _patch_frontmatter(_find_card_by_id(root, "Tasks", t_missing_proj["id"]), {"project": "missing-proj"})

            note_bad_dir_id = str(storage.read_record(
                storage.create(root, "note", "Заметка с кривым направлением", "Текст.", request_id="cs1-n-baddir")
            )["id"])
            _patch_frontmatter(storage.find_record(root, note_bad_dir_id), {"direction": ids["P"]})

            kr_mismatch = okr.create("КР с другим направлением", objective_id=ids["objective_a"],
                                     unit="шт", target=1, request_id="cs1-kr-mismatch")
            kr_no_obj = okr.create("КР без текста цели", objective="Временно", direction=ids["IT"],
                                   unit="шт", target=1, request_id="cs1-kr-no-obj")
            kr_no_dir = okr.create("КР без направления", objective="Цель", direction=ids["IT"],
                                   unit="шт", target=1, request_id="cs1-kr-no-dir")
            kr_bad_obj = okr.create("КР с отсутствующей целью", objective_id=ids["objective_a"],
                                    unit="шт", target=1, request_id="cs1-kr-bad-obj")
            obj_no_plan = okr.create_objective("Цель без плана", plan_id=ids["plan_a"], direction=ids["IT"],
                                               request_id="cs1-obj-no-plan")
            obj_bad_plan = okr.create_objective("Цель без плана 2", plan_id=ids["plan_a"], direction=ids["IT"],
                                                request_id="cs1-obj-bad-plan")

            _patch_frontmatter(_find_card_by_id(root, "Plans/OKR", kr_mismatch["id"]), {"direction": ids["Home"]})
            _patch_frontmatter(_find_card_by_id(root, "Plans/OKR", kr_no_obj["id"]), remove=("objective",))
            _patch_frontmatter(_find_card_by_id(root, "Plans/OKR", kr_no_dir["id"]), remove=("direction",))
            _patch_frontmatter(_find_card_by_id(root, "Plans/OKR", kr_bad_obj["id"]), {"objective_id": "missing-obj"})
            _patch_frontmatter(_find_card_by_id(root, "Plans/OKR/Objectives", obj_no_plan["id"]), remove=("plan_id",))
            _patch_frontmatter(_find_card_by_id(root, "Plans/OKR/Objectives", obj_bad_plan["id"]),
                               {"plan_id": "missing-plan"})

            wr_raw = _find_card_by_id(root, "Reports", ids["weekly_review_a"]).read_text(encoding="utf-8")
            (root / "Reports/wr-open-plan.md").write_text(
                wr_raw.replace(ids["weekly_review_a"], "wr-open-plan").replace(ids["closed_plan"], ids["plan_a"]),
                encoding="utf-8",
            )
            wr_bad_bounds = root / "Reports/wr-bad-bounds.md"
            wr_bad_bounds.write_text(wr_raw.replace(ids["weekly_review_a"], "wr-bad-bounds"), encoding="utf-8")
            _patch_frontmatter(wr_bad_bounds, {"period_start": "2026-05-15", "period_end": "2026-05-01"})

            wr_bad_closed = root / "Reports/wr-bad-closed.md"
            wr_bad_closed.write_text(wr_raw.replace(ids["weekly_review_a"], "wr-bad-closed"), encoding="utf-8")
            _patch_frontmatter(wr_bad_closed, {"closed_at": "2026-05-11T00:00:00+00:00"})

            wr_after_close = root / "Reports/wr-after-close.md"
            wr_after_close.write_text(wr_raw.replace(ids["weekly_review_a"], "wr-after-close"), encoding="utf-8")
            _patch_frontmatter(wr_after_close, {"period_start": "2026-05-11", "period_end": "2026-05-12"})

            (root / "Reports/issue-bad-series.md").write_text(
                _find_card_by_id(root, "Reports", ids["report_issue_a"]).read_text(encoding="utf-8")
                .replace(ids["report_issue_a"], "issue-bad-series")
                .replace(ids["report_series_a"], "missing-series"),
                encoding="utf-8",
            )

            broken: list[dict[str, Any]] = [
                {"kind": "task", "id": t_proj_nodir["id"]},
                {"kind": "task", "id": t_mismatch["id"]},
                {"kind": "task", "id": t_missing_proj["id"]},
                {"kind": "note", "id": note_bad_dir_id},
                {"kind": "key_result", "id": kr_mismatch["id"]},
                {"kind": "key_result", "id": kr_no_obj["id"]},
                {"kind": "key_result", "id": kr_no_dir["id"]},
                {"kind": "key_result", "id": kr_bad_obj["id"]},
                {"kind": "objective", "id": obj_no_plan["id"]},
                {"kind": "objective", "id": obj_bad_plan["id"]},
                {"kind": "weekly_review", "id": "wr-open-plan"},
                {"kind": "weekly_review", "id": "wr-bad-bounds"},
                {"kind": "weekly_review", "id": "wr-bad-closed"},
                {"kind": "weekly_review", "id": "wr-after-close"},
                {"kind": "report_issue", "id": "issue-bad-series"},
            ]
            for target in broken:
                with self.subTest(target=target):
                    self._assert_invalid_scope(root, target)

    def test_duplicate_ids_and_namesakes(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, ids, targets = fx["root"], fx["ids"], fx["targets"]

            res_a = self._resolve(root, targets["person_a"])
            res_b = self._resolve(root, targets["person_namesake"])
            self.assertEqual(res_a["chain"], [targets["person_a"], {"kind": "vault"}])
            self.assertEqual(res_b["chain"], [targets["person_namesake"], {"kind": "vault"}])
            self.assertNotEqual(res_a["scopeFingerprint"], res_b["scopeFingerprint"])

            dup_specs = [
                (storage.find_record(root, ids["Sample"]), root / "Notes/Subdir/dup-sample.md", targets["Sample"]),
                (_find_card_by_id(root, "People", ids["person_a"]), root / "People/Directory/dup-person.md", targets["person_a"]),
                (_find_card_by_id(root, "People", ids["team_child"]), root / "People/dup-team.md", targets["team_child"]),
                (_find_card_by_id(root, "Tasks", ids["T"]), root / "Tasks/dup-task.md", targets["T"]),
            ]
            for src_path, dup_path, target in dup_specs:
                with self.subTest(dup=dup_path.name):
                    dup_path.parent.mkdir(parents=True, exist_ok=True)
                    dup_path.write_bytes(src_path.read_bytes())
                    self._assert_invalid_scope(root, target)
                    dup_path.unlink()

    def test_lifecycle_rename_env_edit_reparent_archive_delete(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, ids, targets = fx["root"], fx["ids"], fx["targets"]

            p_before = self._resolve(root, targets["P"])
            t_before = self._resolve(root, targets["T"])
            p_rev = storage.read_record(storage.find_record(root, ids["P"]))["revision"]
            vault_api.rename_record(root, ids["P"], p_rev, "Мобильное приложение v2")
            p_after = self._resolve(root, targets["P"])
            t_after = self._resolve(root, targets["T"])
            self.assertEqual((p_after["chain"], p_after["scopeFingerprint"]), (p_before["chain"], p_before["scopeFingerprint"]))
            self.assertEqual((t_after["chain"], t_after["scopeFingerprint"]), (t_before["chain"], t_before["scopeFingerprint"]))

            src_before = self._resolve(root, targets["Blue:metrics"])
            blue_rev = storage.read_record(storage.find_record(root, ids["Blue"]))["revision"]
            vault_api.rename_record(root, ids["Blue"], blue_rev, "Blue Cluster")
            blue_rec = storage.read_record(storage.find_record(root, ids["Blue"]))
            body_with_hint = blue_rec["body"].replace(
                "Контур наблюдения Blue.", "Обновлённое описание контура Blue.",
            ) + "\n- context: metrics | prod | latency | current | 2026-05-09 | Подсказка\n\n- mcp: other — Посторонний ключ.\n"
            storage.edit(root, ids["Blue"], blue_rec["revision"], {"body": body_with_hint})
            self.assertEqual(self._resolve(root, targets["Blue:metrics"])["scopeFingerprint"], src_before["scopeFingerprint"])

            blue_rec = storage.read_record(storage.find_record(root, ids["Blue"]))
            changed_mcp = blue_rec["body"].replace(
                "- mcp: metrics — Метрики задержек и ошибок сервиса Blue.",
                "- mcp: metrics — Метрики SLA и ошибок кластера Blue.",
            )
            storage.edit(root, ids["Blue"], blue_rec["revision"], {"body": changed_mcp})
            self.assertNotEqual(self._resolve(root, targets["Blue:metrics"])["scopeFingerprint"], src_before["scopeFingerprint"])

            p_rev = storage.read_record(storage.find_record(root, ids["P"]))["revision"]
            storage.edit(root, ids["P"], p_rev, {"direction": ids["Home"]})
            p_reparented = self._resolve(root, targets["P"])
            t_reparented = self._resolve(root, targets["T"])
            self.assertEqual(p_reparented["chain"], [targets["P"], targets["Home"], {"kind": "vault"}])
            self.assertNotEqual(p_reparented["scopeFingerprint"], p_before["scopeFingerprint"])
            self.assertEqual(t_reparented["chain"], [targets["T"], targets["P"], targets["Home"], {"kind": "vault"}])
            self.assertNotEqual(t_reparented["scopeFingerprint"], t_before["scopeFingerprint"])

            t_exp = planning_api.Planning(root).create_task(
                "Задача с явным направлением", direction=ids["IT"], due="2026-05-20", request_id="cs1-t-reparent-bad",
            )
            _patch_frontmatter(_find_card_by_id(root, "Tasks", t_exp["id"]), {"project": ids["Trip"]})
            self._assert_invalid_scope(root, {"kind": "task", "id": t_exp["id"]})

            vault_api.archive_record(root, ids["Sample"], storage.read_record(storage.find_record(root, ids["Sample"]))["revision"], force=True)
            self._assert_invalid_scope(root, targets["Sample"])

            vault_api.archive_record(root, ids["P"], storage.read_record(storage.find_record(root, ids["P"]))["revision"], force=True)
            self._assert_invalid_scope(root, targets["P"])
            self._assert_invalid_scope(root, targets["T"])

            vault_api.delete_record(root, ids["Green"], storage.read_record(storage.find_record(root, ids["Green"]))["revision"], force=True)
            self._assert_invalid_scope(root, targets["Green"])
            self._assert_invalid_scope(root, targets["Green:metrics"])

            vault_api.archive_record(root, ids["IT"], storage.read_record(storage.find_record(root, ids["IT"]))["revision"], force=True)
            self._assert_invalid_scope(root, targets["T_direct"])
            self._assert_invalid_scope(root, targets["Blue"])
            self._assert_invalid_scope(root, targets["Blue:metrics"])

            _find_card_by_id(root, reports_api.SERIES, ids["report_series_a"]).unlink()
            self._assert_invalid_scope(root, targets["report_issue_a"])

    def test_previous_versions_transaction_visibility(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, ids, targets = fx["root"], fx["ids"], fx["targets"]

            p_before = self._resolve(root, targets["P"])
            p_path = storage.find_record(root, ids["P"])
            p_old = p_path.read_bytes()
            p_new = p_old.replace(ids["IT"].encode("utf-8"), ids["Home"].encode("utf-8"), 1)
            self.assertNotEqual(p_old, p_new)

            sample_path = storage.find_record(root, ids["Sample"])
            sample_old = sample_path.read_bytes()

            staged_path = root / "Notes/Uncommitted.md"
            staged_id = "11111111-1111-4111-8111-111111111111"
            _write_card(staged_path, {"type": "note", "schema_version": 1, "id": staged_id,
                                      "title": "Некоммиченная", "direction": ids["IT"]}, "Черновик.\n")
            staged_bytes = staged_path.read_bytes()

            journal = [
                {"path": p_path.relative_to(root).as_posix(), "before": p_old.decode("utf-8"), "afterHash": hashlib.sha256(p_new).hexdigest()},
                {"path": sample_path.relative_to(root).as_posix(), "before": sample_old.decode("utf-8"), "afterHash": None},
                {"path": staged_path.relative_to(root).as_posix(), "before": None, "afterHash": hashlib.sha256(staged_bytes).hexdigest()},
            ]
            storage.tx_journal(root).write_text(json.dumps(journal, ensure_ascii=False), encoding="utf-8")
            p_path.write_bytes(p_new)
            sample_path.unlink()

            p_tx = self._resolve(root, targets["P"])
            self.assertEqual((p_tx["chain"], p_tx["scopeFingerprint"]), (p_before["chain"], p_before["scopeFingerprint"]))
            self._assert_chain(self._resolve(root, targets["Sample"]), [targets["Sample"], targets["Perf"], {"kind": "vault"}])
            self._assert_invalid_scope(root, {"kind": "note", "id": staged_id})

            storage.tx_journal(root).unlink()
            p_committed = self._resolve(root, targets["P"])
            self.assertEqual(p_committed["chain"], [targets["P"], targets["Home"], {"kind": "vault"}])
            self.assertNotEqual(p_committed["scopeFingerprint"], p_before["scopeFingerprint"])
            self._assert_invalid_scope(root, targets["Sample"])
            self._assert_chain(
                self._resolve(root, {"kind": "note", "id": staged_id}),
                [{"kind": "note", "id": staged_id}, targets["IT"], {"kind": "vault"}],
            )

    def test_dual_colliding_vaults_isolation(self) -> None:
        with TemporaryDirectory() as tmp:
            va, vb = build_dual_colliding_vaults(Path(tmp) / "dual")
            self.assertEqual(va["ids"], vb["ids"])
            root_a, root_b = va["root"], vb["root"]

            for key in ("V", "direction", "project", "task", "note", "env", "source", "person", "team"):
                res_a, res_b = self._resolve(root_a, va["targets"][key]), self._resolve(root_b, vb["targets"][key])
                self.assertEqual(res_a["chain"], res_b["chain"])
                if key != "V":
                    self.assertNotEqual(res_a["revisions"], res_b["revisions"])
                if key == "source":
                    self.assertNotEqual(res_a["scopeFingerprint"], res_b["scopeFingerprint"])

            b_proj_before = self._resolve(root_b, vb["targets"]["project"])
            b_task_before = self._resolve(root_b, vb["targets"]["task"])
            proj_a_rev = storage.read_record(storage.find_record(root_a, va["ids"]["project"]))["revision"]
            vault_api.delete_record(root_a, va["ids"]["project"], proj_a_rev, force=True)

            self._assert_invalid_scope(root_a, va["targets"]["project"])
            self._assert_invalid_scope(root_a, va["targets"]["task"])
            self.assertEqual(self._resolve(root_b, vb["targets"]["project"]), b_proj_before)
            self.assertEqual(self._resolve(root_b, vb["targets"]["task"]), b_task_before)

    def test_privacy_barrier_no_direct_people_or_owner_reads(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, ids, targets = fx["root"], fx["ids"], fx["targets"]

            owner_sentinel, obs_sentinel = "OWNER_SECRET_MARKER_XYZ", "PRIVATE_PERSON_OBS_XYZ"
            owner_path = root / "Settings/Owner.md"
            owner_path.parent.mkdir(parents=True, exist_ok=True)
            owner_path.write_text(f"# Профиль владельца\n\n{owner_sentinel}\n", encoding="utf-8")

            person_path = _find_card_by_id(root, "People", ids["person_a"])
            person_path.write_text(
                person_path.read_text(encoding="utf-8") + f"\n## Личные наблюдения\n\n- 2026-05-01: {obs_sentinel}\n",
                encoding="utf-8",
            )

            for key in ("person_a", "team_child"):
                dumped = json.dumps(self._resolve(root, targets[key]), ensure_ascii=False)
                self.assertNotIn(owner_sentinel, dumped)
                self.assertNotIn(obs_sentinel, dumped)
                self.assertNotIn("Алексей Соколов", dumped)

        context_targets_path = PACKAGE_ROOT / "vault/context_targets.py"
        self.assertTrue(context_targets_path.is_file(), f"Missing {context_targets_path}")
        ct_tree = ast.parse(context_targets_path.read_text(encoding="utf-8"), str(context_targets_path))
        for node in ast.walk(ct_tree):
            if isinstance(node, ast.ImportFrom) and node.module and "people" in node.module:
                allowed = (
                    node.module.endswith("people.api")
                    or (node.module == "people" and [a.name for a in node.names] == ["api"])
                )
                self.assertTrue(allowed, f"Direct people import in context_targets.py: {node.module}")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                lower = node.value.lower()
                self.assertNotIn("owner.md", lower)
                self.assertNotIn("личные наблюдения", lower)
                self.assertFalse(node.value.startswith("People/"), node.value)

        lookup_fn = getattr(people_api, "resolve_context_target", None)
        self.assertIsNotNone(lookup_fn, "people.api.resolve_context_target must be exported")
        assert lookup_fn is not None
        lookup_file = Path(inspect.getsourcefile(lookup_fn) or "")
        self.assertTrue(lookup_file.is_file())
        lookup_text = lookup_file.read_text(encoding="utf-8") if lookup_file.name == "target_lookup.py" else inspect.getsource(lookup_fn)
        for forbidden in ("Owner.md", "OWNER_PROFILE_PATH", "PERSONAL_HEADING", "Личные наблюдения", "private_fact_lines", "load_state_facts"):
            self.assertNotIn(forbidden, lookup_text)

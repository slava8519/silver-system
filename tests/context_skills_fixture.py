"""Isolated synthetic vault factories for situational context skills (CS0-CS7)."""
from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch
import uuid

from second_brain.core import storage
from second_brain.okr.api import KeyResults
from second_brain.people.api import Teams
from second_brain.planning.api import Cycles, GanttGroups, Planning
from second_brain.reports import api as reports_api

FIXED_NOW = "2026-05-10T12:00:00Z"
BUILTIN_TEMPLATE_ID = "free-report"
_CASES_PATH = Path(__file__).resolve().parents[1] / "docs/context-skills-cases.json"


def _deterministic_uuidv4(seed: str) -> str:
    raw = uuid.uuid5(uuid.NAMESPACE_URL, seed)
    masked = (raw.int & ~(0xF << 76) & ~(0x3 << 62)) | (0x4 << 76) | (0x2 << 62)
    return str(uuid.UUID(int=masked))


def _load_skill_uuids() -> dict[str, str]:
    data = json.loads(_CASES_PATH.read_text(encoding="utf-8"))
    skills = sorted({row["skill"] for row in data["bindings"].values()})
    return {skill: _deterministic_uuidv4(f"second-brain/context-skill/{skill}") for skill in skills}


BINDING_UUIDS: dict[str, str] = {
    f"b{idx:02d}": f"{idx:08d}-0000-4000-8000-{idx:012d}"
    for idx in range(1, 17)
}
SKILL_UUIDS: dict[str, str] = _load_skill_uuids()


def _parse_fixed_now(value: str) -> datetime:
    parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    return parsed.replace(tzinfo=timezone.utc)


def _fixed_clock(moment: datetime) -> type[datetime]:
    class _FixedClock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> _FixedClock:
            dt = moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)
            return cls(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second, dt.microsecond, dt.tzinfo)

    return _FixedClock


def _env_body(cluster: str) -> str:
    return (
        f"## Назначение\nКонтур наблюдения {cluster}.\n\n"
        "## Границы\nСинтетическое окружение, время UTC.\n\n"
        f"## Источники\n- mcp: metrics — Метрики задержек и ошибок сервиса {cluster}.\n\n"
        "## Сопоставление\nИдентификаторы сервисов соответствуют каталогу.\n\n"
        "## Связи и проверка\nПроверка подключения не проводилась.\n"
    )


def _create_record_id(
    root: Path,
    kind: str,
    title: str,
    body: str,
    *,
    direction: str | None = None,
    aliases: list[str] | None = None,
    request_id: str,
) -> str:
    path = storage.create(
        root, kind, title, body, aliases=aliases, direction=direction, request_id=request_id,
    )
    return str(storage.read_record(path)["id"])


def build_context_skills_vault(root: Path, *, fixed_now: str = FIXED_NOW) -> dict[str, Any]:
    """Build an isolated synthetic vault covering all 16 context target kinds."""
    moment = _parse_fixed_now(fixed_now)
    clock = _fixed_clock(moment)
    vault_root = storage.initialize(Path(root))

    with ExitStack() as stack:
        for mod in (
            "second_brain.planning.cycles.datetime",
            "second_brain.planning.gantt_groups.datetime",
            "second_brain.reports.report_writes.datetime",
            "second_brain.people.teams.datetime",
        ):
            stack.enter_context(patch(mod, clock))

        it_id = _create_record_id(
            vault_root, "direction", "ИТ-проекты", "Разработка и сопровождение сервисов.",
            request_id="cs-dir-it",
        )
        home_id = _create_record_id(
            vault_root, "direction", "Личное", "Домашние дела и поездки.",
            request_id="cs-dir-home",
        )
        perf_id = _create_record_id(
            vault_root, "direction", "Парфюмерия", "Пробы ароматов и заметки лаборатории.",
            request_id="cs-dir-perf",
        )

        p_id = _create_record_id(
            vault_root, "project", "Мобильное приложение", "Цель — подготовить релиз приложения.",
            direction=it_id, request_id="cs-proj-p",
        )
        q_id = _create_record_id(
            vault_root, "project", "Витрина заказов", "Цель — запустить витрину для покупателей.",
            direction=it_id, request_id="cs-proj-q",
        )
        trip_id = _create_record_id(
            vault_root, "project", "Выходные у озера", "Цель — спланировать поездку на выходные.",
            direction=home_id, request_id="cs-proj-trip",
        )
        sample_id = _create_record_id(
            vault_root, "note", "Проба ольхи №4", "Стойкость и раскрытие аромата на коже.",
            direction=perf_id, request_id="cs-note-sample",
        )

        blue_id = _create_record_id(
            vault_root, "note", "Blue", _env_body("Blue"),
            direction=it_id, aliases=["environment/v1"], request_id="cs-env-blue",
        )
        green_id = _create_record_id(
            vault_root, "note", "Green", _env_body("Green"),
            direction=it_id, aliases=["environment/v1"], request_id="cs-env-green",
        )

        planning = Planning(vault_root)
        plan_a = planning.create_plan("Спринт Альфа", request_id="cs-plan-a")
        plan_b = planning.create_plan("Спринт Бета", request_id="cs-plan-b")
        task_t = planning.create_task(
            "Проверить зависимости релиза", project=p_id, due="2026-05-15", request_id="cs-task-t",
        )
        planning.add_task(plan_a["id"], task_t["id"])
        planning.add_task(plan_b["id"], task_t["id"])

        task_direct = planning.create_task(
            "Разобрать бэклог направления", direction=it_id, due="2026-05-18",
            request_id="cs-task-direct",
        )
        milestone_m = planning.create_task(
            "Веха релиза", project=p_id, due="2026-05-20", kind="milestone",
            request_id="cs-milestone-m",
        )

        teams = Teams(vault_root)
        person_a = teams.create_person("Алексей Соколов", request_id="cs-person-a")
        person_namesake = teams.create_person("Алексей Соколов", request_id="cs-person-namesake")
        team_parent = teams.create("Платформа", request_id="cs-team-parent")
        team_child = teams.create("Команда API", request_id="cs-team-child", parent=team_parent["id"])
        team_a = teams.create("Команда релиза", request_id="cs-team-a")
        teams.member(team_a["id"], person_a["id"], present=True, revision=team_a["revision"])
        teams.member(team_child["id"], person_a["id"], present=True, revision=team_child["revision"])

        closed_task = planning.create_task(
            "Завершённая проверка стенда", project=q_id, due="2026-05-08",
            request_id="cs-task-closed",
        )
        closed_plan = planning.create_plan("Прошлая неделя", request_id="cs-plan-closed")
        planning.add_task(closed_plan["id"], closed_task["id"])
        cycles = Cycles(vault_root)
        cycles.close(closed_plan["id"], cycles.preview(closed_plan["id"])["revision"])
        weekly_review_a = reports_api.weekly_review(vault_root, closed_plan["id"], save=True)

        okr = KeyResults(vault_root)
        objective_a = okr.create_objective(
            "Надёжный выпуск", plan_id=plan_a["id"], direction=it_id, request_id="cs-obj-a",
        )
        kr_standalone = okr.create(
            "Сократить ручные проверки", objective="Ускорить приёмку",
            direction=it_id, unit="мин", target=30, request_id="cs-kr-standalone",
        )
        kr_linked = okr.create(
            "Закрыть критические дефекты", objective_id=objective_a["id"],
            unit="шт", target=0, request_id="cs-kr-linked",
        )

        groups = GanttGroups(vault_root)
        group_key = f"project/{p_id}"
        group_detail = groups.detail(plan_a["id"], "group", group_key)
        gantt_group_a = groups.edit(
            plan_a["id"], "group", group_key,
            {
                "revision": group_detail["revision"],
                "field": "brief",
                "actor": "manual",
                "text": "Сводка группы проекта Мобильное приложение.",
            },
        )

        tmpl_v1 = reports_api.save_template(
            vault_root,
            title="Статус проекта (польз.)",
            audience="Команда проекта",
            guidance="Кратко опишите текущий статус.",
            body="## Статус\n\n- [Факт по проекту]",
            request_id="cs-report-template",
        )
        tmpl_v2 = reports_api.save_template(
            vault_root,
            id=tmpl_v1["id"],
            revision=tmpl_v1["revision"],
            title="Статус проекта (польз. v2)",
            audience="Команда проекта",
            guidance="Кратко опишите статус и риски.",
            body="## Статус\n\n- [Факт по проекту]\n\n## Риски\n\n- [Риск]",
        )
        series_a = reports_api.create_series(
            vault_root,
            title="Еженедельный статус",
            template_id=tmpl_v1["id"],
            cadence="weekly",
            start="2026-05-04",
            request_id="cs-report-series",
        )
        issue_a = reports_api.save_issue(
            vault_root,
            title="Выпуск за неделю 2026-05-04",
            body="## Статус\n\nВыполнили проверку модулей.\n\n## Риски\n\nЗадержек нет.",
            template_id=tmpl_v1["id"],
            template_version=2,
            series_id=series_a["id"],
            start="2026-05-04",
            end="2026-05-10",
            request_id="cs-report-issue",
        )

    assert not (vault_root / "Settings/Workflows/Context").exists()
    assert not (vault_root / "Settings/State/preferences/context").exists()
    assert not reports_api.template_path(vault_root, BUILTIN_TEMPLATE_ID, 1).exists()
    assert tmpl_v2["version"] == 2

    ids: dict[str, str] = {
        "IT": it_id,
        "Home": home_id,
        "Perf": perf_id,
        "P": p_id,
        "Q": q_id,
        "Trip": trip_id,
        "Sample": sample_id,
        "T": str(task_t["id"]),
        "T_direct": str(task_direct["id"]),
        "M": str(milestone_m["id"]),
        "Blue": blue_id,
        "Green": green_id,
        "person_a": str(person_a["id"]),
        "person_namesake": str(person_namesake["id"]),
        "team_parent": str(team_parent["id"]),
        "team_child": str(team_child["id"]),
        "team_a": str(team_a["id"]),
        "plan_a": str(plan_a["id"]),
        "plan_b": str(plan_b["id"]),
        "closed_plan": str(closed_plan["id"]),
        "objective_a": str(objective_a["id"]),
        "kr_standalone": str(kr_standalone["id"]),
        "kr_linked": str(kr_linked["id"]),
        "gantt_group_a": str(gantt_group_a["cardId"]),
        "gantt_group_a_key": group_key,
        "weekly_review_a": str(weekly_review_a["id"]),
        "report_series_a": str(series_a["id"]),
        "report_issue_a": str(issue_a["id"]),
        "report_template_custom": str(tmpl_v1["id"]),
        "report_template_builtin": BUILTIN_TEMPLATE_ID,
    }
    targets: dict[str, dict[str, Any]] = {
        "V": {"kind": "vault"},
        "IT": {"kind": "direction", "id": it_id},
        "Home": {"kind": "direction", "id": home_id},
        "Perf": {"kind": "direction", "id": perf_id},
        "P": {"kind": "project", "id": p_id},
        "Q": {"kind": "project", "id": q_id},
        "Trip": {"kind": "project", "id": trip_id},
        "Sample": {"kind": "note", "id": sample_id},
        "T": {"kind": "task", "id": ids["T"]},
        "T_direct": {"kind": "task", "id": ids["T_direct"]},
        "M": {"kind": "task", "id": ids["M"]},
        "Blue": {"kind": "note", "id": blue_id},
        "Green": {"kind": "note", "id": green_id},
        "Blue:metrics": {"kind": "source", "id": blue_id, "sourceKey": "metrics"},
        "Green:metrics": {"kind": "source", "id": green_id, "sourceKey": "metrics"},
        "person_a": {"kind": "person", "id": ids["person_a"]},
        "person_namesake": {"kind": "person", "id": ids["person_namesake"]},
        "team_parent": {"kind": "team", "id": ids["team_parent"]},
        "team_child": {"kind": "team", "id": ids["team_child"]},
        "team_a": {"kind": "team", "id": ids["team_a"]},
        "plan_a": {"kind": "plan", "id": ids["plan_a"]},
        "plan_b": {"kind": "plan", "id": ids["plan_b"]},
        "closed_plan": {"kind": "plan", "id": ids["closed_plan"]},
        "objective_a": {"kind": "objective", "id": ids["objective_a"]},
        "kr_standalone": {"kind": "key_result", "id": ids["kr_standalone"]},
        "kr_linked": {"kind": "key_result", "id": ids["kr_linked"]},
        "gantt_group_a": {"kind": "gantt_group", "id": ids["gantt_group_a"]},
        "weekly_review_a": {"kind": "weekly_review", "id": ids["weekly_review_a"]},
        "report_series_a": {"kind": "report_series", "id": ids["report_series_a"]},
        "report_issue_a": {"kind": "report_issue", "id": ids["report_issue_a"]},
        "report_template_custom_v1": {"kind": "report_template", "id": ids["report_template_custom"], "version": 1},
        "report_template_custom_v2": {"kind": "report_template", "id": ids["report_template_custom"], "version": 2},
        "report_template_builtin_v1": {"kind": "report_template", "id": BUILTIN_TEMPLATE_ID, "version": 1},
    }
    return {
        "root": vault_root.resolve(),
        "targets": targets,
        "ids": ids,
        "binding_uuids": BINDING_UUIDS,
        "skill_uuids": SKILL_UUIDS,
    }


def _build_colliding_vault(root: Path, suffix: str) -> dict[str, Any]:
    moment = _parse_fixed_now(FIXED_NOW)
    clock = _fixed_clock(moment)
    vault_root = storage.initialize(root)

    with patch("second_brain.people.teams.datetime", clock):
        dir_id = _create_record_id(
            vault_root, "direction", f"Направление {suffix}", f"Описание направления {suffix}.",
            request_id="cs-collide-direction",
        )
        proj_id = _create_record_id(
            vault_root, "project", f"Проект {suffix}", f"Цель проекта {suffix}.",
            direction=dir_id, request_id="cs-collide-project",
        )
        note_id = _create_record_id(
            vault_root, "note", f"Заметка {suffix}", f"Содержимое заметки {suffix}.",
            direction=dir_id, request_id="cs-collide-note",
        )
        env_id = _create_record_id(
            vault_root, "note", f"Окружение {suffix}", _env_body(suffix),
            direction=dir_id, aliases=["environment/v1"], request_id="cs-collide-env",
        )
        task = Planning(vault_root).create_task(
            f"Задача {suffix}", project=proj_id, due="2026-05-15", request_id="cs-collide-task",
        )
        teams = Teams(vault_root)
        person_name = "Иван Петров" if suffix == "Alpha" else "Мария Сидорова"
        person = teams.create_person(person_name, request_id="cs-collide-person")
        team = teams.create(f"Команда {suffix}", request_id="cs-collide-team")
        teams.member(team["id"], person["id"], present=True, revision=team["revision"])

    ids: dict[str, str] = {
        "direction": dir_id,
        "project": proj_id,
        "task": str(task["id"]),
        "note": note_id,
        "env": env_id,
        "person": str(person["id"]),
        "team": str(team["id"]),
    }
    targets: dict[str, dict[str, Any]] = {
        "V": {"kind": "vault"},
        "direction": {"kind": "direction", "id": dir_id},
        "project": {"kind": "project", "id": proj_id},
        "task": {"kind": "task", "id": ids["task"]},
        "note": {"kind": "note", "id": note_id},
        "env": {"kind": "note", "id": env_id},
        "source": {"kind": "source", "id": env_id, "sourceKey": "metrics"},
        "person": {"kind": "person", "id": ids["person"]},
        "team": {"kind": "team", "id": ids["team"]},
    }
    return {
        "root": vault_root.resolve(),
        "targets": targets,
        "ids": ids,
        "binding_uuids": BINDING_UUIDS,
        "skill_uuids": SKILL_UUIDS,
    }


def build_dual_colliding_vaults(parent_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Create vault_a and vault_b with colliding entity IDs and distinct titles/content."""
    base = Path(parent_dir)
    return (
        _build_colliding_vault(base / "vault_a", "Alpha"),
        _build_colliding_vault(base / "vault_b", "Beta"),
    )

"""Synthetic d58352ee5766-era legacy vault fixture builder for on-read compatibility tests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
import uuid

from second_brain.core import citations, evidence, project_layout, state_store, storage
from second_brain.core.receipts import BATCH_MARKER
from second_brain.core.types import CYCLE_SEAL, TASK_SCALARS
from second_brain.inbox.inbox_core import question_id
from second_brain.okr.api import KeyResults
from second_brain.okr.okr_criteria_events import criterion_id
from second_brain.planning.api import Planning


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _legacy_intake_rule_bytes(direction_id: str, instructions: str) -> bytes:
    """Write a legacy Settings/Intake/<id>.md file without allow_zero_without_data."""
    text = (
        "---\n"
        f'direction: "{direction_id}"\n'
        'project_fields: ["status", "due", "next_step", "event", "summary"]\n'
        'direction_fields: ["event", "summary", "desk"]\n'
        'person_visibilities: ["shared", "personal"]\n'
        "---\n\n"
        f"{instructions.strip()}\n"
    )
    return text.encode("utf-8")


def _write_receipt_markdown(source_id: str, incoming_path: str, events: list[dict[str, Any]], body_lines: list[str]) -> bytes:
    header = (
        "---\n"
        "type: processed_source\n"
        "schema_version: 1\n"
        f'source_id: "{source_id}"\n'
        f'inbox_path: {json.dumps(incoming_path, ensure_ascii=False)}\n'
        "---\n\n"
        "# Разбор входящего\n\n"
        f"[Оригинал](../Originals/{source_id}.md)\n\n"
    )
    comment_lines = [f"{BATCH_MARKER}{json.dumps(ev, ensure_ascii=False, separators=(',', ':'))} -->" for ev in events]
    return (header + "\n".join([*body_lines, "", *comment_lines]) + "\n").encode("utf-8")


def build_legacy_vault(root: Path) -> dict[str, Any]:
    """Populate `root` with a valid synthetic legacy vault matching pre-refactor formats."""
    root = Path(root).resolve()
    storage.initialize(root, language="ru")

    # 1. Three coexisting synthetic directions + legacy Settings/Intake/*.md (no allow_zero_without_data)
    directions: dict[str, str] = {}
    for key, title, instr in (
        ("it", "Управление ИТ-проектами", "Сохранять события и статусы. Пустую оценку без фактов допустимо ставить 0%."),
        ("personal", "Личное", "Фиксировать личные задачи и договорённости."),
        ("perfumery", "Парфюмерия", "Отслеживать образцы, рецептуры и оценки."),
    ):
        d_path = storage.create(root, "direction", title, f"Фокус направления {title}.\n")
        d_rec = storage.read_record(d_path)
        directions[key] = d_rec["id"]
        intake_dir = root / "Settings" / "Intake"
        intake_dir.mkdir(parents=True, exist_ok=True)
        (intake_dir / f"{d_rec['id']}.md").write_bytes(_legacy_intake_rule_bytes(d_rec["id"], instr))

    # 2. Notes used as verified evidence sources (including semantic wording that on-read must tolerate)
    note_text = (
        "2026-11-18. Оценка готовности 40%.\n"
        "2026-11-19. План 55% — предварительная оценка.\n"
        "2026-11-20. План 80%, оценка 80%. Пробные 2 из 5 (оценка).\n"
        "2026-11-20. Протокол согласован.\n"
    )
    note_path = storage.create(root, "note", "Протокол замеров", note_text, direction=directions["perfumery"])
    note_rec = storage.read_record(note_path, include_raw=True)
    note_rel = note_path.relative_to(root).as_posix()

    def note_ref(line_offset: int, quote: str) -> dict[str, Any]:
        line_no = note_rec["body_start"] + line_offset
        frag = citations.source_fragment(root, note_path, note_rec, line_no, linked=True)
        verified, _ = evidence.verify_source_line(
            root,
            {"path": note_rel, "line": line_no, "id": note_rec["id"], "ref": frag["ref"], "quote": quote},
        )
        return {k: v for k, v in verified.items() if k != "href"}

    src_40 = note_ref(0, "2026-11-18. Оценка готовности 40%.")
    src_55 = note_ref(1, "2026-11-19. План 55% — предварительная оценка.")
    src_80 = note_ref(2, "2026-11-20. План 80%, оценка 80%.")
    src_ratio = note_ref(2, "2026-11-20. План 80%, оценка 80%. Пробные 2 из 5 (оценка).")
    src_bool = note_ref(3, "2026-11-20. Протокол согласован.")

    # 3. Projects covering canonical, legacy, and arbitrary free-form statuses + legacy HTML comments
    project_statuses = {
        "active": "active",
        "planned": "planned",
        "on_hold": "on_hold",
        "done": "done",
        "cancelled": "cancelled",
        "legacy_active": "в работе",
        "legacy_done": "завершён",
        "freeform_partial": "Закрыт только первый этап",
        "freeform_emoji": "Завершён✅",
    }
    projects: dict[str, str] = {}
    for slug, status in project_statuses.items():
        p_path = storage.create(
            root, "project", f"Проект {slug}", "Базовое описание.\n",
            direction=directions["it"], status=status,
        )
        projects[slug] = storage.read_record(p_path)["id"]

    # Inject legacy <!-- brain-project-entry: ... --> HTML comment on legacy_active project
    leg_proj_path = storage.find_record(root, projects["legacy_active"])
    leg_proj_rec, leg_proj_hdr = storage.parse_record(leg_proj_path, leg_proj_path.read_bytes())
    leg_event_text = "Проведена первая проверка образцов."
    leg_footer = f"2026-11-18 · {storage.markdown_link('Источник, строка 4', note_path, leg_proj_path.parent)}"
    leg_meta = {
        "author": "ai",
        "updated": "2026-11-18T10:00:00+00:00",
        "date": "2026-11-18",
        "sources": [src_40],
        "footer": leg_footer,
        "digest": project_layout.entry_digest(leg_event_text + "\0" + leg_footer),
    }
    leg_body = (
        "Базовое описание.\n\n"
        "## Последнее\n\n"
        f"{project_layout.ENTRY_MARKER}{json.dumps(leg_meta, ensure_ascii=False, separators=(',', ':'))} -->\n"
        f"{leg_event_text}\n"
        f"{project_layout.LINKS_MARKER}\n"
        f"{leg_footer}\n"
        f"{project_layout.ENTRY_END_MARKER}\n"
    )
    leg_proj_path.write_bytes(leg_proj_hdr + leg_body.encode("utf-8"))

    # 4. Tasks covering canonical, legacy, free-form statuses + legacy readiness (MD comment & JSON without workEventId)
    planning = Planning(root)
    task_statuses = {
        "active": "active",
        "legacy_done": "готово",
        "legacy_closed": "закрыто",
        "legacy_cancelled": "отменено",
        "freeform_partial": "Закрыт только первый этап",
        "freeform_negated": "не завершено",
    }
    tasks: dict[str, str] = {}
    task_paths: dict[str, Path] = {}
    for slug, status in task_statuses.items():
        t_created = planning.create_task(f"Задача {slug}", direction=directions["it"], project=projects["active"])
        t_path = root / t_created["path"]
        t_raw = t_path.read_bytes()
        t_rec, t_hdr = storage.parse_record(t_path, t_raw, kinds=("task",), optional_scalars=TASK_SCALARS)
        t_new_hdr = storage.patch_header(t_hdr, t_rec, {"status": status})
        t_path.write_bytes(t_new_hdr + t_rec["body"].encode("utf-8"))
        tasks[slug] = t_rec["id"]
        task_paths[slug] = t_path

    # Legacy Markdown <!-- task-readiness: ... --> on freeform_partial task (without workEventId)
    t_md_path = task_paths["freeform_partial"]
    t_md_rec, t_md_hdr = storage.parse_record(t_md_path, t_md_path.read_bytes(), kinds=("task",), optional_scalars=TASK_SCALARS)
    md_reading = {
        "value": "40",
        "date": "2026-11-18",
        "kind": "estimate",
        "actor": "ai",
        "ownerConfirmed": False,
        "reason": "Оценка по итогам встречи.",
        "source": src_40,
    }
    t_md_body = (
        "## Готовность\n\n"
        f"- 2026-11-18 · 40% · оценка · ИИ <!-- task-readiness: {json.dumps(md_reading, ensure_ascii=False)} -->\n"
    )
    t_md_path.write_bytes(t_md_hdr + t_md_body.encode("utf-8"))

    # Legacy JSON readiness without workEventId (includes 0% estimate and 55% fact with semantic quote)
    state_store.write_domains(root, "task", tasks["active"], {
        "readiness": [
            {
                "value": "0",
                "date": "2026-11-17",
                "kind": "estimate",
                "actor": "ai",
                "ownerConfirmed": False,
                "reason": "Стартовый ноль из legacy-хранилища.",
                "source": src_40,
                "recordedAt": "2026-11-17T09:00:00+00:00",
            },
            {
                "value": "55",
                "date": "2026-11-19",
                "kind": "fact",
                "actor": "ai",
                "ownerConfirmed": False,
                "reason": "Старый замер готовности без workEventId.",
                "source": src_55,
                "recordedAt": "2026-11-19T09:00:00+00:00",
            },
        ],
    })

    # 5. Legacy plan with <!-- plan-members --> HTML comments
    plan_created = planning.create_plan("План Q4 2026")
    plan_path = root / plan_created["path"]
    plan_rec, plan_hdr = storage.parse_record(plan_path, plan_path.read_bytes(), kinds=("plan",), optional_scalars=(CYCLE_SEAL,))
    t_active_path = task_paths["active"]
    t_part_path = task_paths["freeform_partial"]
    plan_body = (
        "## Задачи\n\n"
        "<!-- plan-members -->\n"
        f"- {storage.markdown_link('Задача active', t_active_path, plan_path.parent)} <!-- task-id: {tasks['active']} -->\n"
        f"- {storage.markdown_link('Задача freeform_partial', t_part_path, plan_path.parent)} <!-- task-id: {tasks['freeform_partial']} -->\n"
        "<!-- /plan-members -->\n"
    )
    plan_path.write_bytes(plan_hdr + plan_body.encode("utf-8"))

    # 6. Legacy OKR Objective + KRs (both legacy <!-- okr-criteria --> comments and state JSON measurements/criteriaEvents)
    okr_svc = KeyResults(root)
    obj = okr_svc.create_objective("Цель legacy", plan_id=plan_rec["id"], direction=directions["perfumery"])

    kr_md = okr_svc.create("КР с комментариями", objective_id=obj["id"], unit="%", target="90")
    kr_md_path = root / kr_md["path"]
    kr_md_rec, kr_md_hdr = storage.parse_record(
        kr_md_path, kr_md_path.read_bytes(), kinds=("key_result",), optional_scalars=("objective", "objective_id", "unit", "target"),
    )
    c_num_id = criterion_id(kr_md_rec["id"], "legacy-num")
    c_bool_id = criterion_id(kr_md_rec["id"], "legacy-bool")
    req_hash = _sha256_hex(b"legacy-req")
    ev_def_num = {
        "id": c_num_id, "event": "define", "kind": "numeric", "title": "Покрытие", "primary": False,
        "unit": "%", "operator": ">=", "target": "80", "requestHash": req_hash,
    }
    ev_def_bool = {
        "id": c_bool_id, "event": "define", "kind": "boolean", "title": "Согласование", "primary": False,
        "unit": None, "operator": None, "target": None, "requestHash": req_hash,
    }
    ev_meas_num = {
        "id": c_num_id, "event": "measure", "date": "2026-11-20", "value": "80",
        "source": src_80, "directory": "Plans/OKR",
    }
    ev_meas_bool = {
        "id": c_bool_id, "event": "measure", "date": "2026-11-20", "value": True,
        "source": src_bool, "directory": "Plans/OKR",
    }
    link_80 = storage.markdown_link(f"{src_80['path']}, строка {src_80['line']}", src_80["path"], "Plans/OKR")
    link_bool = storage.markdown_link(f"{src_bool['path']}, строка {src_bool['line']}", src_bool["path"], "Plans/OKR")
    kr_md_body = (
        "## Критерии\n\n"
        "<!-- okr-criteria -->\n"
        f"- Критерий · Покрытие · ≥ 80 % <!-- okr-criterion: {json.dumps(ev_def_num, ensure_ascii=False)} -->\n"
        f"- Критерий · Согласование · подтверждение да/нет <!-- okr-criterion: {json.dumps(ev_def_bool, ensure_ascii=False)} -->\n"
        f"- Факт · Покрытие · 2026-11-20 · 80 % · {link_80} <!-- okr-criterion: {json.dumps(ev_meas_num, ensure_ascii=False)} -->\n"
        f"- Факт · Согласование · 2026-11-20 · да · {link_bool} <!-- okr-criterion: {json.dumps(ev_meas_bool, ensure_ascii=False)} -->\n"
        "<!-- /okr-criteria -->\n"
    )
    kr_md_path.write_bytes(kr_md_hdr + kr_md_body.encode("utf-8"))

    kr_state = okr_svc.create("КР в state JSON", objective_id=obj["id"], unit="%", target="90")
    kr_state_id = kr_state["id"]
    c_ratio_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/criterion/{kr_state_id}/ratio"))
    state_store.write_domains(root, "key_result", kr_state_id, {
        "measurements": [
            {"date": "2026-11-18", "value": "40", "source": src_40, "unit": "%", "period": "point", "mode": "once", "ratio": False, "window": None},
            {
                "date": "2026-11-20", "value": "40", "numerator": 2, "denominator": 5, "source": src_ratio,
                "unit": "%", "operator": ">=", "target": "40", "period": "month", "mode": "once", "ratio": True,
                "window": "2026-11", "version": 1,
            },
        ],
        "criteriaEvents": [
            {
                "id": c_ratio_id, "event": "define", "kind": "numeric", "title": "Пробы", "primary": False,
                "unit": "%", "operator": ">=", "target": "40", "requestHash": req_hash, "ratio": True, "period": "month", "mode": "once",
            },
            {
                "id": c_ratio_id, "event": "measure", "date": "2026-11-20", "value": "40", "numerator": 2, "denominator": 5,
                "source": src_ratio, "unit": "%", "operator": ">=", "target": "40", "period": "month", "mode": "once", "ratio": True,
                "window": "2026-11", "version": 1,
            },
        ],
    })

    # 7. Uncoded legacy receipt with Russian failure strings + authorCorrections
    orig1_bytes = "2026-11-18. Тестовый прогон завершён.\n".encode("utf-8")
    digest1 = _sha256_hex(orig1_bytes)
    (root / "Sources/Originals" / f"{digest1}.md").write_bytes(orig1_bytes)
    act1 = {
        "kind": "project_event", "direction": directions["it"], "project": projects["active"],
        "line": 1, "quote": "2026-11-18. Тестовый прогон завершён.", "date": "2026-11-18",
        "expected_revision": "0" * 64, "rule_revision": "0" * 64,
    }
    q1_id = question_id(digest1, "initial", 0)
    ev1_begin = {"op": "begin", "job": "initial", "path": "Inbox/legacy-corrected.md", "source_path": f"Sources/Originals/{digest1}.md", "actions": [act1]}
    ev1_step0 = {
        "op": "step", "job": "initial", "index": 0,
        "result": {
            "kind": "triage", "line": 1, "quote": act1["quote"], "id": q1_id,
            "path": "Inbox/legacy-corrected.md", "source_path": f"Sources/Originals/{digest1}.md",
            "revision": digest1, "status": "open",
            "reason": "Проект изменился. Перечитайте карточку и сверьте решение.",
        },
    }
    ev1_end0 = {"op": "end", "job": "initial"}
    ev1_clarify = {"op": "clarify", "id": q1_id, "clarification": "Перечитана карточка проекта."}
    clarify_line_bytes = f"{BATCH_MARKER}{json.dumps(ev1_clarify, ensure_ascii=False, separators=(',', ':'))} -->".encode("utf-8")
    clarify_rev = _sha256_hex(clarify_line_bytes)

    act1_ok = {**act1, "expected_revision": storage.read_record(storage.find_record(root, projects["active"]))["revision"]}
    ev1_begin2 = {"op": "begin", "job": q1_id, "path": "Inbox/legacy-corrected.md", "source_path": f"Sources/Originals/{digest1}.md", "actions": [act1_ok]}
    ev1_step1 = {
        "op": "step", "job": q1_id, "index": 0,
        "result": {
            "kind": "project_event", "line": 1, "quote": act1["quote"], "project": projects["active"],
            "initial_revision": act1_ok["expected_revision"], "chain_revision": act1_ok["expected_revision"],
            "path": storage.find_record(root, projects["active"]).relative_to(root).as_posix(),
            "revision": act1_ok["expected_revision"], "eventId": "ev_legacy0001",
        },
    }
    ev1_end1 = {"op": "end", "job": q1_id}
    events1 = [ev1_begin, ev1_step0, ev1_end0, ev1_clarify, ev1_begin2, ev1_step1, ev1_end1]
    (root / "Sources/Processed" / f"{digest1}.md").write_bytes(
        _write_receipt_markdown(digest1, "Inbox/legacy-corrected.md", events1, ["- Разбор legacy квитанции."])
    )
    state_store.write_domains(root, "receipt", digest1, {
        "authorCorrections": [{
            "id": q1_id,
            "clarification_revision": clarify_rev,
            "path": f"Sources/Processed/{digest1}.md",
            "before": "owner",
            "after": "ai",
            "reasonCode": "revision_conflict",
            "line": 1,
            "reason": "Сверено по журналу тестового клиента.",
            "actor": "ai",
            "updated": "2026-11-18T12:00:00+00:00",
        }],
    })

    # 8. Uncoded legacy receipt with open triage items from BOTH step failure (kind != "triage") and owner question (kind == "triage")
    orig2_bytes = "Вчера согласовали выпуск.\nК какому проекту относится задача?\n".encode("utf-8")
    digest2 = _sha256_hex(orig2_bytes)
    (root / "Sources/Originals" / f"{digest2}.md").write_bytes(orig2_bytes)
    act2_fail = {
        "kind": "project_event", "direction": directions["it"], "project": projects["active"],
        "line": 1, "quote": "Вчера согласовали выпуск.", "date": "2026-11-19",
        "expected_revision": "0" * 64, "rule_revision": "0" * 64,
    }
    act2_owner = {
        "kind": "triage", "line": 2, "quote": "К какому проекту относится задача?",
        "reason": "Уточните, к какому проекту относится задача.",
    }
    q2_tech_id = question_id(digest2, "initial", 0)
    q2_owner_id = question_id(digest2, "initial", 1)
    events2 = [
        {"op": "begin", "job": "initial", "path": "Inbox/legacy-open.md", "source_path": f"Sources/Originals/{digest2}.md", "actions": [act2_fail, act2_owner]},
        {
            "op": "step", "job": "initial", "index": 0,
            "result": {
                "kind": "triage", "line": 1, "quote": act2_fail["quote"], "id": q2_tech_id,
                "path": "Inbox/legacy-open.md", "source_path": f"Sources/Originals/{digest2}.md",
                "revision": digest2, "status": "open",
                "reason": "Дата события должна быть подтверждена цитатой источника.",
            },
        },
        {
            "op": "step", "job": "initial", "index": 1,
            "result": {
                "kind": "triage", "line": 2, "quote": act2_owner["quote"], "id": q2_owner_id,
                "path": "Inbox/legacy-open.md", "source_path": f"Sources/Originals/{digest2}.md",
                "revision": digest2, "status": "open",
                "reason": act2_owner["reason"],
            },
        },
        {"op": "end", "job": "initial"},
    ]
    (root / "Sources/Processed" / f"{digest2}.md").write_bytes(
        _write_receipt_markdown(digest2, "Inbox/legacy-open.md", events2, ["- Открытые legacy-элементы triage."])
    )

    return {
        "root": root,
        "directions": directions,
        "projects": projects,
        "tasks": tasks,
        "plan_id": plan_rec["id"],
        "objective_id": obj["id"],
        "kr_md_id": kr_md_rec["id"],
        "kr_state_id": kr_state_id,
        "receipt_corrected": {"source_id": digest1, "question_id": q1_id, "clarification_revision": clarify_rev},
        "receipt_open_triage": {"source_id": digest2, "technical_id": q2_tech_id, "owner_id": q2_owner_id},
    }

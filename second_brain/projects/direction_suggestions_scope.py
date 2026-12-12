"""Scope collection, active KR indexing, IDF weighting, and topic matching for work_suggestions."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import AbstractSet, Any

from ..core import storage
from . import direction_overview, project_membership
from ..okr import api as okr_api
from ..planning import api as planning
from ..core.text_utils import word_stems
from ..core.types import Record


GENERIC_WORK_STEMS = frozenset({
    "задач", "проект", "работ", "этап", "шаг", "план", "цел", "результат", "команд",
    "встреч", "созвон", "статус", "провер", "провест", "проведен", "сдела", "подготов", "обнов",
    "закры", "соглас", "обсуд", "решен", "вопрос", "список", "нужн", "надо", "нов",
    "текущ", "основн", "дополн", "общ", "перв", "втор", "след", "итог", "недел",
    "квартал", "месяц", "год", "ден", "срок", "дат", "оценк", "отчет", "дайджест",
    "объ", "объем", "вывод", "сравнительн", "успешн", "одн", "двух", "подтверд", "подтвержден",
    "заказчик", "сер", "сери", "полн", "час", "регулярн", "запуск", "подключен", "стенд",
    "task", "project", "work", "plan", "step", "goal", "result", "team", "meeting",
    "call", "status", "check", "update", "close", "agree", "review", "new", "next",
    "current", "main", "extra", "week", "quarter", "month", "year", "date", "report",
    "summary", "volume", "scope", "customer", "stakeholder", "series", "launch", "confirm",
})

PROJECT_INITIATIVE_RE = re.compile(
    r"(?:^|[\s«\"(])("
    r"пилот\w*|тестирован\w*|протестир\w*|внедрен\w*|внедр\w*|миграц\w*|мигрир\w*|"
    r"переезд\w*|перевод\w*|интеграц\w*|интегрир\w*|запуск\w*|запусти\w*|"
    r"разработ\w*|прототип\w*|исследован\w*|переход\w*|переключен\w*|оформ\w*\s+проект\w*|"
    r"старт\w*\s+(?:тест\w*|пилот\w*|работ\w*|сери\w*|проект\w*)|"
    r"начал\w*\s+(?:тест\w*|пилот\w*|разраб\w*|внедр\w*)|"
    r"pilot\w*|migrat\w*|rollout\w*|launch\w*|prototyp\w*|kickoff|poc\b"
    r")",
    re.I,
)


def topic_stems(text: str, *, exclude: AbstractSet[str] = frozenset()) -> set[str]:
    if not text:
        return set()
    out: set[str] = set()
    for stem in word_stems(text):
        is_short_code = (
            len(stem) == 2
            and stem.isascii()
            and any(c.isalpha() for c in stem)
            and any(c.isdigit() for c in stem)
        )
        if (len(stem) < 3 and not is_short_code) or stem.isdigit() or stem in GENERIC_WORK_STEMS or stem in exclude:
            continue
        out.add(stem)
    return out


def clean_suggested_title(text: str, max_len: int = 84) -> str:
    cleaned = re.sub(r"^\d{4}-\d{2}-\d{2}\s*[—–·:-]\s*", "", (text or "").strip())
    cleaned = re.sub(r"^Закрыто со стола:\s*", "", cleaned, flags=re.I)
    cleaned = cleaned.rstrip(".!?; ")
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len - 1].rstrip(" ,;:-") + "…"
    return cleaned or "Новый проект"


def topic_match(
    cand_stems: set[str],
    kr: dict[str, Any],
    *,
    title_stems: set[str] | None = None,
    require_core: bool = False,
    is_desk: bool = False,
    own_proj_stems: AbstractSet[str] = frozenset(),
) -> tuple[list[str], set[str]] | None:
    """Evaluate universal distinctive topic overlap while blocking cross-entity false positives."""
    distinctive_ov: list[str] = sorted(cand_stems & kr["distinctiveAll"])
    if not distinctive_ov:
        return None
    core_ov: set[str] = cand_stems & kr["distinctiveCore"]
    if require_core and not core_ov:
        return None
    cand_subjects: set[str] = cand_stems | set(own_proj_stems)
    foreign_hits: set[str] = cand_subjects & kr["foreignSubjects"]
    if foreign_hits and not core_ov:
        return None
    if own_proj_stems and not (set(own_proj_stems) & kr["coreStems"]) and not core_ov:
        return None
    if len(distinctive_ov) >= 2:
        return distinctive_ov, core_ov
    single = distinctive_ov[0]
    if single in kr["distinctiveCore"] and (
        len(single) >= 4 or (len(single) == 2 and single.isascii() and any(c.isdigit() for c in single))
    ):
        if is_desk:
            d_ctx = kr["distinctiveContext"]
            is_focused_subject = (
                (single in d_ctx and len(d_ctx) <= 2)
                if d_ctx
                else len(kr["distinctiveCore"]) <= 2
            )
            if is_focused_subject:
                return distinctive_ov, core_ov
        elif title_stems is None or single in title_stems:
            return distinctive_ov, core_ov
    return None


@dataclass
class SuggestionScope:
    directions: dict[str, tuple[Path, Record]]
    projects: dict[str, tuple[Path, Record]]
    project_cache: dict[str, dict[str, Any]]
    all_tasks: dict[str, tuple[Path, Record]]
    target_plans: dict[str, tuple[Path, Record]]
    all_active_plans: dict[str, tuple[Path, Record]]
    closed_plan_task_ids: set[str]
    planned_project_ids_by_plan: dict[str, set[str]]
    all_planned_task_ids: set[str]
    plan_kr_task_ids: dict[str, set[str]]
    dir_title_stems: dict[str, set[str]]
    plan_exclusions: dict[str, set[tuple[str, str]]]
    active_krs: list[dict[str, Any]] = field(default_factory=list)
    candidate_krs: list[dict[str, Any]] = field(default_factory=list)
    active_proj_stems_by_dir: dict[str | None, list[tuple[str, str, set[str]]]] = field(default_factory=dict)
    all_proj_title_stems: dict[str, set[str]] = field(default_factory=dict)
    shared_dir_stems: dict[str | None, set[str]] = field(default_factory=dict)


def collect_suggestion_scope(
    root: Path,
    *,
    direction: str | None,
    plan_id: str | None,
) -> SuggestionScope:
    scope = (direction,) if direction else None
    directions: dict[str, tuple[Path, Record]] = {}
    projects: dict[str, tuple[Path, Record]] = {}
    for path, record in storage.iter_records(root, direction_ids=scope):
        if record["type"] == "direction":
            directions[record["id"]] = (path, record)
        elif record["type"] == "project":
            projects[record["id"]] = (path, record)
    if direction and direction not in directions:
        raise ValueError("Указанное направление не найдено.")

    plan_svc = planning.Planning(root)
    project_cache: dict[str, dict[str, Any]] = {
        pid: {"id": pid, "title": rec["title"], "path": p.relative_to(root).as_posix()}
        for pid, (p, rec) in projects.items()
    }
    all_tasks: dict[str, tuple[Path, Record]] = {}
    for t_path, _, t_rec, _ in plan_svc.entries("task"):
        all_tasks[t_rec["id"]] = (t_path, t_rec)

    target_plans: dict[str, tuple[Path, Record]] = {}
    all_active_plans: dict[str, tuple[Path, Record]] = {}
    closed_plan_task_ids: set[str] = set()
    planned_project_ids_by_plan: dict[str, set[str]] = defaultdict(set)
    all_planned_task_ids: set[str] = set()
    plan_kr_task_ids: dict[str, set[str]] = defaultdict(set)

    for p_path, _, p_rec, _ in plan_svc.entries("plan"):
        closed_meta = planning.closed_metadata(p_rec)
        if closed_meta is not None:
            try:
                for f_row in planning.frozen_rows(p_rec, closed_meta):
                    if f_row.get("id"):
                        closed_plan_task_ids.add(str(f_row["id"]))
            except storage.ConflictError:
                pass
            continue
        all_active_plans[p_rec["id"]] = (p_path, p_rec)

    if plan_id is not None:
        p_path, _, p_rec, _ = plan_svc.find("plan", plan_id)
        if planning.closed_metadata(p_rec) is None:
            target_plans[p_rec["id"]] = (p_path, p_rec)
    else:
        target_plans = dict(all_active_plans)

    for pid, (_, p_rec) in all_active_plans.items():
        for tid in plan_svc.member_ids(p_rec):
            all_planned_task_ids.add(str(tid))
            if pid in target_plans:
                t_pair = all_tasks.get(tid)
                if t_pair:
                    t_proj = t_pair[1].get("project")
                    if isinstance(t_proj, str) and t_proj:
                        planned_project_ids_by_plan[pid].add(t_proj)
        if pid in target_plans:
            for inc in project_membership.included_projects(root, p_rec, project_cache):
                planned_project_ids_by_plan[pid].add(str(inc["id"]))

    dir_title_stems = {did: topic_stems(rec["title"]) for did, (_, rec) in directions.items()}
    plan_exclusions = {
        pid: {(str(d["kind"]), str(d["id"])) for d in planning.decisions(p_rec, root=root)}
        for pid, (_, p_rec) in target_plans.items()
    }

    return SuggestionScope(
        directions=directions,
        projects=projects,
        project_cache=project_cache,
        all_tasks=all_tasks,
        target_plans=target_plans,
        all_active_plans=all_active_plans,
        closed_plan_task_ids=closed_plan_task_ids,
        planned_project_ids_by_plan=planned_project_ids_by_plan,
        all_planned_task_ids=all_planned_task_ids,
        plan_kr_task_ids=plan_kr_task_ids,
        dir_title_stems=dir_title_stems,
        plan_exclusions=plan_exclusions,
    )


def collect_active_krs(
    root: Path,
    scope: SuggestionScope,
    *,
    direction: str | None,
) -> list[dict[str, Any]]:
    kr_svc = okr_api.KeyResults(root)
    all_objectives = {g["id"]: g for g in kr_svc.iter_objectives() if g["planId"] in scope.all_active_plans}
    objectives = {gid: g for gid, g in all_objectives.items() if g["planId"] in scope.target_plans}
    active_krs: list[dict[str, Any]] = []
    empty_excl: frozenset[tuple[str, str]] = frozenset()
    empty_stems: frozenset[str] = frozenset()

    for _, _, kr_rec, _ in kr_svc.entries():
        objective_id = kr_rec.get("objective_id")
        if not objective_id:
            continue
        any_goal = all_objectives.get(objective_id)
        if not any_goal:
            continue
        any_plan_id = str(any_goal["planId"])
        task_ids, _ = planning.membership(kr_rec["body"], root=root, record=kr_rec)
        task_id_set: set[str] = {str(t) for t in task_ids}
        scope.all_planned_task_ids.update(task_id_set)
        scope.plan_kr_task_ids[any_plan_id].update(task_id_set)

        goal = objectives.get(objective_id)
        if not goal:
            continue
        kr_dir: str | None = goal.get("direction")
        if direction and kr_dir != direction:
            continue
        kr_plan_id = str(goal["planId"])
        _, p_rec = scope.target_plans[kr_plan_id]
        excl_keys = scope.plan_exclusions.get(kr_plan_id, empty_excl)
        kr_excluded = (
            ("key_result", kr_rec["id"]) in excl_keys
            or ("objective", str(goal["id"])) in excl_keys
            or bool(kr_dir and ("group", "direction/" + kr_dir) in excl_keys)
        )
        ctx_proj_ids: set[str] = {
            str(ctx["id"]) for ctx in okr_api.context_projects(root, kr_rec, scope.project_cache)
        }
        for tid in task_id_set:
            t_pair = scope.all_tasks.get(tid)
            if t_pair:
                t_proj = t_pair[1].get("project")
                if isinstance(t_proj, str) and t_proj:
                    ctx_proj_ids.add(t_proj)
        scope.planned_project_ids_by_plan[kr_plan_id].update(ctx_proj_ids)

        cited: set[tuple[str, int]] = set()
        try:
            rows, _ = okr_api.read_ledger(kr_rec, root=root)
            for _, row in rows:
                src = row.get("source")
                if isinstance(src, dict) and src.get("id") and src.get("line"):
                    cited.add((src["id"], src["line"]))
            c_sources: list[tuple[Any, Any]] = []
            okr_api.read_criteria(kr_rec, root=root, source_lines=c_sources)
            for _, src in c_sources:
                if isinstance(src, dict) and src.get("id") and src.get("line"):
                    cited.add((src["id"], src["line"]))
        except (OSError, ValueError):
            pass
        for tid in task_id_set:
            t_pair = scope.all_tasks.get(tid)
            if not t_pair:
                continue
            try:
                for r_row in okr_api.read_readings(t_pair[1], root=root):
                    src = r_row.get("source")
                    if isinstance(src, dict) and src.get("id") and src.get("line"):
                        cited.add((src["id"], src["line"]))
            except (OSError, ValueError):
                pass

        dir_excl: AbstractSet[str] = scope.dir_title_stems.get(kr_dir, empty_stems) if kr_dir else empty_stems
        exclude_stems: set[str] = set(dir_excl) | topic_stems(str(goal["title"]))
        kr_title_stems = topic_stems(kr_rec["title"], exclude=exclude_stems)
        ctx_proj_stems: set[str] = set()
        for cpid in ctx_proj_ids:
            cproj = scope.projects.get(cpid)
            if cproj:
                ctx_proj_stems |= topic_stems(cproj[1]["title"], exclude=exclude_stems)
        kr_core_stems = kr_title_stems | ctx_proj_stems
        kr_task_stems: set[str] = set()
        for tid in task_id_set:
            t_pair = scope.all_tasks.get(tid)
            if t_pair:
                kr_task_stems |= topic_stems(t_pair[1]["title"], exclude=exclude_stems)
        kr_stems = kr_core_stems | kr_task_stems

        active_krs.append({
            "id": kr_rec["id"],
            "title": kr_rec["title"],
            "revision": kr_rec["revision"],
            "objectiveId": goal["id"],
            "objectiveTitle": goal["title"],
            "planId": kr_plan_id,
            "planTitle": p_rec["title"],
            "planRevision": p_rec["revision"],
            "direction": kr_dir,
            "excluded": kr_excluded,
            "taskIds": task_id_set,
            "contextProjectIds": ctx_proj_ids,
            "citedSources": cited,
            "coreStems": kr_core_stems,
            "contextStems": ctx_proj_stems,
            "taskStems": kr_task_stems,
            "stems": kr_stems,
        })

    scope.active_krs = active_krs
    return active_krs


def compute_kr_idf_and_subjects(
    scope: SuggestionScope,
    active_krs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    empty_stems: frozenset[str] = frozenset()
    active_proj_stems_by_dir: dict[str | None, list[tuple[str, str, set[str]]]] = defaultdict(list)
    all_proj_title_stems: dict[str, set[str]] = {}
    for pid, (_, p_rec) in scope.projects.items():
        did = p_rec.get("direction")
        dir_excl: AbstractSet[str] = scope.dir_title_stems.get(did, empty_stems) if did else empty_stems
        stems = topic_stems(p_rec["title"], exclude=dir_excl)
        all_proj_title_stems[pid] = stems
        if direction_overview.is_closed_project_status(p_rec.get("status")):
            continue
        if stems:
            active_proj_stems_by_dir[did].append((pid, p_rec["title"], stems))

    kr_df_by_dir: dict[str | None, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    kr_df_by_plan: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for kr in active_krs:
        did = kr["direction"]
        plan_id = kr["planId"]
        for s in kr["stems"]:
            kr_df_by_dir[did][s] += 1
            kr_df_by_plan[plan_id][s] += 1

    proj_df_by_dir: dict[str | None, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for did, rows in active_proj_stems_by_dir.items():
        for _, _, p_stems in rows:
            for s in p_stems:
                proj_df_by_dir[did][s] += 1

    shared_dir_stems: dict[str | None, set[str]] = {}
    for did in set(kr_df_by_dir) | set(proj_df_by_dir):
        shared = {s for s, cnt in kr_df_by_dir[did].items() if cnt >= 2}
        shared |= {s for s, cnt in proj_df_by_dir[did].items() if cnt >= 3}
        shared_dir_stems[did] = shared
    shared_plan_stems: dict[str, set[str]] = {
        plan_id: {s for s, cnt in counts.items() if cnt >= 3}
        for plan_id, counts in kr_df_by_plan.items()
    }

    for kr in active_krs:
        did = kr["direction"]
        shared = set(shared_dir_stems.get(did, empty_stems)) | shared_plan_stems.get(kr["planId"], empty_stems)
        kr["distinctiveCore"] = kr["coreStems"] - shared
        kr["distinctiveContext"] = kr["contextStems"] - shared
        kr["distinctiveAll"] = kr["stems"] - shared
        foreign: set[str] = set()
        for other in active_krs:
            if other["id"] != kr["id"] and other["direction"] == did:
                other_shared = set(shared_dir_stems.get(did, empty_stems)) | shared_plan_stems.get(other["planId"], empty_stems)
                foreign |= (other["coreStems"] - other_shared)
        for pid, _, p_stems in active_proj_stems_by_dir.get(did, ()):
            if pid not in kr["contextProjectIds"]:
                foreign |= (p_stems - shared)
        kr["foreignSubjects"] = foreign - kr["coreStems"]

    scope.active_proj_stems_by_dir = active_proj_stems_by_dir
    scope.all_proj_title_stems = all_proj_title_stems
    scope.shared_dir_stems = shared_dir_stems
    scope.candidate_krs = [kr for kr in active_krs if not kr["excluded"]]
    return scope.candidate_krs

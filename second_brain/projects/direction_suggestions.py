"""Candidate generation for project promotion and OKR KR linking (work_suggestions)."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import AbstractSet, Any

from ..core import brief, project_layout, state_store, storage
from ..project_records.api import visible_originals
from . import direction_overview
from .direction_activity import all_stream_events, validate_range
from .direction_suggestions_scope import (
    PROJECT_INITIATIVE_RE,
    SuggestionScope,
    clean_suggested_title,
    collect_active_krs,
    collect_suggestion_scope,
    compute_kr_idf_and_subjects,
    topic_match,
    topic_stems,
)
from ..core.types import Record
from ..work.api import task_is_inactive


def collect_direction_initiative_candidates(
    root: Path,
    scope: SuggestionScope,
    *,
    start: str | None,
    end: str | None,
) -> tuple[list[dict[str, Any]], dict[str, tuple[Path, Record, list[dict[str, Any]]]]]:
    project_candidates: list[dict[str, Any]] = []
    direction_streams: dict[str, tuple[Path, Record, list[dict[str, Any]]]] = {}
    empty_stems: frozenset[str] = frozenset()

    records: dict[Path, Any] = {}
    for did, (d_path, d_rec) in sorted(scope.directions.items(), key=lambda pair: pair[1][1]["title"].casefold()):
        desk, events = all_stream_events(root, d_path, d_rec, start=start, end=end)
        live_items: list[dict[str, Any]] = []
        for item in desk:
            if visible_originals(root, item["sources"], records):
                live_items.append({**item, "_kind": "desk"})
        for ev in events:
            prov = ev.get("provenance")
            if (isinstance(prov, dict) and prov.get("operation") == "promote_to_project") or ev.get("deskAction") == "closed":
                continue
            if ev.get("archiveId") or not visible_originals(root, ev["sources"], records):
                continue
            live_items.append({**ev, "_kind": "event"})
        direction_streams[did] = (d_path, d_rec, live_items)

        dir_excl: AbstractSet[str] = scope.dir_title_stems.get(did, empty_stems)
        enriched: list[tuple[int, dict[str, Any], set[str], bool]] = []
        for idx, item in enumerate(live_items):
            stems = topic_stems(str(item["text"]), exclude=dir_excl)
            has_cue = bool(PROJECT_INITIATIVE_RE.search(str(item["text"])))
            enriched.append((idx, item, stems, has_cue))

        used_indices: set[int] = set()
        seeds = sorted(
            enriched,
            key=lambda row: (row[1]["_kind"] != "desk", not row[3], -(len(row[2])), row[0]),
        )
        dir_rev = state_store.effective_revision(root, "direction", did, d_rec["revision"])
        for idx, seed_item, seed_stems, seed_cue in seeds:
            if idx in used_indices:
                continue
            related = [(idx, seed_item, seed_stems, seed_cue)]
            for other_idx, other_item, other_stems, other_cue in enriched:
                if other_idx == idx or other_idx in used_indices:
                    continue
                shared = seed_stems & other_stems
                if len(shared) >= 2 or (len(shared) == 1 and any(len(s) >= 5 for s in shared)):
                    related.append((other_idx, other_item, other_stems, other_cue))
            is_cluster = len(related) >= 2
            has_desk = any(r[1]["_kind"] == "desk" for r in related)
            if not seed_cue and not (is_cluster and (has_desk or len(related) >= 2)):
                continue
            cluster_stems: set[str] = set().union(*(r[2] for r in related))
            if any(
                len(cluster_stems & p_stems) >= 2
                or (len(p_stems) == 1 and p_stems <= cluster_stems and any(len(s) >= 5 for s in p_stems))
                for _, _, p_stems in scope.active_proj_stems_by_dir.get(did, ())
            ):
                continue
            for r_idx, _, _, _ in related:
                used_indices.add(r_idx)
            entry_ids = [r[1]["entryId"] for r in related if r[1].get("entryId")]
            desk_texts = [
                r[1]["text"] for r in related
                if r[1]["_kind"] == "desk" and not r[1].get("entryId")
            ]
            reasons: list[str] = []
            if any(r[3] for r in related):
                reasons.append("Обнаружен старт пилота, тестирования или проектной инициативы")
            if is_cluster:
                reasons.append(f"Связанные записи в направлении: {len(related)}")
            if has_desk:
                reasons.append("Есть открытый пункт в разделе «На столе»")
            signal = "high" if (is_cluster or (seed_cue and (has_desk or seed_item.get("date")))) else "medium"
            evidence_rows: list[dict[str, Any]] = []
            for _, it, _, _ in related[:5]:
                ev_row: dict[str, Any] = {
                    "field": it["_kind"],
                    "entryId": it.get("entryId"),
                    "date": it.get("date"),
                    "text": it["text"],
                    "path": it["path"],
                    "line": it["line"],
                }
                brief.clip_fields(ev_row, ("text",))
                evidence_rows.append(ev_row)
            project_candidates.append({
                "kind": "direction_initiative",
                "defaultScope": "offplan",
                "signal": signal,
                "directionId": did,
                "directionTitle": d_rec["title"],
                "directionRevision": dir_rev,
                "suggestedTitle": clean_suggested_title(str(seed_item["text"])),
                "entryIds": entry_ids,
                "deskTexts": desk_texts,
                "reasons": reasons,
                "evidence": evidence_rows,
            })

    return project_candidates, direction_streams


def collect_standalone_task_candidates(
    root: Path,
    scope: SuggestionScope,
    *,
    direction: str | None,
) -> list[dict[str, Any]]:
    project_candidates: list[dict[str, Any]] = []
    empty_stems: frozenset[str] = frozenset()
    standalone_by_dir: dict[str, list[tuple[str, Path, Record, set[str]]]] = defaultdict(list)

    for tid, (t_path, t_rec) in scope.all_tasks.items():
        if (
            t_rec.get("project")
            or task_is_inactive(t_rec)
            or tid in scope.all_planned_task_ids
            or tid in scope.closed_plan_task_ids
        ):
            continue
        t_dir = t_rec.get("direction")
        if direction and t_dir != direction:
            continue
        if t_dir and t_dir in scope.directions:
            dir_excl: AbstractSet[str] = scope.dir_title_stems.get(t_dir, empty_stems)
            standalone_by_dir[t_dir].append((tid, t_path, t_rec, topic_stems(t_rec["title"], exclude=dir_excl)))

    for did, rows in standalone_by_dir.items():
        if len(rows) < 2:
            continue
        used_t: set[str] = set()
        _, d_rec = scope.directions[did]
        for i, (tid, t_path, t_rec, stems) in enumerate(rows):
            if tid in used_t or not stems:
                continue
            group = [(tid, t_path, t_rec, stems)]
            shared_all: set[str] = set()
            for j in range(i + 1, len(rows)):
                o_id, o_path, o_rec, o_stems = rows[j]
                if o_id in used_t:
                    continue
                ov = stems & o_stems
                if len(ov) >= 2 or (len(ov) == 1 and any(len(s) >= 6 for s in ov)):
                    group.append((o_id, o_path, o_rec, o_stems))
                    shared_all.update(ov)
            if len(group) < 2:
                continue
            for g_id, _, _, _ in group:
                used_t.add(g_id)
            project_candidates.append({
                "kind": "standalone_tasks",
                "defaultScope": "offplan",
                "signal": "high" if len(group) >= 3 else "medium",
                "directionId": did,
                "directionTitle": d_rec["title"],
                "suggestedTitle": clean_suggested_title(t_rec["title"]),
                "taskIds": [g[0] for g in group],
                "tasks": [
                    {"id": g[0], "title": g[2]["title"], "path": g[1].relative_to(root).as_posix(), "due": g[2].get("due")}
                    for g in group[:5]
                ],
                "sharedTerms": sorted(shared_all)[:6],
                "reasons": [f"Обнаружены {len(group)} самостоятельные задачи одной темы вне планов"],
            })
    return project_candidates


def suggest_tasks_for_krs(
    root: Path,
    scope: SuggestionScope,
    *,
    direction: str | None,
    start: str | None,
    end: str | None,
) -> list[dict[str, Any]]:
    okr_candidates: list[dict[str, Any]] = []
    project_dirs = {pid: rec.get("direction") for pid, (_, rec) in scope.projects.items()}
    empty_stems: frozenset[str] = frozenset()
    empty_excl: frozenset[tuple[str, str]] = frozenset()

    for tid, (t_path, t_rec) in scope.all_tasks.items():
        if not t_rec.get("completed") and task_is_inactive(t_rec):
            continue
        if tid in scope.closed_plan_task_ids and tid not in scope.all_planned_task_ids:
            continue
        raw_completed = t_rec.get("completed")
        completed = raw_completed if isinstance(raw_completed, str) else None
        if completed and not (start and end and start <= completed <= end):
            continue
        raw_proj = t_rec.get("project")
        t_proj = raw_proj if isinstance(raw_proj, str) and raw_proj else None
        t_dir = t_rec.get("direction") or (project_dirs.get(t_proj) if t_proj else None)
        if direction and t_dir != direction:
            continue
        dir_excl: AbstractSet[str] = scope.dir_title_stems.get(t_dir, empty_stems) if isinstance(t_dir, str) else empty_stems
        t_stems = topic_stems(t_rec["title"], exclude=dir_excl)
        own_proj_stems: AbstractSet[str] = (
            (scope.all_proj_title_stems.get(t_proj, empty_stems) - scope.shared_dir_stems.get(t_dir, empty_stems))
            if t_proj
            else empty_stems
        )
        best: tuple[int, bool, list[str], dict[str, Any]] | None = None
        for kr in scope.candidate_krs:
            if tid in kr["taskIds"] or tid in scope.plan_kr_task_ids[kr["planId"]]:
                continue
            excl_keys = scope.plan_exclusions.get(kr["planId"], empty_excl)
            if ("task", tid) in excl_keys or (t_proj and ("group", "project/" + t_proj) in excl_keys):
                continue
            if kr["direction"] and t_dir and kr["direction"] != t_dir:
                continue
            in_ctx_proj = bool(t_proj and t_proj in kr["contextProjectIds"])
            if in_ctx_proj:
                overlap = sorted(t_stems & kr["stems"])
                score = 4 + len(overlap)
            else:
                matched = topic_match(t_stems, kr, own_proj_stems=own_proj_stems)
                if matched is None:
                    continue
                overlap, core_ov = matched
                score = len(overlap) + len(core_ov)
            if best is None or score > best[0]:
                best = (score, in_ctx_proj, overlap, kr)
        if best is None:
            continue
        _, in_ctx_proj, overlap, kr = best
        signal = "high" if (in_ctx_proj or len(overlap) >= 2) else "medium"
        reason = (
            "Задача принадлежит проекту, связанному с этим КР"
            if in_ctx_proj
            else f"Совпадение по теме с КР ({', '.join(overlap[:4])})"
        )
        row: dict[str, Any] = {
            "kind": "task",
            "suggestedAction": "link_task_to_kr",
            "signal": signal,
            "taskId": tid,
            "taskTitle": t_rec["title"],
            "taskPath": t_path.relative_to(root).as_posix(),
            "projectId": t_proj,
            "directionId": t_dir,
            "due": t_rec.get("due"),
            "krId": kr["id"],
            "krTitle": kr["title"],
            "krRevision": kr["revision"],
            "objectiveTitle": kr["objectiveTitle"],
            "planId": kr["planId"],
            "planTitle": kr["planTitle"],
            "matchReason": "context_project" if in_ctx_proj else "topic_overlap",
            "sharedTerms": overlap[:6],
            "reason": reason,
        }
        brief.clip_fields(row, ("taskTitle", "krTitle", "objectiveTitle"))
        okr_candidates.append(row)
    return okr_candidates


def suggest_projects_for_krs(
    root: Path,
    scope: SuggestionScope,
    *,
    direction: str | None,
) -> list[dict[str, Any]]:
    okr_candidates: list[dict[str, Any]] = []
    empty_stems: frozenset[str] = frozenset()
    empty_excl: frozenset[tuple[str, str]] = frozenset()

    records: dict[Path, Any] = {}
    for pid, (p_path, p_rec) in scope.projects.items():
        if direction_overview.is_closed_project_status(p_rec.get("status")):
            continue
        p_dir = p_rec.get("direction")
        if direction and p_dir != direction:
            continue
        p_excl: AbstractSet[str] = scope.dir_title_stems.get(p_dir, empty_stems) if p_dir else empty_stems
        title_stems = topic_stems(p_rec["title"], exclude=p_excl)
        brief_text = ""
        try:
            _, p_entries, _ = project_layout.parse_layout(p_rec, root=root)
            for e, _, _ in p_entries:
                if e["field"] == "brief" and e.get("text") and visible_originals(root, e["sources"], records):
                    brief_text = str(e["text"])
                    break
        except ValueError:
            pass
        p_stems = title_stems | topic_stems(brief_text, exclude=p_excl)
        best: tuple[int, list[str], dict[str, Any]] | None = None
        for kr in scope.candidate_krs:
            if pid in kr["contextProjectIds"] or pid in scope.planned_project_ids_by_plan[kr["planId"]]:
                continue
            if ("group", "project/" + pid) in scope.plan_exclusions.get(kr["planId"], empty_excl):
                continue
            if kr["direction"] and p_dir != kr["direction"]:
                continue
            matched = topic_match(p_stems, kr, title_stems=title_stems, require_core=True)
            if matched is None:
                continue
            overlap, core_ov = matched
            if not (title_stems & kr["distinctiveCore"]) and len(core_ov) < 2:
                continue
            score = len(overlap) + len(core_ov) + (1 if any(s in title_stems for s in overlap) else 0)
            if best is None or score > best[0]:
                best = (score, overlap, kr)
        if best is None:
            continue
        _, overlap, kr = best
        row: dict[str, Any] = {
            "kind": "project",
            "suggestedAction": "link_project_to_kr",
            "signal": "high" if len(overlap) >= 2 else "medium",
            "projectId": pid,
            "projectTitle": p_rec["title"],
            "projectPath": p_path.relative_to(root).as_posix(),
            "directionId": p_dir,
            "due": p_rec.get("due"),
            "krId": kr["id"],
            "krTitle": kr["title"],
            "krRevision": kr["revision"],
            "objectiveTitle": kr["objectiveTitle"],
            "planId": kr["planId"],
            "planTitle": kr["planTitle"],
            "planRevision": kr["planRevision"],
            "matchReason": "topic_overlap",
            "sharedTerms": overlap[:6],
            "reason": f"Внеплановый проект совпадает по теме с КР ({', '.join(overlap[:4])})",
        }
        brief.clip_fields(row, ("projectTitle", "krTitle", "objectiveTitle"))
        okr_candidates.append(row)
    return okr_candidates


def suggest_direction_items_for_krs(
    scope: SuggestionScope,
    direction_streams: dict[str, tuple[Path, Record, list[dict[str, Any]]]],
) -> list[dict[str, Any]]:
    okr_candidates: list[dict[str, Any]] = []
    empty_stems: frozenset[str] = frozenset()

    for did, (_, d_rec, live_items) in direction_streams.items():
        dir_krs = [kr for kr in scope.candidate_krs if kr["direction"] == did]
        if not dir_krs:
            continue
        d_excl: AbstractSet[str] = scope.dir_title_stems.get(did, empty_stems)
        for item in live_items:
            src_keys = {(s.get("id"), s.get("line")) for s in (item.get("sources") or ()) if isinstance(s, dict)}
            it_stems = topic_stems(str(item["text"]), exclude=d_excl)
            if not it_stems:
                continue
            best: tuple[int, list[str], dict[str, Any]] | None = None
            is_desk = item["_kind"] == "desk"
            for kr in dir_krs:
                if src_keys and src_keys.issubset(kr["citedSources"]):
                    continue
                matched = topic_match(it_stems, kr, is_desk=is_desk)
                if matched is None:
                    continue
                overlap, core_ov = matched
                if not is_desk and len(overlap) < 2:
                    continue
                score = len(overlap) + len(core_ov) + (1 if is_desk else 0)
                if best is None or score > best[0]:
                    best = (score, overlap, kr)
            if best is None:
                continue
            _, overlap, kr = best
            row: dict[str, Any] = {
                "kind": "direction_desk" if is_desk else "direction_event",
                "suggestedAction": "create_task_for_kr",
                "signal": "high" if len(overlap) >= 2 else "medium",
                "directionId": did,
                "directionTitle": d_rec["title"],
                "entryId": item.get("entryId"),
                "text": item["text"],
                "suggestedTaskTitle": clean_suggested_title(str(item["text"])),
                "date": item.get("date"),
                "path": item["path"],
                "line": item["line"],
                "krId": kr["id"],
                "krTitle": kr["title"],
                "krRevision": kr["revision"],
                "objectiveTitle": kr["objectiveTitle"],
                "planId": kr["planId"],
                "planTitle": kr["planTitle"],
                "matchReason": "topic_overlap",
                "sharedTerms": overlap[:6],
                "reason": f"Инициатива направления совпадает по теме с КР ({', '.join(overlap[:4])})",
            }
            brief.clip_fields(row, ("text", "suggestedTaskTitle", "krTitle", "objectiveTitle"))
            okr_candidates.append(row)
    return okr_candidates


def work_suggestions(
    root: str | Path,
    *,
    start: str | None = None,
    end: str | None = None,
    direction: str | None = None,
    plan_id: str | None = None,
    limit: int | None = 20,
) -> dict[str, Any]:
    """Detect candidates to promote into off-plan projects and unpackaged work matching existing active KRs."""
    start_val, end_val = validate_range(start, end, required=False)
    if limit is not None and (type(limit) is not int or not 1 <= limit <= 100):
        raise ValueError("Укажите limit от 1 до 100.")
    resolved_root = Path(root).expanduser().resolve()

    with storage.vault_lock(resolved_root, write=False):
        scope = collect_suggestion_scope(resolved_root, direction=direction, plan_id=plan_id)
        active_krs = collect_active_krs(resolved_root, scope, direction=direction)
        candidate_krs = compute_kr_idf_and_subjects(scope, active_krs)

        initiative_candidates, direction_streams = collect_direction_initiative_candidates(
            resolved_root, scope, start=start_val, end=end_val
        )
        standalone_candidates = collect_standalone_task_candidates(
            resolved_root, scope, direction=direction
        )
        project_candidates = [*initiative_candidates, *standalone_candidates]

        okr_candidates = [
            *suggest_tasks_for_krs(resolved_root, scope, direction=direction, start=start_val, end=end_val),
            *suggest_projects_for_krs(resolved_root, scope, direction=direction),
            *suggest_direction_items_for_krs(scope, direction_streams),
        ]

        project_candidates.sort(
            key=lambda c: (
                c["signal"] != "high",
                c["kind"] != "direction_initiative",
                str(c["directionTitle"] or "").casefold(),
                str(c["suggestedTitle"]).casefold(),
            )
        )
        okr_candidates.sort(
            key=lambda c: (
                c["signal"] != "high",
                c["kind"] != "task",
                str(c["planTitle"] or "").casefold(),
                str(c["krTitle"] or "").casefold(),
            )
        )

        return {
            "start": start_val,
            "end": end_val,
            "direction": direction,
            "planId": plan_id,
            "checkedPlanIds": sorted(scope.target_plans),
            "summary": {
                "projectCandidatesTotal": len(project_candidates),
                "okrCandidatesTotal": len(okr_candidates),
                "checkedPlanCount": len(scope.target_plans),
                "checkedKrCount": len(candidate_krs),
                "excludedKrCount": len(active_krs) - len(candidate_krs),
            },
            "projectCandidates": project_candidates[:limit],
            "okrCandidates": okr_candidates[:limit],
        }

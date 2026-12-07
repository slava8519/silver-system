"""Byte-budgeted MCP payload shaping for Inbox excerpts/rules and Plan/Gantt/Task views."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from . import mcp_budgets, mcp_compact

DEFAULT_PLAN_MAX_CHARS = 8800


def _clip_utf8(text: str, max_bytes: int) -> tuple[str, bool]:
    if len(text.encode("utf-8")) <= max_bytes:
        return text, False
    cut = text
    while len(cut.encode("utf-8")) > max(40, max_bytes - 4) and len(cut) > 16:
        cut = cut[: max(16, int(len(cut) * 0.78))]
    return cut.rstrip() + "…", True


def budget_inbox_excerpt(payload: Mapping[str, Any], *, max_chars: int = DEFAULT_PLAN_MAX_CHARS) -> dict[str, Any]:
    """Fit inbox_read/manage(read | original) response into max_chars while updating nextStart."""
    out = dict(payload)
    if mcp_budgets.json_utf8_bytes(out) <= max_chars:
        return out
    rows = list(out.get("lines") or ())
    if not rows:
        return out

    shell = {k: v for k, v in out.items() if k != "lines"}
    shell["lines"] = []
    shell["truncated"] = True
    shell["budgetTruncated"] = True
    shell["nextStart"] = int(rows[-1]["n"]) + 1
    used = mcp_budgets.json_utf8_bytes(shell)

    kept: list[dict[str, Any]] = []
    for idx, row in enumerate(rows):
        row_b = mcp_budgets.json_utf8_bytes(row) + (1 if idx > 0 else 0)
        if kept and used + row_b > max_chars:
            break
        kept.append(dict(row))
        used += row_b

    if len(kept) == 1 and used > max_chars:
        avail = max(80, max_chars - mcp_budgets.json_utf8_bytes(shell) - 40)
        clipped, did_clip = _clip_utf8(str(kept[0].get("text") or ""), avail)
        if did_clip:
            kept[0]["text"] = clipped
            out["lineTruncated"] = True

    out["lines"] = kept
    if len(kept) < len(rows):
        out["truncated"] = True
        out["budgetTruncated"] = True
        out["nextStart"] = int(kept[-1]["n"]) + 1
    return out


def budget_inbox_rules(
    page: Mapping[str, Any],
    *,
    compact: bool = True,
    direction_filter: str | None = None,
    max_chars: int | None = DEFAULT_PLAN_MAX_CHARS,
    offset: int = 0,
) -> dict[str, Any]:
    """Compact multi-direction routing rules list and keep response within max_chars."""
    raw_items = list(page.get("items") or ())
    total_matching = int(page.get("total") or len(raw_items))
    base_truncated = bool(page.get("truncated"))

    shrink_instructions = compact and direction_filter is None
    shaped: list[dict[str, Any]] = []
    for row in raw_items:
        item = dict(row)
        if shrink_instructions and isinstance(item.get("instructions"), str):
            full = item["instructions"]
            clipped = mcp_compact.clip_text(full, 240)
            if clipped != full:
                item["instructions"] = clipped
                item["instructionsTruncated"] = True
        shaped.append(item)

    if max_chars is None:
        return {
            "items": shaped,
            "total": len(shaped),
            "totalMatching": total_matching,
            "offset": offset,
            "truncated": base_truncated,
            **({"nextOffset": offset + len(shaped)} if base_truncated else {}),
        }

    shell: dict[str, Any] = {
        "items": [],
        "total": len(shaped),
        "totalMatching": total_matching,
        "offset": offset,
        "truncated": True,
        "nextOffset": offset + len(shaped),
        "budgetTruncated": True,
    }
    used = mcp_budgets.json_utf8_bytes(shell)
    kept: list[dict[str, Any]] = []
    budget_truncated = False
    for idx, item in enumerate(shaped):
        item_b = mcp_budgets.json_utf8_bytes(item) + (1 if idx > 0 else 0)
        if kept and used + item_b > max_chars:
            budget_truncated = True
            break
        kept.append(item)
        used += item_b

    truncated = base_truncated or budget_truncated or (offset + len(kept)) < total_matching
    out: dict[str, Any] = {
        "items": kept,
        "total": len(kept),
        "totalMatching": total_matching,
        "offset": offset,
        "truncated": truncated,
    }
    if truncated:
        out["nextOffset"] = offset + len(kept)
    if budget_truncated:
        out["budgetTruncated"] = True
    return out


def _shrink_objectives(objectives: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    compact_goals: list[dict[str, Any]] = []
    for goal in objectives:
        g_out: dict[str, Any] = {
            k: goal[k]
            for k in ("id", "direction", "directionTitle", "exclusion")
            if k in goal and goal[k] is not None
        }
        if isinstance(goal.get("title"), str):
            g_out["title"] = mcp_compact.clip_text(goal["title"], 90)
        prog = goal.get("progress")
        if isinstance(prog, dict) and prog.get("value") is not None:
            g_out["progress"] = prog["value"]
        results: list[dict[str, Any]] = []
        for res in goal.get("results") or ():
            r_out: dict[str, Any] = {
                k: res[k]
                for k in ("id", "status", "exclusion")
                if k in res and res[k] is not None
            }
            if isinstance(res.get("title"), str):
                r_out["title"] = mcp_compact.clip_text(res["title"], 75)
            r_prog = res.get("progress")
            if isinstance(r_prog, dict) and r_prog.get("value") is not None:
                r_out["progress"] = r_prog["value"]
            if "taskIds" in res and isinstance(res["taskIds"], list):
                r_out["tasksTotal"] = len(res["taskIds"])
            results.append(r_out)
        g_out["results"] = results
        compact_goals.append(g_out)
    return compact_goals


def _filter_plan_scope(
    objectives: list[dict[str, Any]],
    items: list[dict[str, Any]],
    *,
    direction: str | None,
    objective_id: str | None,
    result_id: str | None,
    project_id: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    filtered_goals = objectives
    if direction is not None:
        filtered_goals = [g for g in filtered_goals if g.get("direction") == direction]
    if objective_id is not None:
        filtered_goals = [g for g in filtered_goals if g.get("id") == objective_id]
    if result_id is not None:
        narrowed: list[dict[str, Any]] = []
        for g in filtered_goals:
            matches = [r for r in (g.get("results") or ()) if r.get("id") == result_id]
            if matches:
                narrowed.append({**g, "results": matches})
        filtered_goals = narrowed

    scoped_task_ids: set[str] | None = None
    if objective_id is not None or result_id is not None:
        scoped_task_ids = set()
        for g in filtered_goals:
            for r in g.get("results") or ():
                for tid in r.get("taskIds") or ():
                    scoped_task_ids.add(str(tid))

    filtered_items: list[dict[str, Any]] = []
    for item in items:
        if direction is not None and item.get("direction") != direction:
            continue
        if project_id is not None and item.get("project") != project_id:
            continue
        if scoped_task_ids is not None and str(item.get("id")) not in scoped_task_ids:
            continue
        filtered_items.append(item)
    return filtered_goals, filtered_items


def budget_plan_view(
    raw_view: Mapping[str, Any],
    *,
    direction: str | None = None,
    objective_id: str | None = None,
    result_id: str | None = None,
    project_id: str | None = None,
    include_objectives: bool | None = None,
    limit: int = 20,
    offset: int = 0,
    max_chars: int = DEFAULT_PLAN_MAX_CHARS,
) -> dict[str, Any]:
    """Filter, paginate, and byte-budget compact plan_read(view) so active plans stay <= max_chars."""
    compacted: dict[str, Any] = mcp_compact.compact_plan_view(raw_view)
    if raw_view.get("revision") is not None:
        compacted["revision"] = raw_view["revision"]

    raw_goals = list(compacted.get("objectives") or ())
    raw_items = list(compacted.get("items") or ())
    goals, items = _filter_plan_scope(
        raw_goals,
        raw_items,
        direction=direction,
        objective_id=objective_id,
        result_id=result_id,
        project_id=project_id,
    )

    show_goals = (offset == 0) if include_objectives is None else include_objectives
    out: dict[str, Any] = {
        k: v
        for k, v in compacted.items()
        if k not in ("objectives", "items", "gaps")
    }
    if show_goals:
        shrunk_goals = _shrink_objectives(goals)
        # Keep objectives within 45% of budget so items always have generous room
        goal_cap = int(max_chars * 0.45)
        kept_goals: list[dict[str, Any]] = []
        g_used = 0
        for idx, g in enumerate(shrunk_goals):
            gb = mcp_budgets.json_utf8_bytes(g) + (1 if idx > 0 else 0)
            if kept_goals and g_used + gb > goal_cap:
                break
            kept_goals.append(g)
            g_used += gb
        out["objectives"] = kept_goals
        out["objectivesTotal"] = len(goals)
        if len(kept_goals) < len(goals):
            out["objectivesTruncated"] = True
    else:
        out["objectivesTotal"] = len(goals)
        out["objectivesOmitted"] = True

    sliced = items[offset : offset + limit]
    probe_shell = {
        **out,
        "items": [],
        "total": len(sliced),
        "itemsTotal": len(items),
        "offset": offset,
        "truncated": True,
        "nextOffset": offset + len(sliced),
        "budgetTruncated": True,
    }
    used = mcp_budgets.json_utf8_bytes(probe_shell)
    kept_items: list[dict[str, Any]] = []
    budget_truncated = False
    for idx, item in enumerate(sliced):
        ib = mcp_budgets.json_utf8_bytes(item) + (1 if idx > 0 else 0)
        if kept_items and used + ib > max_chars:
            budget_truncated = True
            break
        kept_items.append(item)
        used += ib

    truncated = budget_truncated or (offset + len(kept_items)) < len(items)
    out["items"] = kept_items
    out["total"] = len(kept_items)
    out["itemsTotal"] = len(items)
    out["offset"] = offset
    out["truncated"] = truncated
    if truncated:
        out["nextOffset"] = offset + len(kept_items)
    if budget_truncated:
        out["budgetTruncated"] = True
    return out


def _waterfill_two_lists(
    base: dict[str, Any],
    key_a: str,
    list_a: Sequence[dict[str, Any]],
    key_b: str,
    list_b: Sequence[dict[str, Any]],
    *,
    max_chars: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    shell = {
        **base,
        key_a: [],
        key_b: [],
        f"{key_a}Total": len(list_a),
        f"{key_b}Total": len(list_b),
        "truncated": True,
        "budgetTruncated": True,
    }
    avail = max(400, max_chars - mcp_budgets.json_utf8_bytes(shell))
    kept_a: list[dict[str, Any]] = []
    kept_b: list[dict[str, Any]] = []
    used = 0
    idx_a = 0
    idx_b = 0
    # Alternate taking items from both lists so neither list starves the other
    while idx_a < len(list_a) or idx_b < len(list_b):
        progressed = False
        if idx_a < len(list_a):
            cand_a = list_a[idx_a]
            cb = mcp_budgets.json_utf8_bytes(cand_a) + (1 if kept_a else 0)
            if used + cb <= avail or (not kept_a and not kept_b):
                kept_a.append(cand_a)
                used += cb
                idx_a += 1
                progressed = True
        if idx_b < len(list_b):
            cand_b = list_b[idx_b]
            cb = mcp_budgets.json_utf8_bytes(cand_b) + (1 if kept_b else 0)
            if used + cb <= avail or (not kept_b and not kept_a):
                kept_b.append(cand_b)
                used += cb
                idx_b += 1
                progressed = True
        if not progressed:
            break
    trimmed = len(kept_a) < len(list_a) or len(kept_b) < len(list_b)
    return kept_a, kept_b, trimmed


def budget_work_suggestions(
    payload: Mapping[str, Any],
    *,
    max_chars: int = DEFAULT_PLAN_MAX_CHARS,
) -> dict[str, Any]:
    """Fit compact work_suggestions into max_chars using balanced water-filling across both candidate lists."""
    compacted: dict[str, Any] = mcp_compact.compact_work_suggestions(payload)
    if mcp_budgets.json_utf8_bytes(compacted) <= max_chars:
        return compacted
    proj_cands = list(compacted.get("projectCandidates") or ())
    okr_cands = list(compacted.get("okrCandidates") or ())
    base = {k: v for k, v in compacted.items() if k not in ("projectCandidates", "okrCandidates")}
    kept_p, kept_o, trimmed = _waterfill_two_lists(
        base, "projectCandidates", proj_cands, "okrCandidates", okr_cands, max_chars=max_chars,
    )
    out = {
        **base,
        "projectCandidates": kept_p,
        "okrCandidates": kept_o,
        "projectCandidatesTotal": len(proj_cands),
        "okrCandidatesTotal": len(okr_cands),
    }
    if trimmed:
        out["truncated"] = True
        out["budgetTruncated"] = True
    return out


def budget_unpackaged_activity(
    payload: Mapping[str, Any],
    *,
    max_chars: int = DEFAULT_PLAN_MAX_CHARS,
) -> dict[str, Any]:
    """Fit compact unpackaged_activity into max_chars while keeping summary and balanced items/openDesk."""
    compacted: dict[str, Any] = mcp_compact.compact_unpackaged_activity(payload)
    if mcp_budgets.json_utf8_bytes(compacted) <= max_chars:
        return compacted
    items = list(compacted.get("items") or ())
    desk = list(compacted.get("openDesk") or ())
    base = {k: v for k, v in compacted.items() if k not in ("items", "openDesk")}
    kept_i, kept_d, trimmed = _waterfill_two_lists(
        base, "items", items, "openDesk", desk, max_chars=max_chars,
    )
    out = {
        **base,
        "items": kept_i,
        "openDesk": kept_d,
        "itemsReturned": len(kept_i),
        "openDeskTotal": len(desk),
    }
    if trimmed:
        out["truncated"] = True
        out["budgetTruncated"] = True
    return out


def budget_paged_list(
    payload: Mapping[str, Any],
    *,
    list_key: str = "items",
    offset: int = 0,
    max_chars: int = DEFAULT_PLAN_MAX_CHARS,
) -> dict[str, Any]:
    """Fit any paginated {items, total, truncated} MCP response into max_chars with nextOffset."""
    out = dict(payload)
    if mcp_budgets.json_utf8_bytes(out) <= max_chars:
        return out
    rows = list(out.get(list_key) or ())
    if not rows:
        return out
    orig_total = int(out.get("total") or len(rows))
    orig_truncated = bool(out.get("truncated"))

    shell = {
        **{k: v for k, v in out.items() if k != list_key},
        list_key: [],
        "totalMatching": orig_total,
        "offset": offset,
        "truncated": True,
        "nextOffset": offset + len(rows),
        "budgetTruncated": True,
    }
    used = mcp_budgets.json_utf8_bytes(shell)
    kept: list[Any] = []
    budget_truncated = False
    for idx, row in enumerate(rows):
        rb = mcp_budgets.json_utf8_bytes(row) + (1 if idx > 0 else 0)
        if kept and used + rb > max_chars:
            budget_truncated = True
            break
        kept.append(row)
        used += rb

    truncated = orig_truncated or budget_truncated or (offset + len(kept)) < orig_total
    out[list_key] = kept
    out["total"] = len(kept)
    out["totalMatching"] = orig_total
    out["offset"] = offset
    out["truncated"] = truncated
    if truncated:
        out["nextOffset"] = offset + len(kept)
    if budget_truncated:
        out["budgetTruncated"] = True
    return out


def _compact_task_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = {
        k: entry[k]
        for k in ("id", "entryId", "date", "line", "manual", "author")
        if k in entry and entry[k] is not None
    }
    if isinstance(entry.get("text"), str):
        row["text"] = mcp_compact.clip_text(entry["text"], 260)
    if entry.get("sources"):
        row["sources"] = mcp_compact.compact_sources(entry["sources"])
    return row


def budget_task_show(
    detail: Mapping[str, Any],
    *,
    limit: int = 10,
    offset: int = 0,
    max_chars: int = DEFAULT_PLAN_MAX_CHARS,
) -> dict[str, Any]:
    """Compact and paginate task_show detail so full task inspection stays <= max_chars."""
    out: dict[str, Any] = {
        k: detail[k]
        for k in (
            "id", "title", "kind", "revision", "path", "project", "direction",
            "start", "due", "forecast", "completed", "baseline", "baselineLine",
            "dueLine", "forecastLine", "completedLine", "readiness", "resolution",
            "predecessors", "dependents", "manualEntries", "token",
        )
        if k in detail and detail[k] is not None
    }
    out["compact"] = True
    brief = detail.get("brief")
    if isinstance(brief, dict):
        out["brief"] = _compact_task_entry(brief)
    elif isinstance(brief, str):
        out["brief"] = mcp_compact.clip_text(brief, 360)

    for hist_key in ("scheduleHistory", "dueHistory"):
        hist = detail.get(hist_key)
        if isinstance(hist, list) and hist:
            out[hist_key] = hist[-5:]
            if len(hist) > 5:
                out[f"{hist_key}Total"] = len(hist)

    raw_latest = list(detail.get("latest") or ())
    latest_total = int(detail.get("latestTotal") or len(raw_latest))
    sliced = [_compact_task_entry(e) for e in raw_latest[offset : offset + limit]]

    probe_shell = {
        **out,
        "latest": [],
        "latestTotal": latest_total,
        "offset": offset,
        "truncated": True,
        "nextOffset": offset + len(sliced),
        "budgetTruncated": True,
    }
    used = mcp_budgets.json_utf8_bytes(probe_shell)
    kept: list[dict[str, Any]] = []
    budget_truncated = False
    for idx, entry in enumerate(sliced):
        eb = mcp_budgets.json_utf8_bytes(entry) + (1 if idx > 0 else 0)
        if kept and used + eb > max_chars:
            budget_truncated = True
            break
        kept.append(entry)
        used += eb

    truncated = budget_truncated or bool(detail.get("truncated")) or (offset + len(kept)) < latest_total
    out["latest"] = kept
    out["latestTotal"] = latest_total
    out["offset"] = offset
    out["truncated"] = truncated
    if truncated:
        out["nextOffset"] = offset + len(kept)
    if budget_truncated:
        out["budgetTruncated"] = True
    return out

"""Byte-budgeted MCP payload shaping for Inbox excerpts/rules and Plan/Gantt/Task views."""

from __future__ import annotations

from itertools import islice
from typing import Any, Iterable, Mapping, Sequence

from ...planning.api import filter_plan_scope, outline
from . import mcp_budgets, mcp_compact, mcp_compact_metrics

DEFAULT_PLAN_MAX_CHARS = 8800
clip_text = mcp_compact.clip_text
compact_project_gantt = mcp_compact.compact_project_gantt


def page_budget(compact: bool, max_chars: int | None) -> int | None:
    """Only opt-in compact pages inherit a byte budget. Explicit limits apply in either format."""
    return DEFAULT_PLAN_MAX_CHARS if compact and max_chars is None else max_chars


def budget_inbox_excerpt(payload: Mapping[str, Any], *, max_chars: int = DEFAULT_PLAN_MAX_CHARS) -> dict[str, Any]:
    """Fit complete lines first, then resume a long first line at its exact Unicode column."""
    out = dict(payload)
    if _fits(out, max_chars):
        return out
    rows = list(out.get("lines") or ())
    if not rows:
        _require_fit(out, max_chars)
        return out

    def page(count: int) -> dict[str, Any]:
        result = {**out, "lines": rows[:count], "budgetTruncated": True}
        if count < len(rows):
            result.update(truncated=True, nextStart=rows[count]["n"])
        return result

    # Full result already failed. Find the largest prefix with the cursor included.
    lo, hi = 0, len(rows) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _fits(page(mid), max_chars):
            lo = mid
        else:
            hi = mid - 1
    if lo:
        return page(lo)

    first = rows[0]
    text = first["text"]
    start = first.get("column", 1)

    def fragment(length: int) -> dict[str, Any]:
        row = {**first, "text": text[:length], "nextColumn": start + length}
        return {**page(1), "lineTruncated": True, "lines": [row]}

    lo, hi = 0, len(text) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _fits(fragment(mid), max_chars):
            lo = mid
        else:
            hi = mid - 1
    if not lo:
        raise ValueError("max_chars is too small for a line and its cursor.")
    return fragment(lo)


def budget_inbox_rules(
    page: Mapping[str, Any],
    *,
    compact: bool = False,
    direction_filter: str | None = None,
    max_chars: int | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    """Compact multi-direction routing rules list and keep response within max_chars."""
    max_chars = page_budget(compact, max_chars)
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
    _require_fit(out, max_chars)
    return out


def _include_readiness(row: dict[str, Any], progress: object) -> None:
    if not isinstance(progress, dict):
        return
    if progress.get("value") is not None:
        row["progress"] = progress["value"]
    for key in ("readinessBasis", "hasEstimates", "awaitingAcceptance", "closedMonths"):
        if progress.get(key):
            row[key] = progress[key]


def _shrink_objectives(objectives: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    compact_goals: list[dict[str, Any]] = []
    for goal in objectives:
        g_out: dict[str, Any] = {
            k: goal[k]
            for k in ("id", "direction", "directionTitle", "status", "exclusion")
            if k in goal and goal[k] is not None
        }
        if isinstance(goal.get("title"), str):
            g_out["title"] = mcp_compact.clip_text(goal["title"], 90)
        _include_readiness(g_out, goal.get("progress"))
        if goal.get("metrics"):
            g_out["metrics"] = [mcp_compact_metrics.compact_delivery_metric(m) for m in goal["metrics"]]
        results: list[dict[str, Any]] = []
        for res in goal.get("results") or ():
            r_out: dict[str, Any] = {
                k: res[k]
                for k in ("id", "status", "exclusion")
                if k in res and res[k] is not None
            }
            if isinstance(res.get("title"), str):
                r_out["title"] = mcp_compact.clip_text(res["title"], 75)
            r_out.update(mcp_compact_metrics.compact_kr_v21_fields(res))
            _include_readiness(r_out, res.get("progress"))
            if "taskIds" in res and isinstance(res["taskIds"], list):
                r_out["tasksTotal"] = len(res["taskIds"])
            results.append(r_out)
        g_out["results"] = results
        compact_goals.append(g_out)
    return compact_goals


def _fits(payload: dict[str, Any], max_chars: int | None) -> bool:
    return max_chars is None or mcp_budgets.json_utf8_bytes(payload) <= max_chars


def _require_fit(payload: dict[str, Any], max_chars: int | None) -> None:
    if not _fits(payload, max_chars):
        raise ValueError("max_chars is too small for one complete entry. Increase the UTF-8 byte budget.")


def budget_plan_view(
    raw_view: Mapping[str, Any],
    *,
    direction: str | None = None,
    objective_id: str | None = None,
    result_id: str | None = None,
    project_id: str | None = None,
    include_objectives: bool | None = None,
    objectives_offset: int | None = None,
    limit: int | None = 20,
    offset: int = 0,
    compact: bool = False,
    max_chars: int | None = None,
) -> dict[str, Any]:
    """Scope before paging. Explicit objectives_offset requests the separate goals stream."""
    max_chars = page_budget(compact, max_chars)
    goals, items = filter_plan_scope(
        list(raw_view.get("objectives") or ()), list(raw_view.get("items") or ()),
        direction=direction, objective_id=objective_id, result_id=result_id, project_id=project_id,
        hierarchy_recorded=raw_view.get("hierarchyRecorded", True),
    )
    goals_only = objectives_offset is not None
    if goals_only and include_objectives is False:
        raise ValueError("objectives_offset requires include_objectives.")
    show = goals_only or (include_objectives if include_objectives is not None else offset == 0)
    start = objectives_offset or 0
    selected = [] if goals_only else items[offset:None if limit is None else offset + limit]
    scoped = {**raw_view, "items": selected, "objectives": goals}
    view = mcp_compact.compact_plan_view(scoped) if compact else scoped
    base = {k: v for k, v in view.items() if k not in ("tree", "items", "objectives", "gaps")}
    if raw_view.get("revision") is not None:
        base["revision"] = raw_view["revision"]
    goal_rows = _shrink_objectives(goals) if compact else goals
    rows = view["items"]

    def page(count: int, n_goals: int) -> dict[str, Any]:
        out = {**base, "itemsTotal": len(items), "objectivesTotal": len(goals)}
        if show:
            out.update(objectives=goal_rows[start:start+n_goals], objectivesOffset=start)
            if start + n_goals < len(goals):
                out.update(objectivesTruncated=True, nextObjectivesOffset=start+n_goals)
        else:
            out["objectivesOmitted"] = True
        if goals_only:
            out["objectivesOnly"] = True
        else:
            out.update(items=rows[:count], offset=offset, total=count, pageSize=count,
                       totalMatching=len(items), truncated=offset+count < len(items))
            if out["truncated"]:
                out["nextOffset"] = offset+count
            if count < len(rows):
                out["budgetTruncated"] = True
            if not compact:
                out["tree"] = outline({"items": rows[:count], "objectives": goals if show else []})
        return out

    # Reserve one whole task before including optional goals. An explicit goals
    # page must advance even when the first goal needs the full byte budget.
    n = min(len(rows), 1)
    g = 0
    if show:
        end = len(goals) if not goals_only or limit is None else min(len(goals), start+limit)
        if max_chars is None:
            g = max(0, end-start)
        else:
            for i in range(start, end):
                if not _fits(page(n, g+1), max_chars):
                    break
                g += 1
            if goals_only and start < len(goals) and not g:
                _require_fit(page(0, 1), max_chars)
    if max_chars is None:
        return page(len(rows), g)
    while n < len(rows) and _fits(page(n+1, g), max_chars):
        n += 1
    result = page(n, g)
    _require_fit(result, max_chars)
    return result


def budget_columns(
    payload: Mapping[str, Any], keys: Sequence[str], *, offset: int, limit: int, max_chars: int | None,
) -> dict[str, Any]:
    """Page a stable round-robin stream. Count only complete records across all columns."""
    columns = {key: payload.get(key) or [] for key in keys}
    total = sum(len(rows) for rows in columns.values())
    stream = ((key, rows[i]) for i in range(max(map(len, columns.values())))
              for key, rows in columns.items() if i < len(rows))
    out: dict[str, Any] = {**payload, "offset": offset}
    for key, rows in columns.items():
        out[key] = []
        out[key + "Total"] = len(rows)

    def metadata(count: int, trimmed: bool = False) -> dict[str, Any]:
        result = {**out, "truncated": offset+count < total, "totalReturned": count}
        if result["truncated"]:
            result["nextOffset"] = offset+count
        if trimmed:
            result["budgetTruncated"] = True
        return result

    kept = 0
    for key, row in islice(stream, offset, offset+limit):
        out[key].append(row)
        if not _fits(metadata(kept+1, offset+kept+1 < total), max_chars):
            if not kept:
                _require_fit(metadata(1), max_chars)
                kept += 1
                break
            out[key].pop()
            return metadata(kept, True)
        kept += 1
    page = metadata(kept)
    _require_fit(page, max_chars)
    return page


def budget_work_suggestions(
    payload: Mapping[str, Any], *, max_chars: int | None = None,
    limit: int = 20, offset: int = 0, compact: bool = False,
) -> dict[str, Any]:
    """Return both candidate types with one cursor, before either list is truncated."""
    max_chars = page_budget(compact, max_chars)
    shaped = mcp_compact.compact_work_suggestions(payload) if compact else payload
    return budget_columns(shaped, ("projectCandidates", "okrCandidates"),
                          offset=offset, limit=limit, max_chars=max_chars)


def budget_offplan(
    payload: Mapping[str, Any], *, max_chars: int | None, limit: int | None, offset: int, compact: bool,
) -> dict[str, Any]:
    """Page projects and tasks separately so a large single project is still readable."""
    max_chars = page_budget(compact, max_chars)
    shaped = mcp_compact.compact_offplan_gantt(payload) if compact else dict(payload)
    keys = ("projects", "standaloneTasks", "items", "activeKeyResults", "directions", "activePlans", "standaloneResults")
    if limit is None and not offset and _fits(shaped, max_chars):
        return shaped
    shaped["projects"] = [{k: v for k, v in row.items() if k != "tasks"} for row in shaped["projects"]]
    shaped["tasksInItems"] = True
    if compact:
        for row in shaped["standaloneResults"]:
            # A single large result can exceed a page. Its links are pageable via okr_read.
            row["taskCount"] = len(row.pop("taskIds", ()))
            row["projectCount"] = len(row.pop("projectIds", ()))
    return budget_columns(shaped, keys, offset=offset, limit=limit or 10, max_chars=max_chars)


def budget_unpackaged_activity(
    payload: Mapping[str, Any], *, max_chars: int | None, compact: bool, limit: int, offset: int,
) -> dict[str, Any]:
    """Page open desk entries together with events without losing either tail."""
    max_chars = page_budget(compact, max_chars)
    shaped = mcp_compact.compact_unpackaged_activity(payload) if compact else payload
    return budget_columns(shaped, ("items", "openDesk"), offset=offset, limit=limit, max_chars=max_chars)


def budget_paged_list(
    payload: Mapping[str, Any],
    *,
    list_key: str = "items",
    offset: int = 0,
    max_chars: int | None = DEFAULT_PLAN_MAX_CHARS,
) -> dict[str, Any]:
    """Fit any paginated {items, total, truncated} MCP response into max_chars with nextOffset."""
    out = dict(payload)
    rows = list(out.get(list_key) or ())
    if out.get("truncated") and rows:
        out["nextOffset"] = offset + len(rows)
    if max_chars is None or _fits(out, max_chars):
        return out
    if not rows:
        _require_fit(out, max_chars)
        return out
    orig_total = int(out.get("totalMatching") or out.get(list_key + "Total") or out.get("total") or len(rows))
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
    _require_fit(out, max_chars)
    return out


def _compact_task_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = {
        k: entry[k]
        for k in ("id", "entryId", "date", "line", "manual", "author", "dateEvidence", "reportedOn", "reportedEvidence")
        if k in entry and entry[k] is not None
    }
    if isinstance(entry.get("text"), str):
        row["text"] = mcp_compact.clip_text(entry["text"], 260)
    if entry.get("sources"):
        row["sources"] = mcp_compact.compact_entry_sources(entry)
    return row


def budget_rows(
    header: Mapping[str, Any], rows: Iterable[dict[str, Any]], *,
    total: int, offset: int, requested: int, max_chars: int, operation: str = "task_history",
) -> dict[str, Any]:
    """Keep complete rows with all their evidence, or give a retryable budget error."""
    items: list[dict[str, Any]] = []

    def page(count: int) -> dict[str, Any]:
        end = offset + count
        out = {**header, "items": [], "offset": offset, "pageSize": count,
               "total": total, "totalMatching": total, "truncated": end < total}
        if end < total:
            out["nextOffset"] = end
        if count < requested:
            out["budgetTruncated"] = True
        return out

    # The envelope varies with the cursor, while previously measured item bytes stay fixed.
    used = 0
    for event in rows:
        used += mcp_budgets.json_utf8_bytes(event) + (1 if items else 0)
        needed = mcp_budgets.json_utf8_bytes(page(len(items) + 1)) + used
        if needed > max_chars:
            if not items:
                if needed > mcp_budgets.MAX_BUDGET_CHARS:
                    label = "Task history" if operation == "task_history" else operation
                    raise ValueError(f"{label} at offset {offset} exceeds the max_chars limit "
                                     f"of {mcp_budgets.MAX_BUDGET_CHARS} UTF-8 bytes for a single entry.")
                raise ValueError(f"One complete {operation} entry at offset {offset} requires "
                                 f"max_chars >= {needed} UTF-8 bytes.")
            break
        items.append(event)
    result = {**page(len(items)), "items": items}
    _require_fit(result, max_chars)
    return result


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
            "predecessors", "dependents", "manualEntries", "token", "historyHint",
        )
        if k in detail and detail[k] is not None
    }
    out["compact"] = True
    brief = detail.get("brief")
    if isinstance(brief, dict):
        out["brief"] = _compact_task_entry(brief)
    elif isinstance(brief, str):
        out["brief"] = mcp_compact.clip_text(brief, 360)

    histories = ("dueHistory", "scheduleHistory")
    for key in histories:
        out[key + "Total"] = detail.get(key + "Total", len(detail.get(key) or ()))

    raw_latest = list(detail.get("latest") or ())
    # all_entries also appends deletion markers for manual review. Only page live journal entries.
    latest_total = int(detail.get("latestTotal", len(raw_latest)))
    sliced = [_compact_task_entry(e) for e in raw_latest[offset : min(latest_total, offset + limit)]]

    def page(count: int) -> dict[str, Any]:
        end = offset + count
        result = {**out, "latest": sliced[:count], "latestTotal": latest_total,
                  "offset": offset, "truncated": end < latest_total}
        if end < latest_total:
            result["nextOffset"] = end
        if count < len(sliced):
            result["budgetTruncated"] = True
        return result

    # Show the newest date changes that fit, preserving both totals and at least
    # one journal entry when available. The journal cursor never pages the dates.
    count = min(1, len(sliced))
    for key in histories:
        preview = detail.get(key) or []
        for size in range(1, min(5, len(preview)) + 1):
            if not _fits({**page(count), key: preview[:size]}, max_chars):
                break
            out[key] = preview[:size]
    while count < len(sliced) and _fits(page(count + 1), max_chars):
        count += 1
    result = page(count)
    _require_fit(result, max_chars)
    return result

"""Shared CLI/MCP/Web projections, field contracts, and vault error helpers.

Interface layer module: imports domain packages only through ``<domain>.api``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from pathlib import Path
import sqlite3
from typing import Any, TypeVar

from ..core import api as core_api
from ..inbox import api as inbox_api
from ..okr import api as okr_api
from ..people import api as people_api
from ..planning import api as planning_api
from ..search import api as search_api
from ..vault import api as vault_api
from ..work import api as work_api

_T = TypeVar("_T")

PERSON_EDIT_FIELDS: tuple[str, ...] = tuple(getattr(
    people_api,
    "PERSON_EDIT_FIELDS",
    ("role", "focus", "contacts", "manager", "status", "aliases", "external_id", "name"),
))
TEAM_EDIT_FIELDS: tuple[str, ...] = tuple(getattr(
    people_api,
    "TEAM_EDIT_FIELDS",
    ("parent", "leads", "group_kind", "summary", "status", "aliases", "external_id", "name"),
))
TASK_DATE_FIELDS: tuple[str, ...] = tuple(getattr(work_api, "TASK_DATE_FIELDS", ("due", "forecast", "completed")))
RESOLUTION_STATUSES: tuple[str, ...] = tuple(getattr(
    core_api,
    "RESOLUTION_STATUSES",
    getattr(core_api, "RESOLUTIONS", ("measured", "accepted_by_stakeholder", "cancelled")),
))
GROUP_KINDS: tuple[str, ...] = tuple(core_api.GROUP_KINDS)
PLACEMENTS: tuple[str, ...] = tuple(people_api.PLACEMENTS)
DRAFT_STATUSES: tuple[str, ...] = tuple(core_api.DRAFT_STATUSES)
APPROVAL_MODES: tuple[str, ...] = tuple(core_api.APPROVAL_MODES)

_CRITERION_HISTORY_FIELDS = ("history", "baselineHistory", "targetHistory", "resolutionHistory")
_METRIC_CORE_KEYS = (
    "id", "resultId", "title", "shortLabel", "kind", "operator", "unit", "target",
    "acceptedOn", "period", "mode", "status", "window", "ratio", "proportional",
    "met", "confirmedMet", "confirmedWindow",
)
_METRIC_EXTRA_KEYS = ("weight", "ownerKey")
_SERIES_CRITERION_KEYS = (
    "id", "title", "shortLabel", "kind", "unit", "operator", "target", "baseTarget",
    "hasMonthOverride", "weight", "ratio", "proportional", "state", "met", "score", "acceptedOn",
)


def snake_to_camel(name: str) -> str:
    """Return the camelCase web spelling of a snake_case domain field."""
    head, *rest = name.split("_")
    return head + "".join(part[:1].upper() + part[1:] for part in rest)


PERSON_EDIT_WEB_FIELDS: dict[str, str] = {snake_to_camel(name): name for name in PERSON_EDIT_FIELDS}
TEAM_EDIT_WEB_FIELDS: dict[str, str] = {snake_to_camel(name): name for name in TEAM_EDIT_FIELDS}


def format_error(
    exc: BaseException,
    lang: str = "ru",
    *,
    translator: Callable[[str], str] | None = None,
) -> str:
    """Format an exception message for CLI/MCP responses in the active interface language."""
    text = str(exc) or exc.__class__.__name__
    if lang == "en" and translator is not None:
        text = translator(text)
    return text


def call_vault_op(fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    """Invoke a vault operation translating visibility and unknown errors consistently."""
    try:
        return fn(*args, **kwargs)
    except vault_api.OpLogVisibilityError as exc:
        raise ValueError(str(exc)) from exc
    except (ValueError, FileNotFoundError, OSError, sqlite3.Error, UnicodeError, TypeError):
        raise
    except Exception as exc:
        raise OSError(str(exc)) from exc


def extract_edit_fields(
    source: Mapping[str, Any],
    fields: Sequence[str],
    *,
    transform: Callable[[str, Any], Any] | None = None,
) -> dict[str, Any]:
    """Extract present fields from a CLI/MCP mapping with optional per-field transform."""
    return {
        key: (transform(key, source[key]) if transform is not None else source[key])
        for key in fields
        if key in source
    }


def record_summary(root: Path, path: Path, record: Mapping[str, Any]) -> dict[str, Any]:
    """Project a vault card into its standard list-row summary."""
    return {
        "id": record["id"],
        "type": record["type"],
        "title": record["title"],
        "direction": record["direction"],
        "path": path.relative_to(root).as_posix(),
    }


def list_cards(
    root: Path,
    *,
    direction: str | None = None,
    kind: str | None = None,
    match_raw: str | None = None,
    limit: int | None = None,
    offset: int | None = None,
    paginate: bool = True,
) -> dict[str, Any] | list[dict[str, Any]]:
    """List or paginate vault cards with shared direction/type/title-or-alias filtering."""
    match: str | None = None
    if match_raw is not None:
        match = core_api.normalize(match_raw.strip())
        if not match:
            raise ValueError("Укажите фрагмент названия или алиаса.")

    def candidates(records: Iterable[tuple[Path, Mapping[str, Any]]]) -> Iterator[dict[str, Any]]:
        for rec_path, rec in records:
            if (direction and rec["direction"] != direction) or (kind and rec["type"] != kind):
                continue
            if match and not any(match in core_api.normalize(name) for name in (rec["title"], *rec["aliases"])):
                continue
            yield record_summary(root, rec_path, rec)

    with search_api.optional(root, allow_sync=False) as db:
        if direction:
            parent = (
                core_api.read_record(core_api.find_record(root, direction))
                if db is None else search_api.find(db, direction)
            )
            if parent["type"] != "direction":
                raise ValueError("Для --direction требуется ID направления.")
        records: Iterable[tuple[Path, Mapping[str, Any]]] = (
            search_api.records(root, db, kind=kind, direction=direction)
            if db is not None else core_api.iter_records(root)
        )
        if paginate:
            result = core_api.page(candidates(records), limit or core_api.DEFAULT_LIMIT, offset or 0)
            for item in result["items"]:
                core_api.clip_fields(item, ("title",))
            return result
        return list(candidates(records))


def build_record_write_receipt(
    record: Mapping[str, Any],
    *,
    include_revision: bool = True,
    appended: bool = False,
    body_arg: str | None = None,
) -> dict[str, Any]:
    """Build the shared create/edit receipt for CLI and MCP record writes."""
    receipt: dict[str, Any] = {key: record[key] for key in ("id", "type", "title", "direction", "path")}
    if include_revision:
        receipt["revision"] = record["revision"]
    if appended:
        receipt.update(changed=record["changed"], line=record["line"])
    if record["type"] == "note" and isinstance(body_arg, str):
        saved = record["body"]
        receipt["bodyMatches"] = isinstance(saved, str) and (
            saved.replace("\r\n", "\n").replace("\r", "\n")
            == body_arg.replace("\r\n", "\n").replace("\r", "\n")
        )
    updates = record.get("projectUpdates")
    warnings = updates.get("warnings") if isinstance(updates, Mapping) else None
    if warnings:
        receipt["warnings"] = warnings
    return receipt


def compact_reading(
    reading: Mapping[str, Any] | None,
    *,
    compact_source_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Compact a Delivery Report metric reading, optionally preserving a compact source citation."""
    if not isinstance(reading, Mapping) or not reading:
        return None
    out: dict[str, Any] = {
        k: reading[k]
        for k in ("value", "date", "displayNote", "numerator", "denominator")
        if k in reading and reading[k] is not None
    }
    if compact_source_fn is not None and reading.get("source"):
        out["source"] = compact_source_fn(reading["source"])
    return out


def compact_trend_point(
    point: Mapping[str, Any],
    *,
    compact_source_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compact one Delivery Report trend point."""
    out: dict[str, Any] = {
        k: point[k]
        for k in ("month", "value", "date", "met", "displayNote", "unavailable")
        if k in point and point[k] is not None
    }
    if compact_source_fn is not None and point.get("source"):
        out["source"] = compact_source_fn(point["source"])
    return out


def compact_delivery_metric(
    metric: Mapping[str, Any],
    *,
    compact_source_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    include_extra_keys: bool = True,
    always_include_measurement: bool = False,
) -> dict[str, Any]:
    """Compact a Delivery Report metric entry for CLI and MCP."""
    keys = (*_METRIC_CORE_KEYS, *_METRIC_EXTRA_KEYS) if include_extra_keys else _METRIC_CORE_KEYS
    out: dict[str, Any] = {k: metric[k] for k in keys if k in metric and metric[k] is not None}
    if always_include_measurement or "measurement" in metric:
        out["measurement"] = compact_reading(metric.get("measurement"), compact_source_fn=compact_source_fn)
    if "trend" in metric and metric["trend"] is not None:
        out["trend"] = [compact_trend_point(p, compact_source_fn=compact_source_fn) for p in metric["trend"]]
    return out


def compact_month_series(
    series: Sequence[Mapping[str, Any]],
    *,
    compact_source_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Compact a Delivery Report v2.1 monthly criterion series."""
    out: list[dict[str, Any]] = []
    for entry in series:
        criteria: list[dict[str, Any]] = []
        for crit in entry.get("criteria") or ():
            item: dict[str, Any] = {k: crit[k] for k in _SERIES_CRITERION_KEYS if k in crit}
            if "measurement" in crit:
                item["measurement"] = compact_reading(crit["measurement"], compact_source_fn=compact_source_fn)
            if "resolution" in crit:
                res = crit["resolution"]
                item["resolution"] = (
                    {k: res[k] for k in ("status", "date") if k in res}
                    if isinstance(res, Mapping) and res else None
                )
            criteria.append(item)
        row: dict[str, Any] = {
            k: entry[k] for k in ("month", "state", "monthScore", "closed", "needsReview") if k in entry
        }
        row["criteria"] = criteria
        out.append(row)
    return out


def compact_kr_v21_fields(
    row: Mapping[str, Any],
    *,
    compact_source_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Extract compact v2.1 KR fields (`krKind`, `layoutBand`, `weight`, `closedMonths`, series, quarterMetrics)."""
    out: dict[str, Any] = {
        k: row[k] for k in ("krKind", "layoutBand", "weight", "closedMonths")
        if k in row and row[k] is not None
    }
    if "monthSeries" in row and row["monthSeries"] is not None:
        out["monthSeries"] = compact_month_series(row["monthSeries"], compact_source_fn=compact_source_fn)
    if "quarterMetrics" in row and row["quarterMetrics"] is not None:
        out["quarterMetrics"] = [
            compact_delivery_metric(m, compact_source_fn=compact_source_fn) for m in row["quarterMetrics"]
        ]
    return out


def okr_result_summary(record: Mapping[str, Any]) -> dict[str, Any]:
    """Project an OKR key-result card into its compact summary dict."""
    result: dict[str, Any] = {
        key: record[key]
        for key in ("id", "title", "objective", "objectiveId", "planId", "direction", "path", "unit", "target", "targetLine")
    }
    if record.get("exclusion"):
        result["exclusion"] = record["exclusion"]
    core_api.clip_fields(result, ("title", "objective", "unit"))
    return result


def okr_short_measurement(value: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Compact an OKR latest measurement with its source coordinates."""
    if value is None:
        return None
    source = value["source"]
    out: dict[str, Any] = {
        "value": value["value"],
        "date": value["date"],
        "source": {k: source[k] for k in ("path", "line", "unavailable") if k in source},
    }
    if value.get("displayNote") is not None:
        out["displayNote"] = value["displayNote"]
    return out


def okr_criterion_summary(item: Mapping[str, Any]) -> dict[str, Any]:
    """Drop criterion history arrays and clip long labels for paged criterion listings."""
    summary = {k: v for k, v in item.items() if k not in (*_CRITERION_HISTORY_FIELDS, "confirmation")}
    core_api.clip_fields(summary, ("title", "unit"))
    return summary


def okr_assessment_summary(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return criteriaMet / criteriaTotal summary counters for a key result."""
    return {"criteriaMet": record.get("criteriaMet"), "criteriaTotal": len(record.get("criteria", []))}


def project_okr_list(
    service: Any, *, direction: str | None = None, match_raw: str | None = None, limit: int, offset: int,
) -> dict[str, Any]:
    """Filter, paginate, and project key-result listings for CLI and MCP."""
    query = core_api.normalize((match_raw or "").strip())
    rows = (
        row for row in service.list(direction=direction)
        if any(query in core_api.normalize(row[k]) for k in ("title", "objective"))
    )
    page = core_api.page(rows, limit, offset)
    page["items"] = [
        {**okr_result_summary(r), "measurement": okr_short_measurement(r["measurement"])}
        for r in page["items"]
    ]
    return page


def project_okr_section(
    record: Mapping[str, Any], section: str, *, limit: int, offset: int, include_next_offset: bool = True,
) -> dict[str, Any]:
    """Project a paginated OKR detail section (`projects`, `criteria`, `tasks`, `history`)."""
    if section == "projects":
        page = core_api.page(record["contextProjects"], limit, offset)
        for project in page["items"]:
            core_api.clip_fields(project, ("title",))
        return {"id": record["id"], "path": record["path"], "revision": record["revision"], **page}
    if section == "criteria":
        page = core_api.page((okr_criterion_summary(c) for c in record["criteria"]), limit, offset)
        return {
            "id": record["id"], "path": record["path"], "revision": record["revision"],
            **okr_assessment_summary(record), **page,
        }
    if section in ("tasks", "history"):
        page = core_api.page(
            reversed(record["history"]) if section == "history" else record["tasks"], limit, offset,
        )
        if section == "tasks":
            rows = [
                {key: task[key] for key in ("id", "title", "path", "project", "missing") if key in task}
                for task in page["items"]
            ]
            for row in rows:
                core_api.clip_fields(row, ("title",))
            page["items"] = rows
        out: dict[str, Any] = {
            **okr_result_summary(record), **okr_assessment_summary(record),
            "revision": record["revision"], "measurement": record["measurement"],
            section: page["items"], section + "Total": page["total"],
            "projectsTotal": len(record["contextProjects"]), "truncated": page["truncated"],
        }
        if include_next_offset and page["truncated"]:
            out["nextOffset"] = offset + len(page["items"])
        return out
    raise ValueError("Parameter 'section' must be 'tasks', 'history', 'criteria', or 'projects'.")


def project_plan_tree(
    root: Path, plan_id: str, *, result_id: str | None = None, limit: int, offset: int,
) -> dict[str, Any]:
    """Project a plan outline tree with optional KR filter and clipped titles."""
    board = okr_api.KeyResults(root).board(plan_id)
    entries = planning_api.outline(board)
    if result_id is not None:
        entries = [e for e in entries if e["resultId"] == result_id]
        if not entries:
            raise ValueError("Результат не найден в этом плане.")
    page = core_api.page(entries, limit, offset)
    for row in page["items"]:
        core_api.clip_fields(row, ("title",))
    return {"plan": plan_id, "revision": board["plan"]["revision"], "historical": board["historical"], **page}


def project_gantt_metrics(
    root: Path, plan_id: str, *, as_of: str | None = None, metric_month: str | None = None,
    result_id: str | None = None, objective_id: str | None = None, limit: int, offset: int,
    strip_history: bool = True, clip_titles: bool = False, id_key: str = "plan",
    include_metric_month: bool = False,
) -> dict[str, Any]:
    """Project paged Gantt metrics for CLI (`gantt-metrics`) and MCP (`plan_read(metrics)`)."""
    view = planning_api.Gantt(root).view(plan_id, as_of=as_of, metric_month=metric_month)
    rows = [
        r for r in view["metrics"]
        if (not result_id or r["resultId"] == result_id)
        and (not objective_id or r["objectiveId"] == objective_id)
    ]
    if strip_history:
        history_set = set(_CRITERION_HISTORY_FIELDS)
        rows = [{k: v for k, v in r.items() if k not in history_set} for r in rows]
    page = core_api.page(rows, limit, offset)
    if clip_titles:
        for item in page["items"]:
            core_api.clip_fields(item, ("title",))
    out: dict[str, Any] = {id_key: plan_id, "revision": view["revision"], "historical": view["status"] == "closed"}
    if include_metric_month and "metricMonth" in view:
        out["metricMonth"] = view["metricMonth"]
    out.update(page)
    return out


def project_plans_page(
    root: Path, *, status: str | None = None, include_counts: bool = False,
    match_raw: str | None = None, limit: int, offset: int,
) -> dict[str, Any]:
    """Filter, paginate, and clip a plan-list response for CLI and MCP."""
    query = core_api.normalize((match_raw or "").strip())
    rows = planning_api.plan_list(root, status=status, include_counts=include_counts)
    page = core_api.page((item for item in rows if query in core_api.normalize(item["title"])), limit, offset)
    for item in page["items"]:
        core_api.clip_fields(item, ("title",))
    return page


def project_tasks_page(
    root: Path, *, project: str | None = None, direction: str | None = None,
    match_raw: str | None = None, limit: int, offset: int,
) -> dict[str, Any]:
    """Filter, paginate, and strip revisions from a task-list response for CLI and MCP."""
    query = core_api.normalize((match_raw or "").strip())
    rows = (
        item for item in planning_api.Planning(root).tasks()
        if (not project or item["project"] == project)
        and (not direction or item["direction"] == direction)
        and query in core_api.normalize(item["title"])
    )
    page = core_api.page(rows, limit, offset)
    for item in page["items"]:
        core_api.clip_fields(item, ("title",))
        item.pop("revision", None)
    return page


def project_person_show(
    root: Path, person_id: str, *, direction: str | None = None, personal: bool = False,
    include_history: bool = False, limit: int, offset: int, include_mcp_meta: bool = False,
) -> dict[str, Any]:
    """Load and project a person card's paged facts for CLI (`person`) and MCP (`people_read(show)`)."""
    card = people_api.People(root).detail(person_id, personal=personal)
    facts = (f for f in card["facts"] if not direction or f["direction"] == direction)
    page = core_api.page(facts, limit, offset)
    card["sharedSummary"] = people_api.People.shared_summary(page["items"])
    displayed: list[dict[str, Any]] = []
    for fact in page["items"]:
        item = dict(fact)
        if not include_history:
            item.pop("history", None)
        core_api.clip_fields(item, ("text", "quote"))
        displayed.append(item)
    out: dict[str, Any] = {**card, "facts": displayed, "total": page["total"], "truncated": page["truncated"]}
    if include_mcp_meta:
        out["personalIncluded"] = personal
        out["availability"] = "notChecked"
        if page["truncated"]:
            out["nextOffset"] = offset + len(displayed)
    return out


def dispatch_inbox_chunk_prepare(
    root: Path, *, path: str | None, start_line: int | None, window_size: int, overlap: int,
    direction: str | None, include_krs: bool, include_catalog: Any, max_chars: int,
    draft_id: str | None = None, generation: int | None = None,
) -> dict[str, Any]:
    """Dispatch prepare_chunk to either transactional draft staging or live Inbox."""
    if draft_id is not None:
        if generation is None:
            raise ValueError("Parameters 'draft_id' and 'generation' must be provided together.")
        return call_vault_op(
            vault_api.prepare_inbox_draft_chunk, root, draft_id=draft_id, generation=int(generation),
            path=path, start_line=start_line, window_size=window_size, overlap=overlap,
            direction=direction, include_krs=include_krs, include_catalog=include_catalog, max_chars=max_chars,
        )
    return inbox_api.prepare_chunk(
        root, path=path, start_line=start_line, window_size=window_size, overlap=overlap,
        direction=direction, include_krs=include_krs, include_catalog=include_catalog, max_chars=max_chars,
    )


def dispatch_inbox_chunk_apply(
    root: Path, *, chunk_id: str, actions: list[dict[str, Any]], default_context: bool = False,
    suggestions: list[dict[str, Any]] | None = None,
    draft_id: str | None = None, generation: int | None = None,
) -> dict[str, Any]:
    """Dispatch apply_chunk to either transactional draft staging or live Inbox."""
    if draft_id is not None:
        if generation is None:
            raise ValueError("Parameters 'draft_id' and 'generation' must be provided together.")
        return call_vault_op(
            vault_api.apply_inbox_draft_chunk, root, draft_id=draft_id, generation=int(generation),
            chunk_id=chunk_id, actions=actions, default_context=default_context, suggestions=suggestions,
        )
    return inbox_api.apply_chunk(
        root, chunk_id=chunk_id, actions=actions, default_context=default_context, suggestions=suggestions,
    )


def read_lines_excerpt(
    root: Path, path: str, start: int, end: int, *, numbered: bool, char_offset: int = 0,
) -> dict[str, Any]:
    """Read a line range via search.api with optional single-line char_offset slicing."""
    item = search_api.read_lines(root, path, start, end, numbered=numbered)
    if char_offset:
        if char_offset >= len(item["text"].partition("\n")[0]):
            raise ValueError("char_offset must point inside the first requested line.")
        item.update(text=item["text"][char_offset:], charOffset=char_offset)
    return item


def read_lines_batch(
    root: Path, parsed_items: Sequence[tuple[str, int, int, int]], *,
    numbered: bool, lang: str = "ru", format_error_fn: Callable[[BaseException, str], str] = format_error,
) -> dict[str, Any]:
    """Execute a validated batch of `(path, start, end, char_offset)` read requests."""
    results: list[dict[str, Any]] = []
    errors = 0
    for path, start, end, char_offset in parsed_items:
        try:
            results.append(read_lines_excerpt(root, path, start, end, numbered=numbered, char_offset=char_offset))
        except (ValueError, FileNotFoundError, OSError, UnicodeError) as exc:
            errors += 1
            results.append({"path": path, "start": start, "end": end, "error": format_error_fn(exc, lang)})
    return {"items": results, "total": len(results), "errors": errors}

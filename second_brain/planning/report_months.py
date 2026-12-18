"""Project dated work, journals and OKR checks onto one calendar quarter."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
import re
from typing import Any, Iterable, Mapping
from urllib.parse import quote

from ..core import storage
from ..core.citations import line_ref
from ..okr.api import KeyResults, resolve_observation_source, visible_snapshot
from ..work.api import task_is_inactive
from .cycle_snapshots import closed_metadata
from .gantt import Gantt
from .gantt_core import row_fields
from .gantt_metrics import plan_metrics
from .gantt_outcomes import task_due_at
from .report_outcomes import attach_task_dates, report_outcomes, report_transfers, task_schedule


Row = dict[str, Any]
Candidate = tuple[int, str, str, list[Row]]
_PREFIX = re.compile(r"^(?:(?:\d{2}\.\d{2}\.\d{4}|\d{4}-\d{2}-\d{2})[.:· —-]+|"
                     r"(?:\d+(?:\.[a-zа-яё]?\d+)+|заметка|note)\s*·\s*)+", re.I)
_OUTCOME = re.compile(r"^(?:сделано|результат|выполнено|завершено|done|result|completed)\s*[:·—]\s*", re.I)


def quarter_months(as_of: str) -> list[str]:
    day = storage.iso_date(as_of)
    if day is None:
        raise ValueError("Укажите дату отчёта в формате ГГГГ-ММ-ДД.")
    start = ((day.month - 1) // 3) * 3 + 1
    return [f"{day.year:04d}-{month:02d}" for month in range(start, start + 3)]


def _outcome_label(text: str) -> str:
    stripped = _PREFIX.sub("", " ".join(text.split()))
    return _PREFIX.sub("", _OUTCOME.sub("", stripped)) if _OUTCOME.match(stripped) else ""


def _default_day(view: Row, journals: dict[str, list[Row]], end: str, tasks: set[str]) -> str:
    metrics = list(_visible_metrics(view, report_outcomes(view, end, end), end))
    included = tasks | {p["taskId"] for m in metrics for p in m["points"] if not p["excluded"]}
    fields = ("start", "completed", "due", "forecast", "baseline", "previousDue", "dueChangedOn")
    dates: list[str] = [row[field] for row in view["items"] if row["id"] in included for field in fields
                        if storage.iso_date(row.get(field)) and (field != "completed" or row[field] <= end)]
    dates.extend(check["date"] for metric in metrics for check in metric.get("history", ())
                 if storage.iso_date(check.get("date")) and check["date"] <= end)
    for goal in view["objectives"]:
        for owner in (goal, *goal["results"]):
            decision = owner.get("outcome") or {}
            if owner.get("exclusion") and not (decision.get("previousDue") or decision.get("previousQuarter")):
                continue
            dates.extend(decision[key] for key in ("due", "previousDue", "changedOn", "completed")
                         if storage.iso_date(decision.get(key)))
    owners = tasks | {kr["id"] for goal in view["objectives"] if not goal.get("exclusion")
                      for kr in goal["results"] if not kr.get("exclusion")}
    dates.extend(row["date"] for identifier, entries in journals.items() if identifier in owners for row in entries
                 if storage.iso_date(row.get("date")) and row["date"] <= end and _outcome_label(row["text"]))
    quarter = quarter_months(end)
    if not dates or any(day[:7] in quarter for day in dates):
        return end
    # Prefer the nearest quarter with activity over presenting an unrelated empty quarter.
    earlier = [day for day in dates if day < end]
    return max(earlier) if earlier else (end if view["status"] == "closed" else min(dates))


def _source(ref: Mapping[str, Any]) -> Row:
    # Browser links must come from the citation verifier, never from Markdown attributes.
    out = {k: ref[k] for k in ("path", "line", "id", "quote", "ref", "section", "archivePlan", "unavailable") if k in ref}
    href = ref.get("href")
    if isinstance(href, str) and href.startswith(("/source/", "/original/")):
        out["href"] = href
    return out


def _visible_metrics(view: Row, outcomes: dict[str, Row], as_of: str) -> Iterable[Row]:
    """Reconstruct each displayed criterion at the cutoff without altering its Gantt history."""
    excluded = {kr["id"] for goal in view["objectives"] for kr in goal["results"]
                if goal.get("exclusion") or kr.get("exclusion")}
    for metric in view.get("metrics", ()):
        if metric["resultId"] in excluded or outcomes.get(metric["ownerKey"], {}).get("mode") == "deadline":
            continue
        current = metric.get("resolution") or {}
        decisions = metric.get("resolutionHistory") or ([current] if current else [])
        resolution: Row = next((r for r in reversed(decisions) if r["date"] <= as_of), {})
        if resolution.get("status") == "cancelled" or (metric.get("excluded") and current.get("status") != "cancelled"):
            continue
        selected = {**metric, "resolution": resolution}
        if resolution.get("status") == "accepted_by_stakeholder":
            if resolution.get("source") and not resolution["source"].get("unavailable"):
                selected["acceptedOn"] = resolution["date"]
            else:
                # Losing the citation does not undo the decision. Avoid presenting
                # the superseded reading as a current, confirmed failure.
                selected.update(history=[], measurement=None)
        for change in reversed(metric.get("targetHistory", ())):
            if datetime.fromisoformat(change["changedAt"]).astimezone().date().isoformat() <= as_of:
                break
            selected.update(target=change["fromTarget"], operator=change["fromOperator"])
        yield selected


def _metric_rows(metrics: Iterable[Row], as_of: str) -> dict[str, list[Row]]:
    grouped: dict[str, list[Row]] = defaultdict(list)
    for metric in metrics:
        history = metric.get("history") or ([metric["measurement"]] if metric.get("measurement") else [])
        latest = next((r for r in reversed(history) if r["date"] <= as_of), None)
        bases = metric.get("baselineHistory") or ([metric["baseline"]] if metric.get("baseline") else [])
        baseline = next((b["date"] for b in reversed(bases) if b["date"] <= as_of), None)
        if latest and baseline and latest["date"] < baseline:
            latest = None
        reading = None
        if latest and not (latest.get("source") or {}).get("unavailable"):
            refs = [_source(latest["source"])] if latest.get("source") else []
            reading = {"date": latest["date"], "value": latest["value"], "sources": refs}
        keys = ("id", "resultId", "objectiveId", "ownerKey", "title", "kind", "unit", "operator", "target")
        grouped[metric["ownerKey"]].append({**{k: metric.get(k) for k in keys}, "measurement": reading,
                                             **({"acceptedOn": metric["acceptedOn"]} if "acceptedOn" in metric else {})})
    return grouped


def _task_link(identifier: str, line: int, lines: list[str]) -> Row:
    ref = line_ref(lines[line - 1])
    return {"ref": ref, "kind": "task",
            "href": f"/source/{quote(identifier, safe='')}?kind=task&line={line}&ref={ref}#cited-line"}


def _journal(root: Path, record: Mapping[str, Any], path: Path, lines: list[str] | None = None) -> list[Row]:
    rows: list[Row] = row_fields(record, root=root, all_entries=True, with_lines=True)["latest"]
    cache: dict[Path, Any] = {}
    for row in rows:
        if row.get("sources") and _outcome_label(row["text"]):
            try:
                row["sources"] = [dict(resolve_observation_source(root, ref, records=cache))
                                  for ref in row["sources"]]
            except (OSError, ValueError):
                # The owner can review the original entry on the card. Do not
                # elevate a stale reference to a confirmed automatic result.
                row["sources"] = [{"unavailable": True}]
        if row.get("line"):
            row["cardSource"] = {"path": path.relative_to(root).as_posix(), "id": record["id"],
                                 "line": row["line"], "kind": record["type"]}
            if lines is not None:
                row["cardSource"].update(_task_link(record["id"], row["line"], lines))
    return rows


def _journals(gantt: Gantt, view: Row, tasks: dict[str, Row], snapshot: Row | None = None) -> dict[str, list[Row]]:
    if snapshot is not None:
        if "reportEvents" in snapshot:
            return dict(visible_snapshot(gantt.root, snapshot["reportEvents"]))
        saved = visible_snapshot(gantt.root, snapshot.get("groupJournals", {}).get("key_result", {}))
        return {key: value["latest"] for key, value in saved.items()}
    roots = {goal["id"] for goal in view["objectives"] if not goal.get("exclusion")}
    included = {kr["id"]: kr.get("revision") for goal in view["objectives"] if goal["id"] in roots
                for kr in goal["results"] if not kr.get("exclusion")}
    entries = {}
    if roots:
        for path, _, result, _ in KeyResults(gantt.root).entries(roots):
            if result["id"] in included:
                if included[result["id"]] != result["revision"]:
                    raise storage.ConflictError("КР изменился. Обновите отчёт.")
                entries[result["id"]] = _journal(gantt.root, result, path)
        if set(entries) != included.keys():
            raise storage.ConflictError("Изменился состав КР. Обновите отчёт.")
    if tasks:
        found = set()
        for path, raw, task, _ in gantt.planning.entries("task", set(tasks)):
            lines = raw.decode("utf-8").splitlines()
            identifier = task["id"]
            row = tasks[identifier]
            if task["revision"] != row["revision"] or path.relative_to(gantt.root).as_posix() != row["path"]:
                raise storage.ConflictError("Работа изменилась. Обновите отчёт.")
            found.add(identifier)
            entries[identifier] = _journal(gantt.root, task, path, lines)
            row["titleLine"] = task["field_lines"].get("title")
            row["sourceLinks"] = {key: _task_link(identifier, row[key + "Line"], lines)
                                  for key in ("completed", "due", "baseline", "forecast", "title") if row.get(key + "Line")}
        if found != tasks.keys():
            raise storage.ConflictError("Изменился состав работ. Обновите отчёт.")
    return entries


def _included_work(view: Row) -> tuple[dict[str, Row], set[str]]:
    """Direct KR links take priority over legacy nesting, just as on the chart."""
    points = {p["taskId"] for m in view.get("metrics", ()) for p in m.get("points", ())}
    available = {r["id"]: r for r in view["items"]
                 if not r.get("missing") and not r.get("exclusion") and not r.get("excludedFromCalculation")}
    if view["objectives"]:
        linked = {tid for g in view["objectives"] if not g.get("exclusion")
                  for kr in g["results"] if not kr.get("exclusion") for tid in kr["taskIds"]}
    else:
        linked = {tid for tid, row in available.items() if not row.get("parentId")}
    return available, (linked - points) & available.keys()


def freeze_report_events(root: Path, view: Row, structure: Row) -> dict[str, list[Row]]:
    """Seal dated outcomes and citation data that are absent from ordinary task snapshots."""
    from_board = {**view, "objectives": structure["objectives"], "metrics": plan_metrics({**view, **structure})}
    available, tasks = _included_work(from_board)
    journals = _journals(Gantt(root), from_board, {tid: dict(available[tid]) for tid in tasks})
    saved: dict[str, list[Row]] = {}
    for identifier, events in journals.items():
        for event in events:
            if not event.get("date") or event.get("deleted") or not _outcome_label(event["text"]):
                continue
            keys = ("date", "reportedOn", "text", "cardSource", "sources")
            saved.setdefault(identifier, []).append({k: event[k] for k in keys if k in event})
    return saved


def _events(rows: Iterable[Row], as_of: str, month: str, *, priority: int) -> Iterable[Candidate]:
    for row in rows:
        day = row.get("date")
        if (not day or day > as_of or day[:7] != month or row.get("deleted")
                or (row.get("reportedOn") or day) > as_of):
            continue
        # A dated journal entry may be a request, a risk or a forecast. Only an
        # explicit outcome label qualifies for automatic use as a result.
        text = _outcome_label(row["text"])
        if not text or len(text) > 360 or any(token in text for token in ("[[", "://", "<!--", "?")):
            continue
        refs = [_source(ref) for ref in row.get("sources", ()) if not ref.get("unavailable")]
        if not row.get("sources") and row.get("cardSource"):
            refs = [row["cardSource"]]
        if refs:
            yield priority, day, text, refs


def _task_source(view: Row, task: Row, field: str) -> Row:
    if view["status"] == "closed":
        href = f"/source/{quote(view['id'], safe='')}?kind=snapshot&member={quote(task['id'], safe='')}#cited-line"
        return {"id": view["id"], "path": view["path"], "line": task["snapshotLine"], "taskId": task["id"], "href": href}
    # A reconstructed former deadline has no matching line in today's header.
    # Link the work card rather than claim the current due line as evidence.
    if not task.get(field + "Line"):
        field = "title"
    return {"id": task["id"], "path": task["path"], "line": task[field + "Line"], "field": field,
            **task.get("sourceLinks", {}).get(field, {})}


def _work(view: Row, task: Row, as_of: str, month: str, field: str) -> Iterable[Candidate]:
    completed = task.get("completed")
    if field == "done":
        key = "completed"
    else:
        if ((completed and completed <= as_of) or (not completed and task_is_inactive(task))
                or (task.get("due") and "planText" not in task)):
            return
        key = "due" if (task.get("due") or "") >= as_of else "forecast"
    day = task.get(key)
    if not isinstance(day, str) or not storage.iso_date(day) or day[:7] != month:
        return
    if (field == "done" and day > as_of) or (field == "plan" and day < as_of):
        return
    title = task["title"] if key == "completed" else task.get("planText", task["title"])
    if title and len(title) <= 360:
        yield 3, day, title, [_task_source(view, task, key)]


def _checkpoints(view: Row, metrics: list[Row], tasks: dict[str, Row], as_of: str,
                 outcomes: dict[str, Row]) -> dict[tuple[str, str], list[Candidate]]:
    """Keep only the last planned threshold per metric and month."""
    points: dict[tuple[str, str], list[Candidate]] = defaultdict(list)
    for metric in metrics:
        if (metric["resolution"].get("status") == "accepted_by_stakeholder"
                or outcomes.get("result/" + metric["resultId"], {}).get("mode") == "deadline"):
            continue
        monthly: dict[str, Candidate] = {}
        for point in metric["points"]:
            task = tasks.get(point["taskId"])
            completed = task.get("completed") if task else None
            if (not task or point["excluded"] or (completed and completed <= as_of)
                    or (not completed and task_is_inactive(task))):
                continue
            target = metric.get("target") if point["useTarget"] else point["target"]
            if metric["ownerKey"] in outcomes and (point["useTarget"] or target == metric.get("target")):
                continue
            key = next((field for field in ("due", "baseline", "forecast") if (task.get(field) or "") >= as_of), None)
            if key is None:
                continue
            day = task[key]
            text = _PREFIX.sub("", metric["title"])
            if target is not None:
                op = metric.get("operator") or ""
                symbol = {">=": "≥", "<=": "≤"}.get(op, op)
                text += " · " + " ".join(filter(None, [symbol, str(target), metric.get("unit")]))
            if day[:7] not in monthly or monthly[day[:7]][1] <= day:
                monthly[day[:7]] = (1, day, text, [_task_source(view, task, key)])
        for month, candidate in monthly.items():
            points[metric["resultId"], month].append(candidate)
    return points


def _part(view: Row, journal: dict[str, list[Row]], result_id: str, tasks: list[Row],
          as_of: str, month: str, field: str, points: list[Candidate]) -> Row | None:
    if (month < as_of[:7] and field == "plan") or (month > as_of[:7] and field == "done"):
        return None
    candidates: list[Candidate] = []
    done = field == "done"
    if done:
        candidates.extend(_events(journal.get(result_id, ()), as_of, month, priority=2))
    else:
        candidates.extend(points)
    for task in tasks:
        candidates.extend(_work(view, task, as_of, month, field))
        if done:
            candidates.extend(_events(journal.get(task["id"], ()), as_of, month, priority=0))
    lines: list[str] = []
    sources: list[Row] = []
    for _, _, text, refs in sorted(candidates, key=lambda row: row[:2], reverse=done):
        if text in lines or any(source in sources for source in refs):
            continue
        lines.append(text)
        sources.extend(refs)
        if len(lines) == 3:
            break
    return {"text": "\n".join(lines), "manual": False, "edited": False, "sources": sources}


def _row_status(node: Row, outcome: Row | None) -> Row:
    """Keep the chart's exact decimal and distinguish finished work from acceptance."""
    # A later withdrawal may put the work back in review today. The selected
    # report day can still have an explicit, confirmed delivery.
    accepted = bool(outcome and (outcome.get("completed") or outcome.get("confirmedOnTime")))
    return {"readiness": node.get("readiness"), "hasEstimates": bool(node.get("hasEstimates")),
            "readinessBasis": node.get("readinessBasis"),
            "awaitingAcceptance": bool(node.get("awaitingAcceptance") and outcome and outcome["mode"] == "deadline")
            and not accepted,
            **({"outcome": outcome} if outcome else {})}


def project_quarter(gantt: Gantt, plan_id: str, as_of: str | None, *, view: Row | None = None) -> Row:
    """Only direct initiatives in the selected results feed the presentation."""
    if view is None:
        view = gantt.view(plan_id, raw_metrics=True)
    closed = view["status"] == "closed"
    points = {p["taskId"] for m in view.get("metrics", ()) for p in m.get("points", ())}
    available, tasks = _included_work(view)
    goals = view["objectives"]
    if not goals and (not closed or view["hierarchyRecorded"]):
        title = "Plan work" if storage.vault_language(gantt.root) == "en" else "Работы плана"
        goals = [{"id": "outside", "title": view["title"], "results": [
            {"id": "outside", "title": title, "taskIds": [key for key in available if key in tasks]}
        ]}]
    snapshot = closed_metadata(gantt.planning.find("plan", plan_id)[2]) if closed else None
    journals = _journals(gantt, view, {key: available[key] for key in tasks | points if key in available}, snapshot)
    # Gantt supplies a rollup of the current membership and weights, or the
    # frozen ones at closure. A past report date cannot reconstruct that tree.
    readiness_day = (snapshot.get("closedDay") or view["closedAt"][:10]) if snapshot else date.today().isoformat()
    nodes = {row["key"]: row for row in view["tree"] if row["kind"] in ("objective", "result")}
    day = _default_day(view, journals, readiness_day, tasks) if as_of is None else as_of
    months = quarter_months(day)
    if closed and day > readiness_day:
        raise ValueError("Выберите дату не позднее закрытия плана.")
    outcomes = report_outcomes(view, day, readiness_day)
    # A future quarter contains plans only. A future journal entry must
    # never turn into an accomplished fact by moving the date picker.
    fact_day = min(day, readiness_day)
    visible = list(_visible_metrics(view, outcomes, fact_day))
    metrics = _metric_rows(visible, fact_day)
    projected = {key: task_due_at(available[key], day, known_day=readiness_day) for key in tasks | points if key in available}
    en = storage.vault_language(gantt.root) == "en"
    for task in projected.values():
        task["title"] = _PREFIX.sub("", task["title"])
        if task.get("due"):
            task.update(task_schedule(task, day, readiness_day, en, changes=available[task["id"]].get("dueChanges")))
    checkpoints = _checkpoints(view, visible, projected, fact_day, outcomes)
    objectives = []
    for goal in goals:
        if goal.get("exclusion"):
            continue
        results = []
        for kr in goal["results"]:
            if kr.get("exclusion"):
                continue
            members = [projected[k] for k in kr["taskIds"] if k in tasks]
            cells = [
                {"month": month, **{field: _part(view, journals, kr["id"], members, fact_day, month, field,
                                                 checkpoints.get((kr["id"], month), []))
                                    for field in ("done", "plan")}}
                for month in months
            ]
            attach_task_dates(cells, members, fact_day)
            key = "result/" + kr["id"]
            results.append({"id": kr["id"], "title": kr["title"], "cells": cells, "metrics": metrics.get(key, []),
                            **_row_status(nodes.get(key, {}), outcomes.get(key))})
        key = "objective/" + goal["id"]
        objectives.append({"id": goal["id"], "title": goal["title"], "results": results, "metrics": metrics.get(key, []),
                           **_row_status(nodes.get(key, {}), outcomes.get(key))})
    return {"id": plan_id, "title": view["title"], "asOf": day, "months": months, "objectives": objectives,
            "transfers": report_transfers(goals, outcomes, day),
            "readinessAsOf": readiness_day, "readOnly": closed, "snapshotId": None, "planRevision": view["revision"]}

"""Refresh a task's Gantt text from evidence already assigned to that task."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any, Mapping

from ..core import evidence, storage
from ..okr.api import KeyResults, check_readiness_fact, read_readings
from .cycles import CYCLE_SEAL
from .gantt import Gantt
from .gantt_core import changes_for, row_fields, source_keys
from .planning import Planning
from .schedule import schedule_history


def _dated_facts(
    record: Mapping[str, Any], relative: str, *, root: Path | None = None,
) -> tuple[list[tuple[str, str, list[dict[str, Any]]]], set[tuple[str, evidence.SourceIdentity]]]:
    # Multiple decisions about one day are revisions. Use its last recorded
    # reading; an estimate does not establish measured progress.
    readings = read_readings(record, root=root)
    today = date.today().isoformat()
    effective = {reading["date"]: reading for reading in readings if reading["date"] <= today}
    facts = []
    for day, reading in effective.items():
        source = reading["source"]
        if reading["kind"] == "fact" and source and evidence.dated_quote(day, [source]):
            check_readiness_fact(reading["value"], day, source["quote"], count=reading.get("count"))
            facts.append((day, source["quote"], [source]))

    dates = schedule_history(record, relative, root=root)
    last = next((row for row in reversed(dates) if row["field"] == "completed"), None)
    if last and last["after"] and record.get("completed") == last["after"]:
        quote = evidence.dated_quote(last["after"], last["sources"])
        if quote:
            facts.append((last["after"], quote, last["sources"]))
    # A corrected value or withdrawn completion is still historical evidence.
    # It cannot supply today's brief solely because its event has a later date.
    historical = {(r["date"], key) for r in readings if r["kind"] == "fact" and r["source"]
                  for key in source_keys([r["source"]])}
    historical.update((row["after"], key) for row in dates if row["field"] == "completed"
                      for key in source_keys(row["sources"]))
    current = {(r["date"], key) for r in effective.values() if r["kind"] == "fact" and r["source"]
               for key in source_keys([r["source"]])}
    if last and last["after"] == record.get("completed"):
        current.update((last["after"], key) for key in source_keys(last["sources"]))
    return facts, historical - current


def _known_events(
    record: Mapping[str, Any], live: list[dict[str, Any]], *, root: Path | None = None,
) -> set[tuple[str | None, evidence.SourceIdentity]]:
    """An edited or deleted event is still evidence of the owner's decision."""
    known: set[tuple[str | None, evidence.SourceIdentity]] = set()
    for row in live:
        known.update((row.get("date"), key) for key in source_keys(row["sources"]))
    for row in changes_for(record, record["body"].splitlines(), root=root):
        if row.get("field") == "latest":
            for day, refs in ((row.get("date"), row.get("sources", [])),
                              (row.get("beforeDate"), row.get("beforeSources", []))):
                known.update((day, key) for key in source_keys(refs))
    return known


def _summary_candidate(brief: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A later edit timestamp alone proves neither a newer fact nor a stale summary."""
    if brief["manual"] or not events:
        return None
    dated = [e for e in events if e.get("date")]
    if len(events) > 1 and len(dated) != len(events):
        return None
    latest = max(events, key=lambda e: e.get("date") or "")
    if (not latest["sources"] or sum(e.get("date") == latest.get("date") for e in events) > 1
            or latest["text"] == brief["text"]):
        return None
    if not brief["text"]:
        return latest
    previous_keys = source_keys(brief["sources"])
    if not previous_keys or previous_keys.intersection(source_keys(latest["sources"])):
        return None
    previous = [e for e in dated if previous_keys.intersection(source_keys(e["sources"]))]
    if (not previous or not latest.get("date") or max(e["date"] for e in previous) >= latest["date"]
            or not latest["updated"] or not brief["updated"]):
        return None
    event_update = datetime.fromisoformat(latest["updated"])
    brief_update = datetime.fromisoformat(brief["updated"])
    if event_update.tzinfo and brief_update.tzinfo and event_update > brief_update:
        return latest
    return None


def _refresh_task(
    gantt: Gantt, record: Mapping[str, Any], relative: str, report: dict[str, Any],
    source_cache: dict[tuple[str, str, int, str, str], dict[str, Any] | None],
) -> None:
    def resolved(refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        sources = []
        for ref in refs:
            key = (ref["id"], ref["path"], ref["line"], ref["ref"], ref["quote"])
            if key not in source_cache:
                try:
                    source_cache[key] = dict(evidence.resolve_source(gantt.root, ref, allow_originals=True))
                except (ValueError, OSError):
                    source_cache[key] = None
            checked = source_cache[key]
            if checked is None:
                issue = {"path": relative, "reason": f'Перепроверьте цитату в {ref["path"]}, строка {ref["line"]}.'}
                if issue not in report["issues"]:
                    report["issues"].append(issue)
                return []
            sources.append(checked)
        return sources

    fields = row_fields(record, all_entries=True, root=gantt.root)
    brief = fields["brief"]
    events = [row for row in fields["latest"] if not row.get("deleted")]
    for entry in [brief, *events]:
        if entry["sources"]:
            resolved(entry["sources"])
    known = _known_events(record, events, root=gantt.root)
    revision = record["revision"]
    event_added = False
    facts, superseded = _dated_facts(record, relative, root=gantt.root)
    for day, text, refs in facts:
        keys = {(day, key) for key in source_keys(refs)}
        if known.intersection(keys) or any(e.get("date") == day and e["text"] == text for e in events):
            continue
        sources = resolved(refs)
        if not sources:
            continue
        saved = gantt.edit({"id": record["id"], "revision": revision, "actor": "ai", "field": "latest",
                            "text": text, "date": day, "sources": sources})
        if saved["revision"] != revision:
            report["eventsAdded"] += 1
            if not event_added:
                report["changed"] += 1
                report.setdefault("example", {"id": record["id"], "path": relative})
            event_added = True
            revision = saved["revision"]
        known.update(keys)
    if event_added:
        # The ordinary editor returns a bounded page. Older events can still
        # establish which evidence supported the previous brief.
        fields = gantt.detail(record["id"], all_entries=True)
        events = [row for row in fields["latest"] if not row.get("deleted")]
        brief = fields["brief"]
    if brief["manual"]:
        report["manualSummaries"] += 1
    if superseded:
        events = [e for e in events if not any((e.get("date"), k) in superseded for k in source_keys(e["sources"]))]
        if source_keys(brief["sources"]).intersection(key for _, key in superseded):
            report["issues"].append({"path": relative,
                                     "reason": "Основание сводки относится к уточнённому замеру или завершению. Сверьте её текст."})
    candidate = _summary_candidate(brief, events)
    if candidate:
        if len(candidate["text"]) > 600 or "\n" in candidate["text"]:
            report["issues"].append({"path": relative,
                                     "reason": "Для подробного события нужна краткая формулировка по источнику."})
            return
        refs = resolved(candidate["sources"])
        if not refs:
            return
        saved = gantt.edit({"id": record["id"], "revision": revision, "actor": "ai", "field": "brief",
                            "text": candidate["text"], "sources": refs})
        if saved["revision"] != revision:
            report["summariesUpdated"] += 1
            if not event_added:
                report["changed"] += 1
                report.setdefault("example", {"id": record["id"], "path": relative})


def _check_plans(
    planning: Planning, tasks: Mapping[str, tuple[Path, Mapping[str, Any], bytes]] | None,
    report: dict[str, Any],
) -> None:
    # Validate every plan against one generation, before refreshing any task text.
    # Even if task discovery failed, closed plans can still validate their own snapshot.
    try:
        plans = list(planning.entries("plan"))
    except (ValueError, OSError) as error:
        plans = []
        report["issues"].append({"path": "Plans", "reason": str(error)})
    live_ids = {record["id"] for _, _, record, _ in plans if CYCLE_SEAL not in record["field_lines"]}
    linked, directions = None, None
    if live_ids:
        try:
            linked = KeyResults(planning.root).plan_task_ids(live_ids)
            if tasks is not None:
                directions = planning.project_directions(row for _, row, _ in tasks.values())
        except (ValueError, OSError, KeyError, TypeError):
            # An unrelated broken reference must not prevent other plans from validating.
            # A missing batch lookup is retried for the specific members of each plan.
            pass
    for path, _, record, _ in plans:
        relative = path.relative_to(planning.root).as_posix()
        report["plans"] += 1
        try:
            members = linked.get(record["id"], ()) if linked is not None else None
            plan = planning.plan_view(path, record, validate_dates=True, linked_task_ids=members,
                                  tasks_by_id=tasks, project_directions=directions)
            if plan["status"] == "closed":
                report["closedPlans"] += 1
                continue
            for item in plan["items"]:
                if item.get("missing"):
                    report["issues"].append({"path": relative,
                                             "reason": f'В плане не найдена задача {item["id"]}.'})
        except (ValueError, OSError) as error:
            report["issues"].append({"path": relative, "reason": str(error)})
        except (KeyError, TypeError):
            report["issues"].append({"path": relative, "reason": "Проверьте служебные поля плана."})


def refresh_planning(root: Path) -> dict[str, Any]:
    """Read live plans and frozen cycles, updating only the underlying work cards."""
    gantt = Gantt(root)
    report: dict[str, Any] = {"examined": 0, "changed": 0, "eventsAdded": 0, "summariesUpdated": 0,
              "manualSummaries": 0, "plans": 0, "closedPlans": 0, "issues": []}
    source_cache: dict[tuple[str, str, int, str, str], dict[str, Any] | None] = {}
    with storage.write_lock(gantt.root):
        try:
            tasks = {row["id"]: (path, row, header)
                     for path, _, row, header in gantt.planning.entries("task")}
        except (ValueError, OSError) as error:
            tasks = None
            report["issues"].append({"path": "Tasks", "reason": str(error)})

        _check_plans(gantt.planning, tasks, report)
        for path, record, _ in (tasks or {}).values():
            relative = path.relative_to(gantt.root).as_posix()
            report["examined"] += 1
            try:
                _refresh_task(gantt, record, relative, report, source_cache)
            except (ValueError, OSError) as error:
                report["issues"].append({"path": relative, "reason": str(error)})
            except (KeyError, TypeError):
                report["issues"].append({"path": relative,
                                         "reason": "Проверьте сохранённые ссылки и служебные поля истории в Markdown."})
    return report

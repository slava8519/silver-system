"""Plan-specific references not represented as Markdown links on the plan."""

from __future__ import annotations

from typing import Any, Iterator, Mapping


Row = Mapping[str, Any]


def _rows(value: object) -> Iterator[dict[str, Any]]:
    if isinstance(value, list):
        yield from (row for row in value if isinstance(row, dict))


def _report(state: Row) -> Row:
    report = state.get("ganttReports")
    return report if isinstance(report, dict) else {}


def _sources(state: Row) -> Iterator[dict[str, Any]]:
    """Only mutable citations. Snapshot payloads, paths, signatures and IDs are immutable."""
    outcomes = state.get("outcomeHistory")
    if isinstance(outcomes, dict):
        for history in outcomes.values():
            for event in _rows(history):
                yield from _rows(event.get("sources"))
                yield from _rows(event.get("proposalSources"))
    for entry in _rows(state.get("resultTransfers")):
        yield from _rows(entry.get("sources"))
    for entry in _rows(_report(state).get("fragments")):
        yield from _rows(entry.get("sources"))
    for entry in _rows(_report(state).get("changes")):
        yield from _rows(entry.get("sources"))


def rewrite_plan_paths(state: Row, old_path: str, new_path: str) -> bool:
    if state.get("kind") != "plan" or "closedSnapshot" in state:
        return False
    changed = False
    for source in _sources(state):
        if source.get("path") == old_path:
            source["path"] = new_path
            changed = True
    return changed


def has_frozen_reference(value: object, identifier: str) -> bool:
    """Scan only structured identities, never user text, dates, or numeric target values."""
    pending = [value]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            if (node.get("id") == identifier and ("path" in node or "title" in node)
                    or node.get("taskId") == identifier or node.get("resultId") == identifier
                    or node.get("objectiveId") == identifier or node.get("parentId") == identifier
                    or node.get("ownerKey") in ("objective/" + identifier, "result/" + identifier)):
                return True
            pending.extend(v for v in node.values() if isinstance(v, (dict, list)))
        elif isinstance(node, list):
            pending.extend(node)
    return False


def plan_reference_reasons(state: Row, identifier: str) -> Iterator[str]:
    outcomes = state.get("outcomeHistory")
    if isinstance(outcomes, dict) and any(prefix + identifier in outcomes for prefix in ("objective/", "result/")):
        yield "state outcomeHistory"
    for binding in _rows(state.get("metricBindings")):
        points = _rows(binding.get("points"))
        if binding.get("resultId") == identifier or any(p.get("taskId") == identifier for p in points):
            yield "state metricBindings"
            break
    if any(ref.get("id") == identifier for ref in _sources(state)):
        yield "source citation"
    report = _report(state)
    if any(row.get("resultId") == identifier for row in _rows(report.get("changes"))):
        yield "state ganttReports"
    if has_frozen_reference(report.get("fragments"), identifier) or has_frozen_reference(state.get("resultTransfers"), identifier):
        yield "state ganttReports"
    if has_frozen_reference(report.get("snapshots"), identifier):
        yield "report evidence"
    if has_frozen_reference(state.get("closedSnapshot"), identifier):
        yield "closed plan snapshot"

"""Revision-bound monthly report drafts and immutable Markdown editions."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any, Iterator, Mapping, Sequence, cast
from urllib.parse import quote
from uuid import NAMESPACE_URL, uuid5

from ..okr.api import resolve_observation_source
from ..core import evidence, state_store, storage
from ..people.visibility_api import require_shared_sources
from ..work.api import closed_metadata, snapshot_digest
from .delivery_markdown import delivery_lines
from .delivery_projection import delivery_report, plan_day
from .delivery_types import (
    DeliveryReportContent,
    GanttReportData,
    ReportCell,
    ReportCellPart,
    ReportDraftChange,
    ReportSnapshotEntry,
    ReportSnapshotMeta,
    ReportSourceRef,
    ReportState,
)
from .gantt import Gantt
from .report_fragments import (
    apply_fragments, freeze_fragments, prepare_fragments, validate_fragments, visible_edition,
)
from .report_metrics import plan_bounds
from .report_months import project_quarter, quarter_months
from .report_outcomes import move_text, ongoing_text, outcome_text


CellKey = tuple[str, str, str]
_DOMAIN = "ganttReports"
_INVALID = "Проверьте сохранённые версии помесячного отчёта плана."
_FIELDS = {"resultId", "month", "field", "text"}


def _key(row: Mapping[str, Any]) -> CellKey:
    return row["resultId"], row["month"], row["field"]


def _version(data: Mapping[str, Any]) -> str:
    return snapshot_digest(["gantt-report-v2" if data.get("formatVersion") == 2 else "gantt-report-v1", data])


def _relative(as_of: str, identifier: str) -> str:
    return f"Reports/Gantt/{as_of} - {identifier}.md"


def _metadata(snapshot: ReportSnapshotEntry) -> ReportSnapshotMeta:
    return {
        "id": snapshot["id"],
        "asOf": snapshot["asOf"],
        "createdAt": snapshot["createdAt"],
        "path": snapshot["path"],
    }


def _stored_link(ref: Mapping[str, Any]) -> ReportSourceRef:
    # Manual edits can retain the draft's generated work-card links. New
    # citations supplied by a caller always pass through verify_sources.
    kind = ref.get("kind")
    if kind not in ("task", "key_result"):
        return cast(ReportSourceRef, dict(evidence.linked_source(ref, allow_originals=True)))
    path = PurePosixPath(ref["path"])
    folder = "Tasks" if kind == "task" else "Plans/OKR"
    if (not path.is_relative_to(folder) or ".." in path.parts or path.suffix != ".md"
            or type(ref["line"]) is not int or ref["line"] < 1 or not isinstance(ref["id"], str)):
        raise ValueError(_INVALID)
    if kind == "key_result":
        return {"id": ref["id"], "path": ref["path"], "line": ref["line"], "kind": "key_result"}
    if not re.fullmatch("[a-f0-9]{64}", ref["ref"]):
        raise ValueError(_INVALID)
    href = f"/source/{quote(ref['id'], safe='')}?kind=task&line={ref['line']}&ref={ref['ref']}#cited-line"
    return cast(ReportSourceRef, {**ref, "href": href})


def _state(root: Path, identifier: str) -> ReportState:
    present, state = state_store.get_domain(root, "plan", identifier, _DOMAIN)
    if not present:
        return {"changes": [], "snapshots": []}
    try:
        if not isinstance(state, dict) or not all(isinstance(state[k], list) for k in ("changes", "snapshots")):
            raise ValueError
        validate_fragments(state.get("fragments", []))
        for change in state["changes"]:
            if (not all(isinstance(k, str) and k for k in _key(change))
                    or not storage.iso_date(change["asOf"]) or change["month"] not in quarter_months(change["asOf"])
                    or change["field"] not in ("plan", "done") or change["actor"] not in ("manual", "ai")
                    or change["text"] is not None and not isinstance(change["text"], str)
                    or not isinstance(change["sources"], list)
                    or change["actor"] == "ai" and change["text"] is not None and not change["sources"]):
                raise ValueError
            for ref in change["sources"]:
                _stored_link(ref)
        for snapshot in state["snapshots"]:
            if (not storage.iso_date(snapshot["asOf"]) or snapshot["data"]["id"] != identifier
                    or snapshot["asOf"] != snapshot["data"]["asOf"]
                    or snapshot["path"] != _relative(snapshot["asOf"], snapshot["id"])
                    or not isinstance(snapshot["createdAt"], str) or not isinstance(snapshot["sha256"], str)
                    or not isinstance(snapshot["revision"], str)
                    or snapshot["id"] != _identity(snapshot["data"])):
                raise ValueError
    except (TypeError, KeyError, ValueError, AttributeError) as error:
        raise storage.ConflictError(_INVALID) from error
    return cast(ReportState, state)


def _identity(data: Mapping[str, Any]) -> str:
    return str(uuid5(NAMESPACE_URL, "second-brain/gantt-report/" + _version(data)))


def _edits(state: ReportState, as_of: str) -> dict[CellKey, ReportDraftChange]:
    # Report time is independent of the moment an edit was recorded. An older
    # reconstruction must not replace a more recent wording in the live plan.
    active: dict[CellKey, ReportDraftChange] = {}
    for entry in state["changes"]:
        key = _key(entry)
        if entry["asOf"] <= as_of and (key not in active or active[key]["asOf"] <= entry["asOf"]):
            active[key] = entry
    return active


def _parts(data: Mapping[str, Any]) -> Iterator[tuple[CellKey, ReportCellPart]]:
    for goal in data["objectives"]:
        for result in goal["results"]:
            for cell in result["cells"]:
                for field in ("done", "plan"):
                    part: ReportCellPart | None = cell[field]
                    if part is not None:
                        yield (result["id"], cell["month"], field), part


def _references(root: Path, entry: ReportDraftChange, cache: dict[Path, Any], frozen: bool) -> list[ReportSourceRef]:
    refs: list[ReportSourceRef] = []
    for saved in entry["sources"]:
        if frozen or saved.get("kind") in ("task", "key_result"):
            refs.append(_stored_link(saved))
            continue
        try:
            resolved = resolve_observation_source(root, saved, records=cache)
            refs.append(cast(ReportSourceRef, dict(resolved)))
        except (OSError, ValueError):
            refs.append({"path": saved["path"], "line": saved["line"], "id": saved["id"], "unavailable": True})
        except (KeyError, TypeError) as error:
            raise storage.ConflictError(_INVALID) from error
    return refs


def freeze_report_fragments(root: Path, plan_id: str) -> list[dict[str, Any]]:
    return freeze_fragments(root, _state(root, plan_id).get("fragments", []))


def freeze_report_edits(root: Path, plan_id: str) -> list[ReportDraftChange]:
    """Resolve each draft citation at closure, including ones no longer available."""
    cache: dict[Path, Any] = {}
    return [{**entry, "sources": _references(root, entry, cache, False)}
            for entry in _state(root, plan_id)["changes"]]


def _overlay(root: Path, data: Mapping[str, Any], state: ReportState, *, sealed: bool = False) -> None:
    active = _edits(state, data["asOf"])
    cache: dict[Path, Any] = {}
    for key, part in _parts(data):
        entry = active.get(key)
        if entry is None or entry["text"] is None:
            continue
        refs = entry["sources"] if sealed else _references(root, entry, cache, bool(data.get("readOnly")))
        stale = entry["actor"] == "ai" and any(ref.get("unavailable") for ref in refs)
        part["text"] = "" if stale else entry["text"]
        part["edited"] = True
        part["manual"] = entry["actor"] == "manual"
        part["sources"] = refs
        part["editedAsOf"] = entry["asOf"]


def _changes(root: Path, data: GanttReportData, cells: Sequence[Mapping[str, Any]], actor: str) -> list[ReportDraftChange]:
    if not isinstance(cells, list) or not cells or actor not in ("ai", "manual"):
        raise ValueError("Укажите изменённые ячейки отчёта и автора.")
    parts = dict(_parts(data))
    seen: set[CellKey] = set()
    changed: list[ReportDraftChange] = []
    timestamp = datetime.now(timezone.utc).isoformat()
    for cell in cells:
        if not isinstance(cell, dict) or not _FIELDS <= cell.keys() or cell.keys() - _FIELDS - {"sources"}:
            raise ValueError("Для каждой ячейки укажите КР, месяц, поле и текст.")
        key = _key(cell)
        if not all(isinstance(k, str) for k in key) or key not in parts or key in seen:
            raise ValueError("Проверьте КР, месяц и поле отчёта. Укажите каждую ячейку один раз.")
        seen.add(key)
        part = parts[key]
        if actor == "ai" and part["manual"]:
            raise storage.ConflictError("Ячейку заполнил владелец. Сохраните его формулировку.")
        text = cell["text"]
        if text is not None:
            if not isinstance(text, str) or len(text) > 1200 or "\0" in text:
                raise ValueError("В ячейке отчёта допустимо до 1200 символов.")
            text = text.strip()
        refs: list[ReportSourceRef] = [
            cast(ReportSourceRef, dict(ref))
            for ref in evidence.verify_sources(root, cell.get("sources", []), allow_originals=True)
        ]
        if actor == "ai" and text is not None and (not text or not refs):
            raise ValueError("Для текста ИИ укажите основания с точными строками.")
        if text is None and not part["edited"]:
            continue
        if actor == "manual" and text and "sources" not in cell:
            # Keep the claim's links available when its author polishes the wording.
            refs = [
                cast(ReportSourceRef, {k: v for k, v in _stored_link(ref).items() if k != "href"})
                for ref in part["sources"] if not ref.get("unavailable")
            ]
        changed.append({"resultId": key[0], "month": key[1], "field": key[2], "text": text,
                        "sources": refs, "actor": actor, "asOf": data["asOf"], "changedAt": timestamp})
    require_shared_sources(root, [ref for row in changed for ref in row["sources"]])
    return changed


def _quantity(value: object, unit: str, en: bool) -> str:
    if isinstance(value, bool):
        return ("Yes" if en else "Да") if value else ("No" if en else "Нет")
    number = str(value) if en else str(value).replace(".", ",")
    return number + (" " if unit and unit != "%" else "") + unit


def _result_lines(row: Mapping[str, Any], en: bool) -> Iterator[str]:
    deadline = outcome_text(row.get("outcome") or {}, en)
    if deadline:
        yield "- " + storage.markdown_label(deadline)
    for metric in row["metrics"]:
        reading = metric["measurement"]
        accepted = metric.get("acceptedOn")
        if not reading and metric.get("target") is None and not accepted:
            continue
        unit = metric.get("unit") or ""
        bits = [metric["title"]] if metric["title"] != row["title"] else []
        if accepted:
            bits.append(("Accepted on " if en else "Принято ") + accepted)
        elif reading:
            bits.append(_quantity(reading["value"], unit, en) + " (" + reading["date"] + ")")
        if not accepted and metric.get("target") is not None:
            op = metric.get("operator") or ""
            symbol = {">=": "≥", "<=": "≤"}.get(op, op)
            target = _quantity(metric["target"], unit, en)
            bits.append(" ".join(filter(None, ["Target" if en else "Цель", symbol, target])))
        yield "- " + storage.markdown_label(" · ".join(bits))


def _heading(row: Mapping[str, Any], en: bool, level: int) -> str:
    title = row["title"]
    if row.get("readiness") is not None:
        value = Decimal(row["readiness"])
        rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        # Match the chart's two decimals without suggesting completion or zero.
        if rounded == 100 and value < 100:
            percent = ">99.99"
        elif rounded == 0 and value > 0:
            percent = "<0.01"
        else:
            percent = format(rounded, "f").rstrip("0").rstrip(".")
        title += " · " + ("≈" if row["hasEstimates"] else "") + _quantity(percent, "%", en)
    if row.get("awaitingAcceptance"):
        title += " · " + ("Awaiting acceptance" if en else "Ожидает приёмки")
    return "#" * level + " " + storage.markdown_label(title)


def _markdown(data: GanttReportData, identifier: str, created: str, en: bool) -> bytes:
    title = data["title"] + " · " + data["asOf"]
    fields = {"type": "gantt_report", "schema_version": 1, "id": identifier, "plan_id": data["id"],
              "title": title, "as_of": data["asOf"], "created_at": created}
    lines = ["---", *(k + ": " + json.dumps(v, ensure_ascii=False) for k, v in fields.items()), "---", "",
             "# " + storage.markdown_label(title), ""]
    if data.get("formatVersion") == 2:
        return ("\n".join([*lines, *delivery_lines(cast(DeliveryReportContent, data), en)]) + "\n").encode()
    stamp = data["readinessAsOf"]
    if stamp != data["asOf"] and any(row.get("readiness") is not None
                                      for goal in data["objectives"] for row in (goal, *goal["results"])):
        label = "Readiness as of " + stamp if en else "Готовность на " + ".".join(reversed(stamp.split("-")))
        lines += [label, ""]
    for goal in data["objectives"]:
        lines += [_heading(goal, en, 2), ""]
        lines.extend(_result_lines(goal, en))
        for kr in goal["results"]:
            lines += ["", _heading(kr, en, 3), ""]
            lines.extend(_result_lines(kr, en))
            lines += ["", "| " + " | ".join(data["months"]) + " |", "|---|---|---|"]
            columns = []
            for cell in kr["cells"]:
                parts = []
                for key, label in (("done", "Done" if en else "Сделано"), ("plan", "Plan" if en else "План")):
                    part = cell[key]
                    if part and part["text"]:
                        body = "<br>".join(storage.markdown_label(s).replace("|", "&#124;") for s in part["text"].splitlines())
                        parts.append(f"**{label}**<br>{body}")
                for key, label, render in (("ongoing", "In progress" if en else "В работе", ongoing_text),
                                           ("moves", "Rescheduled" if en else "Переносы", move_text)):
                    if cell.get(key):
                        rows = [storage.markdown_label(render(item, en)).replace("|", "&#124;") for item in cell[key]]
                        parts.append(f"**{label}**<br>" + "<br>".join(rows))
                columns.append("<br><br>".join(parts))
            lines += ["| " + " | ".join(columns) + " |", ""]
    if data["transfers"]:
        lines += ["## Rescheduled" if en else "## Переносы", ""]
        for item in data["transfers"]:
            kind = ("Objective" if en else "Цель") if item["ownerKey"].startswith("objective/") else ("KR" if en else "КР")
            text = kind + " · " + item["title"] + " · " + outcome_text(item["outcome"], en)
            lines.append("- " + storage.markdown_label(text))
    return ("\n".join(lines).strip() + "\n").encode()


def _snapshots(state: ReportState) -> list[ReportSnapshotMeta]:
    return [_metadata(item) for item in reversed(state["snapshots"])]


def redact_gantt_report(root: Path, path: Path, raw: str) -> str:
    """Project sealed Markdown with today's access, retaining the edition's language and lines."""
    header = raw.partition("\n---\n")[0]
    if 'type: "gantt_report"' not in header and not re.fullmatch(r"\d{4}-\d\d-\d\d - [\da-f-]{36}\.md", path.name):
        return raw
    plan = re.search(r'^plan_id: "([\da-f-]{36})"$', header, re.M)
    if plan:
        try:
            relative = path.relative_to(root).as_posix()
            state = _state(root, plan[1])
            row = next(item for item in state["snapshots"] if item["path"] == relative)
            if sha256(raw.encode()).hexdigest() == row["sha256"]:
                for en in (False, True):
                    row_data = cast(GanttReportData, row["data"])
                    if _markdown(row_data, row["id"], row["createdAt"], en).decode() == raw:
                        visible = cast(GanttReportData, visible_edition(root, row["data"]))
                        # Preserve citation line numbers and unrelated public rows when an
                        # issued fragment loses its evidence. Never change the stored file.
                        if visible.get("formatVersion") == 2:
                            for old, goal in zip(row["data"]["objectives"], visible["objectives"]):
                                for field in ("summary", "escalation"):
                                    if old[field]["status"] == "current" and goal[field]["status"] == "stale":
                                        goal[field].update(status="current", text="[…]")
                        safe = _markdown(visible, row["id"], row["createdAt"], en).decode()
                        if len(safe.splitlines()) == len(raw.splitlines()):
                            return safe
        except (KeyError, OSError, StopIteration, TypeError, ValueError):
            pass
    # A missing state or an edited edition cannot authorize a stored excerpt.
    return re.sub(r"[^\r\n]+", "[…]", raw)


def _verify_markdown(root: Path, row: ReportSnapshotEntry) -> None:
    path = storage.inside_vault(root, row["path"])
    content = storage.read_version(path, storage.previous_versions(root))
    if sha256(content).hexdigest() != row["sha256"]:
        raise storage.ConflictError("Markdown сохранённого отчёта изменился. Проверьте снимок.")


def report_integrity(root: Path, plan_id: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Check all sealed files directly, without projecting historical snapshots onto live sources."""
    state = _state(root, plan_id)
    problems: list[str] = []
    for row in state["snapshots"]:
        try:
            _verify_markdown(root, row)
        except (FileNotFoundError, ValueError):
            problems.append(row["path"])
    refs: list[dict[str, Any]] = [
        dict(ref)
        for edit in _edits(state, "9999-12-31").values() if edit["text"] is not None
        for ref in edit["sources"] if ref.get("kind") not in ("task", "key_result")
    ]
    for entry in state.get("fragments", []):
        refs.extend(entry["sources"])
    return refs, problems


class GanttReport:
    """One projection for the dashboard and the command-line editor."""

    def __init__(self, root: Path | str, *, legacy: bool = False, metric_month: str | None = None) -> None:
        self.legacy = legacy
        self.metric_month = metric_month
        self.gantt = Gantt(root)
        self.root = self.gantt.root

    def _snapshot(self, state: ReportState, identifier: str, plan_revision: str) -> GanttReportData:
        row = next((s for s in state["snapshots"] if s["id"] == identifier), None)
        if not row:
            raise FileNotFoundError("Не найден снимок отчёта в выбранном плане.")
        _verify_markdown(self.root, row)
        return cast(GanttReportData, {
            **visible_edition(self.root, row["data"]),
            "revision": _version(row["data"]),
            "planRevision": plan_revision,
            "snapshotId": identifier,
            "readOnly": True,
            "snapshots": _snapshots(state),
        })

    def _draft(self, state: ReportState, identifier: str, as_of: str | None) -> GanttReportData:
        with state_store.read_snapshot():
            plan_path, _, plan_record, _ = self.gantt.planning.find("plan", identifier)
            frozen = closed_metadata(plan_record)
            plan_meta = self.gantt.planning.plan_summary(plan_path, plan_record, frozen)
            today = (frozen.get("closedDay") or plan_meta["closedAt"][:10]) if frozen else date.today().isoformat()
            resolved_day = as_of if as_of is not None else (today if frozen else plan_day(plan_meta, today))
            board_as_of = resolved_day if (not self.legacy or as_of is not None) else None
            view = self.gantt.view(identifier, raw_metrics=True, as_of=board_as_of)
            if not self.legacy and view["objectives"] and (not frozen or "deliveryContext" in frozen):
                day = as_of if as_of is not None else (today if frozen else plan_day(view, today))
                months = quarter_months(day)
                if frozen and day > today:
                    raise ValueError("Выберите дату не позднее закрытия плана.")
                raw_data: dict[str, Any] = dict(delivery_report(view, day, months, today, self.metric_month))
                entries = frozen.get("reportFragments", []) if frozen else state.get("fragments", [])
                apply_fragments(self.root, raw_data, entries, frozen=bool(frozen))
                raw_data["hasLegacyEdits"] = bool(frozen.get("reportEdits") if frozen else state["changes"])
            else:
                raw_data = project_quarter(self.gantt, identifier, as_of, view=view)
                if frozen and "reportEdits" in frozen:
                    _overlay(self.root, raw_data, {"changes": frozen["reportEdits"], "snapshots": []}, sealed=True)
                else:
                    _overlay(self.root, raw_data, state)
                if not frozen:
                    period, start, end = plan_bounds(view)
                    if "status" in view:
                        raw_data["status"] = view["status"]
                    if period is not None:
                        raw_data["period"] = period
                    if start is not None:
                        raw_data["start"] = start
                    if end is not None:
                        raw_data["end"] = end
        return cast(GanttReportData, {
            **visible_edition(self.root, raw_data),
            "revision": _version(raw_data),
            "snapshots": _snapshots(state),
        })

    def view(self, plan_id: str, as_of: str | None = None, *, snapshot_id: str | None = None) -> dict[str, Any]:
        with storage.vault_lock(self.root, write=False):
            state = _state(self.root, plan_id)
            if snapshot_id is None:
                return cast("dict[str, Any]", self._draft(state, plan_id, as_of))
            if as_of is not None or not isinstance(snapshot_id, str) or not snapshot_id:
                raise ValueError("Выберите либо дату отчёта, либо сохранённый снимок.")
            plan = self.gantt.planning.find("plan", plan_id)[2]
            return cast("dict[str, Any]", self._snapshot(state, snapshot_id, plan["revision"]))

    def _checked(self, state: ReportState, identifier: str, as_of: str, revision: str) -> GanttReportData:
        quarter_months(as_of)
        data = self._draft(state, identifier, as_of)
        if data.get("readOnly"):
            raise storage.ConflictError("Закрытый план доступен только для чтения.")
        if not revision or revision != data.get("revision"):
            raise storage.ConflictError("Отчёт изменился. Обновите данные и повторите правку.")
        return data

    def _prepare(self, data: GanttReportData, state: ReportState) -> tuple[Path, bytes | None, bytes, str]:
        plan_id = data["id"]
        plan = self.gantt.planning.find("plan", plan_id)[2]
        path, before, after = state_store.prepare_domains(self.root, "plan", plan_id, {_DOMAIN: state})
        if state_store.effective_revision(self.root, "plan", plan_id, plan["md_revision"], state_bytes=before) != data.get("planRevision"):
            raise storage.ConflictError("План изменился. Перечитайте отчёт.")
        new_rev = state_store.effective_revision(self.root, "plan", plan_id, plan["md_revision"], state_bytes=after)
        return path, before, after, new_rev

    def brief(self, plan_id: str, as_of: str, revision: str, fragments: Sequence[Mapping[str, Any]], *, actor: str) -> dict[str, Any]:
        with storage.write_lock(self.root):
            state = _state(self.root, plan_id)
            data = self._checked(state, plan_id, as_of, revision)
            entries = state.setdefault("fragments", [])
            changes = prepare_fragments(self.root, dict(data), entries, [dict(f) for f in fragments], actor)
            if not changes:
                return cast("dict[str, Any]", data)
            entries.extend(changes)
            path, before, after, _ = self._prepare(data, state)
            self._checked(_state(self.root, plan_id), plan_id, as_of, revision)
            for entry in changes:
                require_shared_sources(self.root, entry["sources"])
                evidence.verify_sources(self.root, entry["sources"], allow_originals=True)
            storage.publish_transaction(self.root, [(path, before, after)])
            return cast("dict[str, Any]", self._draft(state, plan_id, as_of))

    def edit(self, plan_id: str, as_of: str, revision: str, cells: Sequence[Mapping[str, Any]], *, actor: str) -> dict[str, Any]:
        with storage.write_lock(self.root):
            state = _state(self.root, plan_id)
            data = self._checked(state, plan_id, as_of, revision)
            if data.get("formatVersion") == 2:
                raise ValueError("В отчёте по сдачам изменяются только саммари и проблемы цели.")
            changed = _changes(self.root, data, cells, actor)
            if not changed:
                return cast("dict[str, Any]", data)
            state["changes"].extend(changed)
            path, before, after, _ = self._prepare(data, state)
            # Native editors do not acquire the CLI lock. A linked task or KR
            # can change while verifying citations without changing the plan.
            self._checked(_state(self.root, plan_id), plan_id, as_of, revision)
            storage.publish_transaction(self.root, [(path, before, after)])
            return cast("dict[str, Any]", self._draft(state, plan_id, as_of))

    def save(self, plan_id: str, as_of: str, revision: str) -> dict[str, Any]:
        with storage.write_lock(self.root):
            state = _state(self.root, plan_id)
            for previous in state["snapshots"]:
                if previous["revision"] == revision and previous["asOf"] == as_of:
                    plan = self.gantt.planning.find("plan", plan_id)[2]
                    return cast("dict[str, Any]", self._snapshot(state, previous["id"], plan["revision"]))
            data = self._checked(state, plan_id, as_of, revision)
            data_map = dict(data)
            content: dict[str, Any] = {
                key: data_map[key] for key in ("id", "title", "asOf", "readinessAsOf", "months", "objectives", "transfers")
            }
            if data.get("formatVersion") == 2:
                content.update({k: data_map[k] for k in ("formatVersion", "metricMonth", "decisions")})
                for k in ("period", "status", "start", "end"):
                    if k in data_map:
                        content[k] = data_map[k]
            identifier = _identity(content)
            if any(row["id"] == identifier for row in state["snapshots"]):
                return cast("dict[str, Any]", self._snapshot(state, identifier, data.get("planRevision", "")))
            created = datetime.now(timezone.utc).isoformat()
            markdown = _markdown(cast(GanttReportData, content), identifier, created, storage.vault_language(self.root) == "en")
            relative = _relative(as_of, identifier)
            target = storage.inside_vault(self.root, relative)
            state["snapshots"].append({
                "id": identifier,
                "path": relative,
                "asOf": as_of,
                "createdAt": created,
                "sha256": sha256(markdown).hexdigest(),
                "data": content,
                "revision": revision,
            })
            path, before, after, new_rev = self._prepare(data, state)
            self._checked(_state(self.root, plan_id), plan_id, as_of, revision)
            storage.publish_transaction(self.root, [(target, None, markdown), (path, before, after, target)])
            return cast("dict[str, Any]", self._snapshot(state, identifier, new_rev))

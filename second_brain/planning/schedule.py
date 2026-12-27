"""Preview and record planned dates, forecasts and confirmed completion on shared task cards."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
import re
from typing import Any, Callable, Iterable, Iterator, Mapping

from ..core import plan_transaction, state_store, storage
from ..core.evidence import require_event_date, verify_sources
from ..okr.api import observation_reference, protect_evidence_text
from ..people.visibility_api import require_shared_sources
from ..work.api import FileChange, TASK_SCALARS, current_field, validate_due
from .dependencies import date_impact
from .planning import Planning
from .schedule_entries import (
    PLAN_DATES, entry_to_state as entry_to_state, latest_forecast, owner_date_protected,
    payload_hash as payload_hash, plan_date_entries,
    prepare_change as prepare_change, read_entries as read_entries, schedule_history as schedule_history,
)


def resolved_history(root: Path, entries: Iterable[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    """Apply the same current excerpt permissions as for the task decision."""
    records: dict[Path, Any] = {}
    for entry in entries:
        sources = [dict(observation_reference(root, ref, records=records)) for ref in entry["sources"]]
        for source in sources:
            if source.get("unavailable"):
                source.pop("href", None)
        yield protect_evidence_text({**entry, "sources": sources})


def owner_basis(change: Mapping[str, Any]) -> bool:
    return bool(change.get("reason") and (change["actor"] == "manual" or change["ownerConfirmed"]))


def _request(
    field: str, value: str | None, actor: str, reason: str | None, sources: list[dict[str, Any]] | None,
    owner_confirmed: bool, date_basis: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(field, str) or field not in (*PLAN_DATES, "forecast", "completed"):
        raise ValueError("Выберите начало, базовую дату плана, прогноз или факт завершения.")
    validate_due(value)
    if actor not in ("manual", "ai") or type(owner_confirmed) is not bool:
        raise ValueError("Укажите автора и явное подтверждение владельца.")
    if reason is not None:
        if not isinstance(reason, str) or len(reason) > 600 or any(ord(c) < 32 for c in reason):
            raise ValueError("Опишите основание одной строкой до 600 символов.")
        reason = reason.strip() or None
    if sources is None:
        sources = []
    if not isinstance(sources, list) or len(sources) > 8 or any(not isinstance(s, dict) for s in sources):
        raise ValueError("Основания указываются списком ссылок на строки.")
    if date_basis is not None:
        if not isinstance(date_basis, Mapping):
            raise ValueError("Проверьте состав основания даты события.")
        if value is None:
            raise ValueError("Укажите подтверждённую дату вместе с основанием.")
    if field == "completed":
        if value and value > date.today().isoformat():
            raise ValueError("Факт завершения нельзя датировать будущим днём.")
        if not sources and not (reason and (actor == "manual" or owner_confirmed)):
            raise ValueError("Для факта завершения нужен источник или пояснение с подтверждением владельца.")
    return {"field": field, "after": value, "actor": actor, "reason": reason, "sources": sources,
            "ownerConfirmed": owner_confirmed,
            **({"dateEvidence": dict(date_basis)} if date_basis is not None else {})}


def validate_start(record: Mapping[str, Any], value: object) -> str | None:
    start = validate_due(value)
    if start and record.get("task_kind") == "milestone":
        raise ValueError("У вехи одна точка на шкале. Укажите её срок или прогноз.")
    due = validate_due(record.get("due"))
    if start and due and start > due:
        raise ValueError("Начало задачи позже её срока.")
    return start


def _check_plan_date(
    root: Path, record: Mapping[str, Any], before: str | None, request: Mapping[str, Any],
) -> None:
    field, value = request["field"], request["after"]
    if field == "start":
        validate_start(record, value)
    if request["actor"] == "manual" or owner_basis(request) or value == before:
        return
    entries = plan_date_entries(root, record, field)
    last = entries[-1] if entries else None
    if owner_date_protected(before, last):
        raise ValueError("Для изменения ручной даты нужны owner_confirmed=true и пояснение в reason.")
    if not value or not request["sources"]:
        raise ValueError("Для плановой даты укажите источник с датой или owner_confirmed=true и reason.")


class Schedule:
    def __init__(self, root: str | Path) -> None:
        self.planning = Planning(root)
        self.root = self.planning.root

    def history(self, task_id: str) -> list[dict[str, Any]]:
        path, _, record, _ = self.planning.find("task", task_id)
        return list(resolved_history(self.root, schedule_history(
            record, path.relative_to(self.root).as_posix(), root=self.root
        )))

    def _context(self, record: Mapping[str, Any], path: Path) -> dict[str, Any]:
        plans = [{k: p[k] for k in ("id", "title", "path")} for p in self.planning.plans_for_task(record["id"])]
        return {"id": record["id"], "title": record["title"], "path": path.relative_to(self.root).as_posix(),
                "start": record.get("start"), "baseline": record.get("baseline"),
                "due": record.get("due"), "forecast": record.get("forecast"), "completed": record.get("completed"),
                "taskRevision": record["revision"], "plans": plans}

    def _preview(
        self, context: Mapping[str, Any], record: Mapping[str, Any], header: bytes, request: Mapping[str, Any],
        *, entries: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        before = current_field(record, header, request["field"])
        sources = verify_sources(self.root, request["sources"], allow_originals=True)
        require_shared_sources(self.root, sources)
        basis = request.get("dateEvidence")
        if basis is not None:
            require_event_date(request["after"], sources, basis, root=self.root)
        elif request["after"] and request["actor"] == "ai" and not owner_basis(request) and sources:
            require_event_date(request["after"], sources, None, root=self.root)
        verified = {**request, "sources": sources}
        if request["field"] in PLAN_DATES:
            _check_plan_date(self.root, record, before, verified)
        elif (request["field"] == "forecast" and request["after"] != before
              and request["actor"] == "ai" and not owner_basis(request)):
            if entries is None:
                entries = read_entries(record, context["path"], root=self.root)
            if owner_date_protected(before, latest_forecast(entries)):
                raise ValueError("Для изменения ручного прогноза нужны owner_confirmed=true и пояснение в reason.")
        impact = date_impact(self.planning, record, request["field"], request["after"])
        revision = payload_hash(["schedule", record["id"], record["revision"], verified,
                                 sorted(p["id"] for p in context["plans"]), impact])
        return {**context, **verified, **impact, "before": before, "revision": revision, "changed": before != request["after"]}

    def preview(
        self, task_id: str, field: str, value: str | None, *, actor: str, reason: str | None = None,
        sources: list[dict[str, Any]] | None = None, owner_confirmed: bool = False,
        date_basis: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        request = _request(field, value, actor, reason, sources, owner_confirmed, date_basis=date_basis)
        with storage.vault_lock(self.root, write=False):
            path, _, record, header = self.planning.find("task", task_id)
            return self._preview(self._context(record, path), record, header, request)

    def apply(
        self, task_id: str, field: str, value: str | None, revision: str, *, actor: str,
        reason: str | None = None, sources: list[dict[str, Any]] | None = None, owner_confirmed: bool = False,
        date_basis: Mapping[str, Any] | None = None,
        receipt: Callable[[str], tuple[Path, bytes | None, bytes]] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{64}", revision):
            raise ValueError("Укажите версию из предварительного просмотра.")
        request = _request(field, value, actor, reason, sources, owner_confirmed, date_basis=date_basis)
        with storage.write_lock(self.root):
            path, data, record, header = self.planning.find("task", task_id)
            context = self._context(record, path)
            entries = (plan_date_entries(self.root, record, field) if field in PLAN_DATES
                       else read_entries(record, context["path"], root=self.root))
            existing = next((e for e in entries if e.get("revision") == revision), None)
            if existing:
                if existing.get("requestHash") != payload_hash(request):
                    raise storage.ConflictError("Для этого предпросмотра уже сохранено другое изменение.")
                change = next(resolved_history(self.root, [{k: v for k, v in existing.items() if k != "requestHash"}]))
                return {**context, "field": field, "revision": revision, "changed": False, "replayed": True,
                        "before": change["before"], "after": value, "change": change}
            try:
                proposal = self._preview(context, record, header, request, entries=entries)
            except (ValueError, FileNotFoundError) as error:
                raise storage.ConflictError("Карточка или основание изменились. Повторите предпросмотр.") from error
            if revision != proposal["revision"]:
                raise storage.ConflictError("Задача, состав планов или основание изменились. Повторите предпросмотр.")
            if not proposal["changed"]:
                return {**proposal, "replayed": False, "change": None}
            change = {**request, "sources": proposal["sources"], "updated": datetime.now(timezone.utc).isoformat(),
                      "revision": revision, "requestHash": payload_hash(request), "before": proposal["before"]}
            updated, (s_path, s_before, s_after) = prepare_change(self.root, record, header, change, entries)
            saved, _ = storage.parse_record(path, updated, kinds=("task",), optional_scalars=TASK_SCALARS)
            state_store.apply_revision(self.root, saved, state_bytes=s_after)
            changes: list[FileChange] = [(path, data, updated), (s_path, s_before, s_after, path)]
            if receipt is not None:
                changes.append(receipt(saved["revision"]))
            plan_transaction.publish(self.root, changes)
            entry = ({k: v for k, v in change.items() if k != "requestHash"} if field in PLAN_DATES
                     else schedule_history(saved, context["path"], root=self.root)[-1])
            return {**proposal, field: value, "taskRevision": saved["revision"], "replayed": False, "change": entry}

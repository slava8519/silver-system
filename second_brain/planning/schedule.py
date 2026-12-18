"""Forecasts and confirmed completion dates on shared Markdown task cards."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

from datetime import date, datetime, timezone
import hashlib
import json
import re

from ..core import plan_transaction, state_store, storage
from ..core.evidence import linked_source, verify_sources
from ..okr.api import observation_reference, protect_evidence_text
from ..people.visibility_api import require_shared_sources
from .plan_core import TASK_SCALARS, current_field, validate_due
from .planning import Planning


_LABELS = {"forecast": "Прогноз", "completed": "Факт завершения"}
_MARK = " <!-- brain-schedule: "


def payload_hash(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _validate_entry(change: Mapping[str, Any], seen: set[str]) -> dict[str, Any]:
    if not isinstance(change, dict):
        raise ValueError
    token = change["revision"]
    if (not re.fullmatch("[0-9a-f]{64}", token) or token in seen or change["field"] not in _LABELS
            or not re.fullmatch("[0-9a-f]{64}", change["requestHash"])
            or change["actor"] not in ("ai", "manual") or type(change["ownerConfirmed"]) is not bool):
        raise ValueError
    validate_due(change["before"])
    validate_due(change["after"])
    sources = [linked_source(s, allow_originals=True) for s in change["sources"]]
    seen.add(token)
    return {**change, "sources": sources}


def entry_to_state(entry: Mapping[str, Any]) -> dict[str, Any]:
    cleaned = {k: v for k, v in entry.items() if k not in ("path", "line")}
    cleaned["sources"] = [{k: v for k, v in s.items() if k != "href"} for s in cleaned["sources"]]
    return cleaned


def _legacy_entries(record: Mapping[str, Any], path: str) -> list[dict[str, Any]]:
    entries = []
    seen: set[str] = set()
    for number, line in enumerate(record["body"].splitlines(), record["body_start"]):
        if _MARK not in line:
            continue
        try:
            if not line.startswith("- ") or not line.endswith(" -->"):
                raise ValueError
            change = _validate_entry(json.loads(line.rsplit(_MARK, 1)[1][:-4]), seen)
        except (TypeError, KeyError, ValueError) as error:
            raise storage.ConflictError(f"Проверьте запись истории дат в {path}, строка {number}.") from error
        entries.append({**change, "path": path, "line": number})
    return entries


def read_entries(record: Mapping[str, Any], path: str, *, root: Path | None = None) -> list[dict[str, Any]]:
    present, raw = state_store.get_domain(root, "task", record.get("id"), "scheduleHistory")
    if present and root is not None:
        state_rel = state_store.relative_path(root, "task", record["id"])
        if not isinstance(raw, list):
            raise storage.ConflictError(f"Проверьте историю дат в {state_rel}.")
        entries = []
        seen: set[str] = set()
        for item in raw:
            try:
                change = _validate_entry(item, seen)
            except (TypeError, KeyError, ValueError) as error:
                raise storage.ConflictError(f"Проверьте запись истории дат в {state_rel}.") from error
            entries.append({**change, "path": path, "line": 0})
        return entries
    return _legacy_entries(record, path)


def schedule_history(record: Mapping[str, Any], relative_path: str, *, root: Path | None = None) -> list[dict[str, Any]]:
    """Return authored changes, oldest first, with clickable original evidence."""
    return [{k: v for k, v in entry.items() if k != "requestHash"}
            for entry in read_entries(record, relative_path, root=root)]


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
    owner_confirmed: bool,
) -> dict[str, Any]:
    if not isinstance(field, str) or field not in _LABELS:
        raise ValueError("Выберите прогноз или факт завершения.")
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
    if field == "completed":
        if value and value > date.today().isoformat():
            raise ValueError("Факт завершения нельзя датировать будущим днём.")
        if not sources and not (reason and (actor == "manual" or owner_confirmed)):
            raise ValueError("Для факта завершения нужен источник или пояснение с подтверждением владельца.")
    return {"field": field, "after": value, "actor": actor, "reason": reason, "sources": sources,
            "ownerConfirmed": owner_confirmed}


def prepare_change(
    root: Path, record: Mapping[str, Any], header: bytes, change: Mapping[str, Any],
    entries: list[dict[str, Any]],
) -> tuple[bytes, tuple[Path, bytes | None, bytes]]:
    header = storage.patch_header(header, record, {change["field"]: change["after"]})
    updated = header + record["body"].encode("utf-8")
    state_entries = [entry_to_state(entry) for entry in entries] + [entry_to_state(change)]
    state_op = state_store.prepare_domains(root, "task", record["id"], {"scheduleHistory": state_entries})
    return updated, state_op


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
                "due": record.get("due"), "forecast": record.get("forecast"), "completed": record.get("completed"),
                "taskRevision": record["revision"], "plans": plans}

    def _preview(
        self, context: Mapping[str, Any], record: Mapping[str, Any], header: bytes, request: Mapping[str, Any],
    ) -> dict[str, Any]:
        before = current_field(record, header, request["field"])
        check_completion = request["field"] == "completed" and not owner_basis(request)
        cited_forecast = request["field"] == "forecast" and request["sources"] and request["actor"] == "ai"
        sources = verify_sources(self.root, request["sources"], allow_originals=True,
                                 forecast_date=request["after"] if cited_forecast else None,
                                 completion_date=request["after"] if check_completion else None,
                                 clear_completion=check_completion and before is not None and request["after"] is None)
        require_shared_sources(self.root, sources)
        verified = {**request, "sources": sources}
        revision = payload_hash(["schedule", record["id"], record["revision"], verified,
                          sorted(p["id"] for p in context["plans"])])
        return {**context, **verified, "before": before, "revision": revision, "changed": before != request["after"]}

    def preview(
        self, task_id: str, field: str, value: str | None, *, actor: str, reason: str | None = None,
        sources: list[dict[str, Any]] | None = None, owner_confirmed: bool = False,
    ) -> dict[str, Any]:
        request = _request(field, value, actor, reason, sources, owner_confirmed)
        path, _, record, header = self.planning.find("task", task_id)
        return self._preview(self._context(record, path), record, header, request)

    def apply(
        self, task_id: str, field: str, value: str | None, revision: str, *, actor: str,
        reason: str | None = None, sources: list[dict[str, Any]] | None = None, owner_confirmed: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{64}", revision):
            raise ValueError("Укажите версию из предварительного просмотра.")
        request = _request(field, value, actor, reason, sources, owner_confirmed)
        with storage.write_lock(self.root):
            path, data, record, header = self.planning.find("task", task_id)
            context = self._context(record, path)
            entries = read_entries(record, context["path"], root=self.root)
            existing = next((e for e in entries if e["revision"] == revision), None)
            if existing:
                if existing["requestHash"] != payload_hash(request):
                    raise storage.ConflictError("Для этого предпросмотра уже сохранено другое изменение.")
                change = next(resolved_history(self.root, [{k: v for k, v in existing.items() if k != "requestHash"}]))
                return {**context, "field": field, "revision": revision, "changed": False, "replayed": True,
                        "before": change["before"], "after": value, "change": change}
            try:
                proposal = self._preview(context, record, header, request)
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
            plan_transaction.publish(self.root, [(path, data, updated), (s_path, s_before, s_after, path)])
            entry = schedule_history(saved, context["path"], root=self.root)[-1]
            return {**proposal, field: value, "taskRevision": saved["revision"], "replayed": False, "change": entry}

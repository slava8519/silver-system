"""Optional edge weights and sourced readiness of canonical task cards."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, localcontext
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..people.visibility_api import require_shared_sources
from ..core import brief, evidence, state_store, storage
from ..core.project_layout import MAX_STREAM_SOURCES
from ..work import api as plan_core
from ..work.api import closed_metadata
from . import readiness_api
from .okr import KeyResults
from .readiness_events import citation_key, validate_estimate, work_event
from .okr_core import check_write_base, latest_observation, measured_date, require_line, valid_revision
from ..core.api import build_file_guards as tx_guards, build_tx_entry as tx_entry
from .weight_history import link_history
from .okr_readiness import (
    COUNT_PAIR_RE,
    GOAL_FORMULA,
    INCLUDED_GOAL_MEAN,
    INTEGER_PATTERN,
    READINESS_KINDS,
    PLAN_FORMULA,
    READING_MARKER,
    TASK_FORMULA,
    WEIGHT_MARKER,
    add_edge_shares,
    bounded_number,
    check_fact_evidence,
    diagnose_readings,
    goal_progress,
    legacy_readings,
    legacy_weights,
    iter_marked,
    mean_progress,
    plain_decimal,
    decimal_quotient,
    reading_to_state,
    read_readings,
    resolve_reading,
    progress_result,
    retained_progress,
    weight_share,
    task_progress,
    task_readings,
    validate_reading,
    validate_state_weights,
    weighted_progress,
    read_weights,
    weights_to_state,
    add_board_shares,
    current_readiness,
    enrich_board,
    enrich_frozen_contributions,
    weight_fields,
)


def enrich_card(root: Path, card: dict[str, Any]) -> None:
    # Live KR cards can also be opened independently of the period page.
    if card.get("planId"):
        service = KeyResults(root)
        try:
            plan = service.planning.find("plan", card["planId"])[2]
        except FileNotFoundError:
            plan = None  # An independently opened result can outlive its period card.
        # A cancelled sibling can change the selected KR's effective weight
        # even when there are no explicit exclusions on the plan.
        if plan is not None and closed_metadata(plan) is None:
            board = service.board(plan["id"])
            parent = next((g for g in board["objectives"] if g["id"] == card["objectiveId"]), None)
            selected = next((kr for kr in parent["results"] if kr["id"] == card["id"]), None) if parent else None
            if parent is None or selected is None or selected["revision"] != card["revision"]:
                raise storage.ConflictError("Ключевой результат изменился. Откройте его ещё раз.")
            card["progress"] = selected["progress"]
            card["effectiveWeight"] = parent["progress"]["effectiveWeights"][card["id"]]
            if selected.get("exclusion"):
                card["exclusion"] = selected["exclusion"]
            rows = {row["id"]: row for row in board["items"]}
            for task in card["tasks"]:
                row = rows[task["id"]]
                task.update(readiness=row["readiness"], revision=row["revision"])
                for key in ("resolution", "excludedFromCalculation"):
                    if key in row:
                        task[key] = row[key]
                exclusion = row.get("exclusion") or selected.get("exclusion")
                if exclusion:
                    task["exclusion"] = exclusion
            return
    readings = task_readings(root, card["tasks"])
    resolutions = {
        t["id"]: t["resolution"]
        for t in card["tasks"]
        if isinstance(t.get("resolution"), dict)
    }
    cancelled = {tid for tid, res in resolutions.items() if res.get("status") == "cancelled"}
    for t in card["tasks"]:
        if t["id"] in cancelled:
            t["excludedFromCalculation"] = True
    normalize = card.get("normalizeTaskWeights", False)
    card["progress"] = task_progress(readings.keys(), card["taskWeights"], readings, excluded=cancelled,
                                     resolutions=resolutions, normalize=normalize)
    weights = {key: card["taskWeights"].get(key) for key in readings}
    add_edge_shares(card["progress"], weights, TASK_FORMULA, normalize=normalize)


def _decision_source_keys(row: Mapping[str, Any]) -> Counter[tuple[Any, ...]]:
    items = row.get("sources") or ([row["source"]] if row.get("source") else [])
    return Counter(
        (
            citation_key(src),
            tuple(src["literal_span"]) if src.get("literal_span") is not None else None,
        )
        for src in items
    )


def _same_readiness_decision(
    same_day: Mapping[str, Any],
    decision: Mapping[str, Any],
    *,
    explicit_work_event_id: str | None,
) -> bool:
    for field in ("value", "date", "kind", "actor", "reason", "count", "origin"):
        if same_day.get(field) != decision.get(field):
            return False
    if bool(same_day.get("ownerConfirmed")) != bool(decision.get("ownerConfirmed")):
        return False
    if explicit_work_event_id is not None and same_day.get("workEventId") != explicit_work_event_id:
        return False
    return _decision_source_keys(same_day) == _decision_source_keys(decision)


def _validate_readiness_inputs(
    value: str | int | float,
    date: str,
    kind: str,
    revision: str,
    actor: str,
    reason: str | None,
    source: object,
    sources: Sequence[object] | None,
    work_event_id: str | None,
    owner_confirmed: bool,
    count: Sequence[int] | None,
) -> tuple[str, str, str | None, str | None, list[Any], bool, bool]:
    valid_revision(revision)
    norm_value = bounded_number(value, 100)
    norm_date = measured_date(date, observed=kind == "fact" or (actor == "ai" and not owner_confirmed))
    if kind not in ("fact", "estimate") or actor not in ("ai", "manual") or type(owner_confirmed) is not bool:
        raise ValueError("Проверьте вид готовности, автора и подтверждение владельца.")
    norm_reason = require_line(reason, "основание") if reason is not None else None
    norm_event_id = require_line(work_event_id, "ID события работы") if work_event_id is not None else None
    if sources is not None:
        if (isinstance(sources, (str, bytes)) or not isinstance(sources, Sequence)
                or not sources or len(sources) > MAX_STREAM_SOURCES):
            raise ValueError(f"Укажите от 1 до {MAX_STREAM_SOURCES} ссылок на источники.")
        if source is not None and list(sources) != [source]:
            raise ValueError("Укажите либо source, либо список sources без расхождений.")
    raw_sources = list(sources) if sources is not None else ([source] if source is not None else [])
    explicit_sources = sources is not None
    manual = actor == "manual" or owner_confirmed
    if not raw_sources and not (manual and norm_reason):
        raise ValueError("Укажите источник или явное основание владельца.")
    if count is not None and (kind != "fact" or not raw_sources):
        raise ValueError("Для счётчика нужны вид fact и цитата источника.")
    return norm_value, norm_date, norm_reason, norm_event_id, raw_sources, explicit_sources, manual


def prepare_readiness(
    root: Path | str,
    task_id: str,
    *,
    value: str | int | float,
    date: str,
    kind: str,
    revision: str,
    actor: str,
    reason: str | None = None,
    source: object = None,
    sources: Sequence[object] | None = None,
    work_event_id: str | None = None,
    owner_confirmed: bool = False,
    count: Sequence[int] | None = None,
    from_gantt: bool = False,
) -> dict[str, Any]:
    """Validate and stage task readiness update under caller's write_lock without writing to disk."""
    vault_root = Path(root).expanduser().resolve()
    norm_value, norm_date, norm_reason, norm_event_id, raw_sources, explicit_sources, manual = (
        _validate_readiness_inputs(
            value, date, kind, revision, actor, reason, source, sources,
            work_event_id, owner_confirmed, count,
        )
    )
    fp = hashlib.sha256(json.dumps({
        "command": "task.readiness", "taskId": task_id, "value": norm_value, "date": norm_date,
        "kind": kind, "actor": actor, "ownerConfirmed": owner_confirmed, "reason": norm_reason,
        "workEventId": norm_event_id, "count": list(count) if count is not None else None,
        "fromGantt": from_gantt,
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()

    planning = plan_core.PlanStore(vault_root, readiness_api)
    with storage.write_lock(vault_root):
        path, original, record, _ = planning.find("task", task_id)
        verified_sources: list[dict[str, Any]] = []
        full_lines: list[str] = []
        for item in raw_sources:
            verified, line_text = evidence.verify_source_line(vault_root, item, allow_originals=True)
            verified_sources.append(dict(verified))
            full_lines.append(line_text)
        if verified_sources:
            require_shared_sources(vault_root, verified_sources)
            if kind == "fact" and (count is not None or not (manual and norm_reason)):
                primary = verified_sources[0]
                check_fact_evidence(
                    norm_value, norm_date, primary["quote"], count=count,
                    full_line=full_lines[0], literal_span=primary.get("literal_span"),
                )
        decision: dict[str, Any] = {
            "value": norm_value, "date": norm_date, "kind": kind, "actor": actor,
            "ownerConfirmed": owner_confirmed, "reason": norm_reason,
            "source": verified_sources[0] if verified_sources else None,
        }
        if verified_sources and explicit_sources:
            decision["sources"] = verified_sources
        if norm_event_id is not None:
            decision["workEventId"] = norm_event_id
        if from_gantt:
            decision["origin"] = "gantt"
        if count is not None:
            decision["count"] = list(count)
        rows = read_readings(record, root=vault_root)
        latest = latest_observation(rows)
        same_day = next((r for r in reversed(rows) if r["date"] == norm_date), None)
        if same_day and _same_readiness_decision(same_day, decision, explicit_work_event_id=norm_event_id):
            receipt = {**planning.summary(path, record), "readiness": resolve_reading(vault_root, latest)}
            return {
                "tx_ops": [], "entries": [], "guards": [],
                "target_kind": "task", "target_id": task_id,
                "summary": {"action": "task.readiness", "taskId": task_id, "value": norm_value,
                            "date": norm_date, "kind": kind, "actor": actor, "replayed": True,
                            "updatedPaths": [], "entryCount": 0},
                "result": receipt, "request_fingerprint": fp,
            }
        if revision != record["revision"]:
            raise storage.ConflictError("Карточка задачи изменилась. Перечитайте её готовность.")
        protected = same_day or (latest if latest and norm_date >= latest["date"] else None)
        if kind == "estimate" and not manual:
            validate_estimate(
                vault_root, record, rows, latest, decision,
                full_lines[0] if full_lines else "", explicit_sources=explicit_sources,
            )
        else:
            if protected and not manual and (
                protected["actor"] == "manual" or protected["ownerConfirmed"]
                or (protected["kind"] == "fact" and kind == "estimate")
            ):
                raise storage.ConflictError("Для изменения подтверждённой готовности нужно явное решение владельца.")
            if norm_event_id is not None:
                decision["workEventId"] = work_event(
                    vault_root, record, rows, latest, decision,
                    full_lines[0] if full_lines else "", explicit_sources=explicit_sources,
                )
        decision["recordedAt"] = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        stored_rows = [*(reading_to_state(r) for r in rows), reading_to_state(decision)]
        target, before, after = state_store.prepare_domains(vault_root, "task", task_id, {"readiness": stored_rows})
        if revision != state_store.effective_revision(vault_root, "task", task_id, record["md_revision"], state_bytes=before):
            raise storage.ConflictError("Изменилась история готовности задачи. Перечитайте её.")
        saved = state_store.parse_state(vault_root, target, after, expected_kind="task", expected_id=task_id)
        serialized = saved.get("readiness")
        if not isinstance(serialized, list) or serialized != stored_rows:
            raise storage.ConflictError("Не удалось подготовить историю готовности. Изменения не сохранены.")
        new_row = validate_reading(serialized[-1], line=0, error_message=None)
        prospective = sorted([*rows, new_row], key=lambda row: row["date"])
        updated = state_store.apply_revision(vault_root, record.copy(), state_bytes=after)
        resolved = resolve_reading(vault_root, latest_observation(prospective))
        receipt = {**planning.summary(path, updated), "readiness": resolved}
        if path.is_symlink() or path.read_bytes() != original:
            raise storage.ConflictError("Карточка задачи изменилась. Перечитайте её готовность.")
        entries = [tx_entry(vault_root, target, before, after, record_kind="task", record_id=task_id, paired_path=path)]
        return {
            "tx_ops": [(target, before, after)],
            "entries": entries,
            "guards": tx_guards(entries),
            "target_kind": "task",
            "target_id": task_id,
            "summary": {
                "action": "task.readiness", "taskId": task_id, "value": norm_value,
                "date": norm_date, "kind": kind, "actor": actor, "replayed": False,
                "updatedPaths": [entries[0]["rel_path"]], "entryCount": 1,
            },
            "result": receipt,
            "request_fingerprint": fp,
        }


class Progress:
    def __init__(self, root: Path | str) -> None:
        self.results = KeyResults(root)
        self.planning = self.results.planning
        self.root = self.results.root

    def set_weight(
        self, result_id: str, *, weight: str | int | float | None, revision: str, task_id: str | None = None,
        preview: bool = False,
    ) -> dict[str, Any]:
        valid_revision(revision)
        if type(preview) is not bool:
            raise ValueError("Укажите логическое значение preview.")
        if weight is not None:
            weight = bounded_number(weight, 1)
        lock = storage.vault_lock(self.root, write=False) if preview else storage.write_lock(self.root)
        with lock:
            entry = self.results.find(result_id)
            path, _, record, _ = entry
            parent_id = record.get("objective_id")
            if parent_id:
                parent = self.results.objective(parent_id)
                self.results.active_plan(parent["planId"])
            weights = read_weights(record, root=self.root)
            if task_id is not None:
                ids, _ = plan_core.membership(record["body"], root=self.root, record=record, card_path=path)
                if task_id not in ids:
                    raise ValueError("Сначала свяжите эту задачу с ключевым результатом.")
                key = ("task", task_id)
                cancelled_ids = {
                    task["id"] for _, _, task, _ in self.planning.entries("task", set(ids) - {task_id})
                    if storage.validate_resolution(task.get("resolution")) == "cancelled"
                }
                other_weights = [
                    weights[("task", i)][1] for i in ids
                    if i != task_id and i not in cancelled_ids and ("task", i) in weights
                ]
            else:
                if not parent_id:
                    raise ValueError("Сначала привяжите ключевой результат к цели периода.")
                key = ("objective", parent_id)
                other_weights = [weight_fields(kr, root=self.root)["weight"] for _, _, kr, _ in self.results.entries({parent_id})
                                 if kr["id"] != result_id]
            current = weights.get(key)
            answer: dict[str, Any] = {"id": result_id, "path": path.relative_to(self.root).as_posix(),
                                      "revision": record["revision"], "weight": weight, "taskId": task_id,
                                      "objectiveId": parent_id, **({"preview": True} if preview else {})}
            previous = current[1] if current else None
            if record["revision"] != revision and (preview or previous != weight):
                raise storage.ConflictError("Вес или карточка изменились. Перечитайте ключевой результат.")
            if previous == weight:
                return answer
            with localcontext() as ctx:
                ctx.prec = 600
                if weight is not None and Decimal(weight) + sum(Decimal(w) for w in other_weights if w is not None) > 1:
                    raise ValueError("Сумма весов превышает 1. Сначала уменьшите другой вес.")
            if preview:
                return answer
            updated_weights = dict(weights)
            if weight is None:
                updated_weights.pop(key, None)
            else:
                updated_weights[key] = (None, weight)
            history = link_history(self.root, result_id)
            history.append({"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                            "kind": key[0] + "Weight", "id": key[1], "previousWeight": previous, "weight": weight})
            target, before, state_bytes = state_store.prepare_domains(self.root, "key_result", result_id, {
                "weights": weights_to_state(updated_weights), "linksHistory": history,
            })
            check_write_base(self.root, entry, before)
            target.parent.mkdir(parents=True, exist_ok=True)
            storage.replace_bytes(target, before, state_bytes)
            new_rev = state_store.effective_revision(
                self.root, "key_result", result_id, record["md_revision"], state_bytes=state_bytes
            )
            return {**answer, "revision": new_rev}

    def readiness(self, task_id: str, *, limit: int = 20, offset: int = 0) -> dict[str, Any]:
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
            raise ValueError("Укажите размер страницы 1–100 и неотрицательное смещение.")
        with storage.vault_lock(self.root, write=False):
            path, _, record, _ = self.planning.find("task", task_id)
            summary = self.planning.summary(path, record)
            try:
                rows = read_readings(record, root=self.root)
            except storage.ConflictError:
                return {**summary, "diagnostic": diagnose_readings(self.root, task_id), "readiness": None,
                        "items": [], "total": 0, "truncated": False, "limit": limit, "offset": offset}
            sources: dict[Path, Any] = {}
            page = brief.page(reversed(rows), limit, offset)
            return {**summary, **page, "limit": limit, "offset": offset,
                    "readiness": resolve_reading(self.root, latest_observation(rows), sources=sources),
                    "items": [resolve_reading(self.root, row, sources=sources) for row in page["items"]]}

    def set_readiness(
        self,
        task_id: str,
        *,
        value: str | int | float,
        date: str,
        kind: str,
        revision: str,
        actor: str,
        reason: str | None = None,
        source: object = None,
        sources: Sequence[object] | None = None,
        work_event_id: str | None = None,
        owner_confirmed: bool = False,
        count: Sequence[int] | None = None,
        from_gantt: bool = False,
    ) -> dict[str, Any]:
        with storage.write_lock(self.root):
            prepared = prepare_readiness(
                self.root,
                task_id,
                value=value,
                date=date,
                kind=kind,
                revision=revision,
                actor=actor,
                reason=reason,
                source=source,
                sources=sources,
                work_event_id=work_event_id,
                owner_confirmed=owner_confirmed,
                count=count,
                from_gantt=from_gantt,
            )
            if prepared["tx_ops"]:
                storage.publish_transaction(self.root, prepared["tx_ops"])
            return dict(prepared["result"])

"""Optional edge weights and sourced readiness of canonical task cards."""

from decimal import Decimal, Inexact, localcontext
from fractions import Fraction
import hashlib
import json
import re

from . import brief, evidence, plan_scope_rules, planning, state_store, storage
from .cycle_snapshots import closed_metadata
from .okr import KeyResults
from .okr_core import _latest_observation, _measured_date, _text, _valid_revision
from .okr_readiness import (
    _COUNT_PAIR,
    _GOAL_FORMULA,
    _INCLUDED_GOAL_MEAN,
    _INTEGER,
    _KIND,
    _PLAN_FORMULA,
    _READING,
    _TASK_FORMULA,
    _WEIGHT,
    _add_edge_shares,
    _bounded_number,
    _check_readiness_fact,
    _goal_progress,
    _legacy_readings,
    _legacy_weights,
    _marked,
    _mean,
    _plain,
    _quotient,
    _reading_to_state,
    _readings,
    _resolve,
    _result,
    _retained_progress,
    _share,
    _task_progress,
    _task_readings,
    _validate_reading,
    _validate_state_weights,
    _weighted,
    _weights,
    _weights_to_state,
    add_board_shares,
    current_readiness,
    enrich_board,
    enrich_frozen_contributions,
    weight_fields,
)


def enrich_card(root, card):
    # Live KR cards can also be opened independently of the period page.
    if card.get("planId"):
        service = KeyResults(root)
        try:
            plan = service.planning._find("plan", card["planId"])[2]
        except FileNotFoundError:
            plan = None  # An independently opened result can outlive its period card.
        active = plan is not None and closed_metadata(plan) is None
        if active:
            card["effectiveWeight"] = card.get("weight")
        if active and plan_scope_rules.decisions(plan, root=root):
            board = service.board(plan["id"])
            parent = next((g for g in board["objectives"] if g["id"] == card["objectiveId"]), None)
            selected = next((kr for kr in parent["results"] if kr["id"] == card["id"]), None) if parent else None
            if selected is None or selected["revision"] != card["revision"]:
                raise storage.ConflictError("Ключевой результат изменился. Откройте его ещё раз.")
            card["progress"] = selected["progress"]
            card["effectiveWeight"] = parent["progress"]["effectiveWeights"][card["id"]]
            if selected.get("exclusion"):
                card["exclusion"] = selected["exclusion"]
            rows = {row["id"]: row for row in board["items"]}
            for task in card["tasks"]:
                row = rows[task["id"]]
                task.update(readiness=row["readiness"], revision=row["revision"])
                exclusion = row.get("exclusion") or selected.get("exclusion")
                if exclusion:
                    task["exclusion"] = exclusion
            return
    readings = _task_readings(root, card["tasks"])
    resolutions = {
        t["id"]: t["resolution"]
        for t in card["tasks"]
        if isinstance(t.get("resolution"), dict)
    }
    cancelled = {tid for tid, res in resolutions.items() if res.get("status") == "cancelled"}
    for t in card["tasks"]:
        if t["id"] in cancelled:
            t["excludedFromCalculation"] = True
    card["progress"] = _task_progress(readings.keys(), card["taskWeights"], readings, excluded=cancelled, resolutions=resolutions)
    weights = {key: card["taskWeights"].get(key) for key in readings}
    _add_edge_shares(card["progress"], weights, _TASK_FORMULA)


class Progress:
    def __init__(self, root):
        self.results = KeyResults(root)
        self.planning = self.results.planning
        self.root = self.results.root

    def set_weight(self, result_id, *, weight, revision, task_id=None):
        _valid_revision(revision)
        if weight is not None:
            weight = _bounded_number(weight, 1)
        with storage._write_lock(self.root):
            path, data, record, header = self.results._find(result_id)
            parent_id = record.get("objective_id")
            if parent_id:
                parent = self.results._objective(parent_id)
                self.results._active_plan(parent["planId"])
            weights = _weights(record, root=self.root)
            if task_id is not None:
                ids, _ = planning._membership(record["body"], root=self.root, record=record, card_path=path)
                if task_id not in ids:
                    raise ValueError("Сначала свяжите эту задачу с ключевым результатом.")
                key = ("task", task_id)
                cancelled_ids = set()
                for tid in ids:
                    if tid == task_id:
                        continue
                    present_res, raw_res = state_store.get_domain(self.root, "task", tid, "resolution")
                    if present_res and isinstance(raw_res, dict) and raw_res.get("status") == "cancelled":
                        cancelled_ids.add(tid)
                other_weights = [
                    weights[("task", i)][1] for i in ids
                    if i != task_id and i not in cancelled_ids and ("task", i) in weights
                ]
            else:
                if not parent_id:
                    raise ValueError("Сначала привяжите ключевой результат к цели периода.")
                key = ("objective", parent_id)
                other_weights = [weight_fields(kr, root=self.root)["weight"] for _, _, kr, _ in self.results._entries({parent_id})
                                 if kr["id"] != result_id]
            current = weights.get(key)
            answer = {"id": result_id, "path": path.relative_to(self.root).as_posix(), "revision": record["revision"],
                      "weight": weight, "taskId": task_id, "objectiveId": parent_id}
            if (current[1] if current else None) == weight:
                return answer
            if record["revision"] != revision:
                raise storage.ConflictError("Вес или карточка изменились. Перечитайте ключевой результат.")
            with localcontext() as ctx:
                ctx.prec = 600
                if weight is not None and Decimal(weight) + sum(Decimal(w) for w in other_weights if w is not None) > 1:
                    raise ValueError("Сумма весов превышает 1. Сначала уменьшите другой вес.")
            updated_weights = dict(weights)
            if weight is None:
                updated_weights.pop(key, None)
            else:
                updated_weights[key] = (None, weight)
            _, state_bytes = state_store.write_domain(
                self.root, "key_result", result_id, "weights", _weights_to_state(updated_weights)
            )
            new_rev = state_store.effective_revision(
                self.root, "key_result", result_id, record["md_revision"], state_bytes=state_bytes
            )
            return {**answer, "revision": new_rev}

    def readiness(self, task_id, *, limit=20, offset=0):
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
            raise ValueError("Укажите размер страницы 1–100 и неотрицательное смещение.")
        with storage._vault_lock(self.root, write=False):
            path, _, record, _ = self.planning._find("task", task_id)
            rows = _readings(record, root=self.root)
            page = brief.page(reversed(rows), limit, offset)
            return {**self.planning._summary(path, record), **page, "limit": limit, "offset": offset,
                    "readiness": _resolve(self.root, _latest_observation(rows)),
                    "items": [_resolve(self.root, row) for row in page["items"]]}

    def set_readiness(self, task_id, *, value, date, kind, revision, actor, reason=None, source=None,
                      owner_confirmed=False, count=None, from_gantt=False):
        _valid_revision(revision)
        value = _bounded_number(value, 100)
        date = _measured_date(date, observed=kind == "fact")
        if kind not in ("fact", "estimate") or actor not in ("ai", "manual") or type(owner_confirmed) is not bool:
            raise ValueError("Проверьте вид готовности, автора и подтверждение владельца.")
        if reason is not None:
            reason = _text(reason, "основание")
        manual = actor == "manual" or owner_confirmed
        if source is None and not (manual and reason):
            raise ValueError("Укажите источник или явное основание владельца.")
        if count is not None and (kind != "fact" or source is None):
            raise ValueError("Для счётчика нужны вид fact и цитата источника.")
        with storage._write_lock(self.root):
            path, original, record, header = self.planning._find("task", task_id)
            if source is not None:
                source, full_line = evidence.verify_source_line(self.root, source, allow_originals=True)
                if kind == "fact" and (count is not None or not (manual and reason)):
                    _check_readiness_fact(value, date, source["quote"], count=count, full_line=full_line)
            decision = {"value": value, "date": date, "kind": kind, "actor": actor, "ownerConfirmed": owner_confirmed,
                        "reason": reason, "source": source}
            if from_gantt:
                decision["origin"] = "gantt"
            if count is not None:
                decision["count"] = list(count)
            rows = _readings(record, root=self.root)
            latest = _latest_observation(rows)
            same_day = next((r for r in reversed(rows) if r["date"] == date), None)
            if same_day:
                previous = {k: same_day.get(k) for k in decision}
                if previous["source"]:
                    previous["source"] = {k: v for k, v in previous["source"].items() if k != "href"}
                if previous == decision and same_day.get("count") == decision.get("count"):
                    return {**self.planning._summary(path, record), "readiness": _resolve(self.root, latest)}
            if revision != record["revision"]:
                raise storage.ConflictError("Карточка задачи изменилась. Перечитайте её готовность.")
            protected = same_day or (latest if latest and date >= latest["date"] else None)
            if protected and not manual and (protected["actor"] == "manual" or protected["ownerConfirmed"]
                                             or (protected["kind"] == "fact" and kind == "estimate")):
                raise storage.ConflictError("Для изменения подтверждённой готовности нужно явное решение владельца.")
            stored_rows = [*(_reading_to_state(r) for r in rows), _reading_to_state(decision)]
            _, state_bytes = state_store.write_domain(self.root, "task", task_id, "readiness", stored_rows)
            updated_record = state_store.apply_revision(self.root, dict(record), state_bytes=state_bytes)
            latest = _latest_observation(_readings(updated_record, root=self.root))
            return {**self.planning._summary(path, updated_record), "readiness": _resolve(self.root, latest)}

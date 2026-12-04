"""Optional edge weights and sourced readiness of canonical task cards."""

from decimal import Decimal, Inexact, localcontext
from fractions import Fraction
import hashlib
import json
import re

from . import brief, evidence, planning, state_store, storage
from .markdown_sections import fenced_lines, has_marker
from .okr import (KeyResults, _GROUPED_INTEGER, _UNGROUP, _check_date, _check_quote, _dated_observation,
                  _is_reported_quantity, _latest_observation, _measured_date, _number, _text, _valid_revision)


_WEIGHT = " <!-- okr-edge-weight: "
_READING = " <!-- task-readiness: "
_KIND = {"fact": "факт", "estimate": "оценка"}
_TASK_FORMULA = "Σ(вес задачи × готовность задачи)"
_GOAL_FORMULA = "Σ(вес КР × готовность КР)"
_PLAN_FORMULA = "Среднее арифметическое готовности всех целей"
_INCLUDED_GOAL_MEAN = "Среднее арифметическое готовности включённых целей"
_INTEGER = rf"(?:{_GROUPED_INTEGER}|[0-9]+)"
_COUNT_PAIR = re.compile(rf"(?<![\w.,:+−/\-])({_INTEGER})(?:\s*/\s*|\s+из\s+)({_INTEGER})"
                         r"(?![\w/:%+−-]|[.,][0-9])", re.IGNORECASE)


def _bounded_number(value, maximum):
    number = _number(value)
    if not 0 <= Decimal(number) <= maximum:
        raise ValueError(f"Укажите значение от 0 до {maximum}.")
    return number


def _check_readiness_fact(value, date, quote, *, count=None, full_line=None):
    if count is None:
        return _check_quote(value, "%", date, quote, full_line=full_line)
    if not isinstance(count, (list, tuple)) or len(count) != 2 or any(type(n) is not int for n in count):
        raise ValueError("Укажите целые числа выполненных работ и общего количества.")
    done, total = count
    if total <= 0 or not 0 <= done <= total:
        raise ValueError("Должно быть 0 ≤ выполнено ≤ всего, всего больше нуля.")
    supplied = Fraction(value)
    if 0 < done < total and supplied in (0, 100):
        raise ValueError("Для незавершённого ненулевого счётчика укажите процент между 0 и 100.")
    # Round half up at hundredths or at the higher precision supplied for a small remainder.
    scale = 10 ** max(2, len(value.partition(".")[2]))
    units, remainder = divmod(done * 100 * scale, total)
    rounded = Fraction(units + (2 * remainder >= total), scale)
    if supplied != rounded:
        raise ValueError("Процент готовности расходится с отношением выполнено / всего.")
    if full_line is None:
        line = quote
        dates = _check_date(date, line)
    else:
        line, quote, dates = _dated_observation(date, full_line, quote)
    for pair in _COUNT_PAIR.finditer(line):
        if any(start < pair.end() and pair.start() < end for start, end in dates):
            continue
        if [text.translate(_UNGROUP).lstrip("0") or "0" for text in pair.groups()] != [str(done), str(total)]:
            continue
        if any(span.start() <= pair.start() and pair.end() <= span.end() for span in re.finditer(re.escape(quote), line)):
            if full_line is None or _is_reported_quantity(line, pair.start(), pair.end()):
                return
    raise ValueError("В цитате нужна целая пара «выполнено из всего» или «выполнено/всего».")


def _marked(record, marker):
    if marker not in record["body"]:
        return
    lines = record["body"].splitlines()
    fenced, _ = fenced_lines(lines, comments=True)
    for index, line in enumerate(lines):
        if index not in fenced and has_marker(line, marker):
            visible, encoded = line.rsplit(marker, 1)
            try:
                if not encoded.endswith(" -->"):
                    raise ValueError
                data = json.loads(encoded[:-4])
                if not isinstance(data, dict):
                    raise ValueError
            except ValueError as error:
                raise storage.ConflictError(f'Проверьте запись в строке {index + record["body_start"]}.') from error
            yield index, visible, data


def _legacy_weights(record):
    rows = {}
    for index, visible, edge in _marked(record, _WEIGHT):
        label, separator, weight = visible.rpartition(" · вес ")
        key = (edge.get("kind"), edge.get("id"))
        try:
            if (not label.startswith("- ") or not separator or key[0] not in ("objective", "task")
                    or not isinstance(key[1], str) or not key[1] or key in rows):
                raise ValueError
            rows[key] = (index, _bounded_number(weight, 1))
        except ValueError as error:
            raise storage.ConflictError(f'Проверьте вес в строке {index + record["body_start"]}.') from error
    return rows


def _validate_state_weights(raw, location):
    if not isinstance(raw, dict):
        raise storage.ConflictError(f"Проверьте веса связей в файле состояния {location}.")
    rows = {}
    for kind in ("objective", "task"):
        bucket = raw.get(kind, {})
        if not isinstance(bucket, dict):
            raise storage.ConflictError(f"Проверьте веса связей в файле состояния {location}.")
        for identifier, weight in bucket.items():
            try:
                if not isinstance(identifier, str) or not identifier.strip():
                    raise ValueError
                rows[(kind, identifier)] = (None, _bounded_number(weight, 1))
            except (TypeError, ValueError) as error:
                raise storage.ConflictError(f"Проверьте вес в файле состояния {location}.") from error
    return rows


def _weights_to_state(rows):
    payload = {"objective": {}, "task": {}}
    for (kind, identifier), (_, value) in sorted(rows.items()):
        if kind in payload:
            payload[kind][identifier] = value
    return payload


def _weights(record, *, root=None):
    if root is not None:
        present, raw = state_store.get_domain(root, "key_result", record["id"], "weights")
        if present:
            return _validate_state_weights(raw, state_store.relative_path(root, "key_result", record["id"]))
    return _legacy_weights(record)


def weight_fields(record, *, root=None):
    rows = _weights(record, root=root)
    weight = rows.get(("objective", record.get("objective_id")))
    return {"weight": weight[1] if weight else None,
            "taskWeights": {key: item[1] for (kind, key), item in rows.items() if kind == "task"}}


def _validate_reading(data, *, line, error_message, visible=None):
    try:
        if not isinstance(data, dict):
            raise ValueError
        data = dict(data)
        date = _measured_date(data["date"])
        value = _bounded_number(data["value"], 100)
        kind = _KIND[data["kind"]]
        if visible is not None and not visible.startswith(f"- {date} · {value}% · {kind} · "):
            raise ValueError
        if data["actor"] not in ("ai", "manual") or type(data["ownerConfirmed"]) is not bool:
            raise ValueError
        reason = data["reason"]
        if reason is not None:
            _text(reason, "основание")
        owner_basis = reason and (data["actor"] == "manual" or data["ownerConfirmed"])
        count = data.get("count")
        if count is not None and (data["kind"] != "fact" or data["source"] is None):
            raise ValueError
        if data["source"] is not None:
            data["source"] = evidence.linked_source(data["source"], allow_originals=True)
            if data["kind"] == "fact" and (count is not None or not owner_basis):
                _check_readiness_fact(value, date, data["source"]["quote"], count=count)
        elif not owner_basis:
            raise ValueError
        return {**data, "line": line}
    except (KeyError, TypeError, ValueError) as error:
        raise storage.ConflictError(error_message) from error


def _legacy_readings(record):
    rows = []
    for index, visible, data in _marked(record, _READING):
        line = record["body_start"] + index
        rows.append(_validate_reading(data, line=line, visible=visible,
                                      error_message=f"Проверьте готовность в строке {line}."))
    return sorted(rows, key=lambda row: row["date"])


def _readings(record, *, root=None):
    if root is not None:
        present, raw = state_store.get_domain(root, "task", record["id"], "readiness")
        if present:
            location = state_store.relative_path(root, "task", record["id"])
            error_msg = f"Проверьте готовность в файле состояния {location}."
            if not isinstance(raw, list):
                raise storage.ConflictError(error_msg)
            rows = [_validate_reading(item, line=0, error_message=error_msg) for item in raw]
            return sorted(rows, key=lambda row: row["date"])
    return _legacy_readings(record)


def _reading_to_state(row):
    item = {k: v for k, v in row.items() if k != "line"}
    if item.get("source") is not None:
        item["source"] = {k: v for k, v in item["source"].items() if k != "href"}
    return item


def _resolve(root, row, *, sources=None):
    if not row:
        return None
    if row["source"] is None:
        return dict(row)
    try:
        source = evidence.resolve_source(root, row["source"], records=sources, allow_originals=True)
    except (ValueError, OSError):
        source = {**row["source"], "unavailable": True}
    return {**row, "source": source}


def current_readiness(root, record, *, sources=None):
    """Read the latest dated entry from this exact task revision, including a recorded zero."""
    return _resolve(root, _latest_observation(_readings(record, root=root)), sources=sources)


def _result(formula, count, value, weight_sum, missing_weights, missing_values, estimates):
    return {"formula": formula, "count": count, "value": value,
            "weightSum": weight_sum, "missingWeights": missing_weights, "missingValues": missing_values,
            "hasEstimates": estimates, "status": "complete" if value is not None else "incomplete"}


def _plain(value):
    result = format(value, "f")
    return result.rstrip("0").rstrip(".") if "." in result else result


def _quotient(numerator, denominator):
    with localcontext() as ctx:
        ctx.clear_flags()
        value = numerator / denominator
        if ctx.flags[Inexact]:
            value = value.quantize(Decimal("0.000001"))
        return _plain(value)


def _share(weight, total):
    # Finite decimal shares stay exact. Repeating shares use significant digits so
    # even a small positive share stays distinct from an expressly excluded edge.
    with localcontext() as ctx:
        ctx.prec = 600
        ctx.clear_flags()
        value = Decimal(weight) / total
        if ctx.flags[Inexact]:
            ctx.prec = 18
            value = +value
        return _plain(value)


def _add_edge_shares(progress, weights, formula):
    if not progress or not progress["formula"].startswith(formula):
        # Imported quarterly totals can use a separate, owner-defined calculation.
        return
    included = progress["contributions"]
    if len(included) == len(weights):
        progress["effectiveWeights"] = weights
        return
    total = Decimal(progress["weightSum"])
    normalizable = 0 < total <= 1 and not progress["missingWeights"]
    shares = {}
    for key, weight in weights.items():
        if key not in included or weight == "0":
            shares[key] = "0"
        elif normalizable and weight is not None:
            shares[key] = _share(weight, total)
        else:
            shares[key] = None
    progress["effectiveWeights"] = shares


def add_board_shares(structure):
    """Project local edge weights from the same live or frozen rows as their contributions."""
    if not structure:
        return
    goals = structure["objectives"]
    for goal in goals:
        for kr in goal["results"]:
            weights = {key: kr.get("taskWeights", {}).get(key) for key in kr["taskIds"]}
            _add_edge_shares(kr.get("progress"), weights, _TASK_FORMULA)
        weights = {kr["id"]: kr.get("weight") for kr in goal["results"]}
        _add_edge_shares(goal.get("progress"), weights, _GOAL_FORMULA)
    progress = structure.get("progress")
    if progress and progress["formula"] in (_PLAN_FORMULA, _INCLUDED_GOAL_MEAN):
        included = sum(not goal.get("exclusion") for goal in goals)
        share = _share(1, included) if included else None
        progress["effectiveWeights"] = {g["id"]: "0" if g.get("exclusion") else share for g in goals}


def _weighted(children, weights, formula, excluded=()):
    if excluded:
        children = [child for child in children if child[0] not in excluded]
        formula += " / сумму весов включённых строк"
    total = Decimal(0)
    weighted = Decimal(0)
    contributions = {}
    missing_weights, missing_values = [], []
    estimates = False
    with localcontext() as ctx:
        ctx.prec = 600
        for key, value, estimated in children:
            contributions[key] = None
            weight = weights.get(key)
            if weight is None:
                missing_weights.append(key)
            else:
                fraction = Decimal(weight)
                total += fraction
                if fraction == 0:
                    contributions[key] = "0"
                    continue
                if value is not None:
                    points = fraction * Decimal(value)
                    contributions[key] = _plain(points)
                    weighted += points
            if value is None:
                missing_values.append(key)
            estimates |= estimated
        covered = 0 < total <= 1 if excluded else total == 1
        complete = children and covered and not (missing_weights or missing_values)
        value = None
        if excluded and covered and not missing_weights:
            contributions = {key: _quotient(Decimal(points), total) if points is not None else None
                             for key, points in contributions.items()}
        elif excluded:
            contributions = {key: "0" if weights.get(key) == "0" else None for key in contributions}
        if complete:
            value = _quotient(weighted, total) if excluded else _plain(weighted)
        result = _result(formula, len(children), value,
                         _plain(total), missing_weights, missing_values, estimates)
        return {**result, "contributions": contributions}


def _mean(goals):
    missing = [g["id"] for g in goals if g["progress"]["value"] is None]
    value = None
    if goals and not missing:
        with localcontext() as ctx:
            ctx.prec = 600
            total = sum(Decimal(g["progress"]["value"]) for g in goals)
            value = _quotient(total, len(goals))
    return _result(_PLAN_FORMULA, len(goals), value, None, [], missing,
                   any(g["progress"]["hasEstimates"] for g in goals))


def _task_readings(root, items):
    from .plan_transaction import previous_versions

    pending = previous_versions(root) if items else {}
    sources = {}  # Share one revision of each evidence file within this board read.
    tasks = {}
    for task in items:
        reading = None
        if not task.get("missing"):
            path = storage._inside(root, task["path"])
            payload = path.read_bytes()
            if path in pending and hashlib.sha256(payload).hexdigest() == pending[path][1]:
                payload = pending[path][0]
            md_revision = hashlib.sha256(payload).hexdigest()
            current_revision = state_store.effective_revision(root, "task", task["id"], md_revision)
            expected_revision = task.get("revision")
            if expected_revision is not None and expected_revision != current_revision:
                raise storage.ConflictError("Задача изменилась во время чтения. Откройте план ещё раз.")
            task["revision"] = current_revision
            if expected_revision is None or _READING.encode() in payload or state_store.has_state(root, "task", task["id"]):
                record, _ = storage._parse_record(path, payload, kinds=("task",))
                if record["id"] != task["id"]:
                    raise storage.ConflictError("Карточка задачи была заменена. Откройте результат ещё раз.")
                reading = current_readiness(root, record, sources=sources)
        task["readiness"] = reading
        tasks[task["id"]] = reading
    return tasks


def _task_progress(identifiers, weights, readings, excluded=()):
    children = []
    for identifier in identifiers:
        reading = readings.get(identifier)
        children.append((identifier, reading["value"] if reading else None,
                         bool(reading and reading["kind"] == "estimate")))
    return _weighted(children, weights, _TASK_FORMULA, excluded)


def _goal_progress(results, excluded=()):
    children = [(kr["id"], kr["progress"]["value"], kr["progress"]["hasEstimates"]) for kr in results]
    return _weighted(children, {kr["id"]: kr["weight"] for kr in results}, _GOAL_FORMULA, excluded)


def enrich_card(root, card):
    # Live KR cards can also be opened independently of the period page.
    if card.get("planId"):
        from .cycles import closed_metadata
        from .plan_scope import decisions
        service = KeyResults(root)
        try:
            plan = service.planning._find("plan", card["planId"])[2]
        except FileNotFoundError:
            plan = None  # An independently opened result can outlive its period card.
        active = plan is not None and closed_metadata(plan) is None
        if active:
            card["effectiveWeight"] = card.get("weight")
        if active and decisions(plan, root=root):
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
    card["progress"] = _task_progress(readings.keys(), card["taskWeights"], readings)
    weights = {key: card["taskWeights"].get(key) for key in readings}
    _add_edge_shares(card["progress"], weights, _TASK_FORMULA)


def _retained_progress(progress):
    # All child edges were removed from the period. Keep the original standalone
    # percentage on this row, without attributing any points to the removed edges.
    return {**progress, "retained": True, "contributions": {},
            "formula": progress["formula"] + " по исходным весам исключённых строк"}


def enrich_frozen_contributions(items, structure):
    """Earlier snapshots stored weights and readings; derive details from those original values."""
    if not structure:
        return
    readings = {item["id"]: item.get("readiness") for item in items}
    for goal in structure["objectives"]:
        for result in goal["results"]:
            progress = result.get("progress")
            if progress is not None and "contributions" not in progress:
                calculated = _task_progress(result["taskIds"], result["taskWeights"], readings)
                progress["contributions"] = calculated["contributions"]
        progress = goal.get("progress")
        if progress is not None and "contributions" not in progress:
            progress["contributions"] = _goal_progress(goal["results"])["contributions"]


def enrich_board(root, view, structure):
    """Add one readiness per physical task and compute the two levels of edges once."""
    missing = [task for task in view["items"] if "readiness" not in task]
    if missing:
        _task_readings(root, missing)
    readings = {task["id"]: task["readiness"] for task in view["items"]}
    from .plan_scope import mark_rows, propagate_exclusions
    if view.get("exclusions"):
        mark_rows(view, structure)
    excluded_tasks = {task["id"] for task in view["items"] if task.get("exclusion")}
    for goal in structure["objectives"]:
        results = goal["results"]
        for result in results:
            excluded = excluded_tasks.intersection(result["taskIds"])
            result["progress"] = _task_progress(result["taskIds"], result["taskWeights"], readings, excluded)
            if excluded and len(excluded) == len(result["taskIds"]):
                original = _task_progress(result["taskIds"], result["taskWeights"], readings)
                result["progress"] = _retained_progress(original)
                result.setdefault("exclusion", {"kind": "children", "id": result["id"],
                                                "reason": "Все инициативы исключены из расчёта"})
        excluded = {kr["id"] for kr in results if kr.get("exclusion")}
        goal["progress"] = _goal_progress(results, excluded)
        if excluded and len(excluded) == len(results):
            goal["progress"] = _retained_progress(_goal_progress(results))
            goal.setdefault("exclusion", {"kind": "children", "id": goal["id"],
                                         "reason": "Все ключевые результаты исключены из расчёта"})
    included = [goal for goal in structure["objectives"] if not goal.get("exclusion")]
    structure["progress"] = _mean(included)
    if len(included) < len(structure["objectives"]):
        structure["progress"]["formula"] = _INCLUDED_GOAL_MEAN
    if view.get("exclusions"):
        propagate_exclusions(view, structure)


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
                ids, _ = planning._membership(record["body"])
                if task_id not in ids:
                    raise ValueError("Сначала свяжите эту задачу с ключевым результатом.")
                key = ("task", task_id)
                other_weights = [weights[("task", i)][1] for i in ids if i != task_id and ("task", i) in weights]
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
        if type(limit) is not int or not 1 <= limit <= 20 or type(offset) is not int or offset < 0:
            raise ValueError("Укажите размер страницы 1–20 и неотрицательное смещение.")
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

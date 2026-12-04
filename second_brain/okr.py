"""Optional key results with measured evidence and references to existing tasks."""

from datetime import date as calendar_date
from decimal import Decimal
import hashlib
import json
import re
import uuid

from . import evidence, planning, state_store, storage


_KINDS = {"key_result": "Plans/OKR"}
_OBJECTIVE_KINDS = {"objective": "Plans/OKR/Objectives"}
_FIELDS = ("objective", "objective_id", "unit", "target")
_HISTORY_START = "<!-- okr-measurements -->"
_HISTORY_END = "<!-- /okr-measurements -->"
_SOURCE = " <!-- okr-source: "
_LABELS = ("id", "title", "objective", "direction", "unit")


def _text(value, label):
    if not isinstance(value, str) or not value.strip() or value.splitlines() != [value] or "\0" in value:
        raise ValueError(f"Укажите {label} одной строкой.")
    return value.strip()


def _number(value):
    """Preserve the decimal precision of CLI inputs, including a decimal comma."""
    if type(value) is float:
        value = format(Decimal(str(value)), "f")
    raw = str(value).strip().replace(",", ".").replace("−", "-")
    if len(raw) > 128 or not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)", raw):
        raise ValueError("Укажите конечное десятичное число.")
    number = Decimal(raw)
    if not number:
        return "0"
    plain = format(number, "f")
    return plain.rstrip("0").rstrip(".") if "." in plain else plain


def _parse_key_result(path, data, *, objective_ids=None):
    record, header = storage._parse_record(path, data, kinds=_KINDS, optional_scalars=_FIELDS)
    if objective_ids is not None and record.get("objective_id") not in objective_ids:
        return record, header
    for field in ("objective", "direction"):
        _text(record.get(field), field)
    record.setdefault("unit", None)
    if record["unit"] is not None:
        _text(record["unit"], "единицу измерения")
    line = record["field_lines"].get("target")
    if line is not None:
        value = record.get("target")
        # The shared YAML reader leaves complex owner fields opaque.
        # Distinguish a cleared scalar from an unsupported list or mapping.
        lines = header.decode().splitlines()
        raw = lines[line - 1].partition(":")[2].strip()
        following = next((s for s in lines[line:] if s.strip() and not s.lstrip().startswith("#")), "")
        empty_scalar = re.fullmatch(r"(?:null|~)?(?:\s*#.*)?", raw, re.I)
        if (value is None and not empty_scalar) or following.startswith((" ", "\t", "- ")):
            raise ValueError("Целевое значение должно содержать число или быть пустым.")
        record["target"] = _number(value) if value is not None and value.strip() else None
    if record.get("target") is not None and record["unit"] is None:
        raise ValueError("Для числового ориентира КР укажите единицу измерения.")
    return record, header


def _measured_date(value, *, observed=False):
    if value is None:
        raise ValueError("Укажите дату измерения.")
    value = planning.validate_due(value)
    if observed and value > calendar_date.today().isoformat():
        raise ValueError("Дата фактического замера не может быть в будущем. Укажите дату наблюдения.")
    return value


def _latest_observation(rows):
    """Latest entry effective today; future rows in older journals remain available in history."""
    today = calendar_date.today().isoformat()
    return next((row for row in reversed(rows) if row["date"] <= today), None)


_GROUPED_INTEGER = r"[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3})+"
_QUANTITY = rf"(?<![\w.,+−/-])([+−-]?(?:(?:{_GROUPED_INTEGER}|[0-9]+)(?:[.,][0-9]+)?|[.,][0-9]+))"
_UNGROUP = str.maketrans("", "", " \u00a0\u202f")
_COUNT_INTEGER = rf"(?:{_GROUPED_INTEGER}|[0-9]+)"
_AFTER_COUNT_OF = re.compile(r"[0-9]\s+из\s+$", re.IGNORECASE)
_COUNT_MODIFIER = r"(?i:[а-яё-]+(?:ых|их))"


def _check_date(date, line):
    dates = evidence.date_spans(line)
    if dates and date not in dates.values():
        raise ValueError("Дата измерения расходится с датой в источнике.")
    return dates


def _dated_observation(date, line, quote):
    """Select the same dated statement for both the source context and its quoted value."""
    dates = _check_date(date, line)
    if len(set(dates.values())) <= 1:
        return line, quote, dates
    candidates = []
    # Splitting outside decimals and written dates keeps both 0.5 and 22.11.2026 intact.
    for statement in re.split(r"(?<=[.!?])\s+|[;|]", line):
        statement = statement.strip()
        stated_dates = evidence.date_spans(statement)
        if set(stated_dates.values()) != {date}:
            continue
        if quote in statement:
            candidates.append((statement, quote, stated_dates))
        elif statement in quote:
            # The browser submits the entire selected line.
            candidates.append((statement, statement, stated_dates))
    if len(candidates) != 1:
        raise ValueError("В строке несколько дат. Выберите отдельную фразу с датой и её результатом.")
    return candidates[0]


# Number roles are scoped to the clause in the source, even when the picker submits only "95%".
_TARGET = (r"(?:целев\w*|целью|цель|цели|порог(?:а|ом|е|у|ов\w*)?|ориентир\w*|"
           r"план(?:а|у|ом|ов\w*)?|прогноз\w*|ожида\w*|target|threshold|goal|forecast|planned|expected)")
_ACTUAL = (r"(?:факт(?:ическ\w*)?|измер\w*|замер\w*|получ\w*|зафиксир\w*|составил\w*|"
           r"подтвержд\w*|выполн\w*|достиг\w*|actual|measured|observed)")
_UNATTAINED = (rf"(?:не\s+(?:(?:был[аио]?|удалось)\s+)?(?:{_ACTUAL}|достичь|дошл\w*|набрал\w*)|"
               r"(?:not|never)\s+(?:yet\s+)?(?:reach\w*|achiev\w*|measur\w*|observ\w*|record\w*))")
_ROLE = re.compile(rf"\b(?:(?P<unobserved>{_UNATTAINED}|{_TARGET})|{_ACTUAL})\b", re.I)
_CLAUSE_BREAK = re.compile(r"[;|!?()]|[.,](?!\d)|\b(?:но|однако|but)\b", re.I)
_TRAILING_TARGET = re.compile(rf"\s*(?:(?:[—–-]|это|is|was)\s*(?:это\s+)?{_TARGET}|"
                              rf"(?:(?:[—–-]|is|was)\s*)?{_UNATTAINED})\b", re.I)
_BOUND_BEFORE = re.compile(r"(?:[<>≤≥≠≈~]=?|!=|\b(?:ниже|выше|менее|более|меньше|больше|"
                           r"не\s+(?:выше|ниже|превышает|достигает)|до|свыше|от|около|примерно|"
                           r"less\s+than|more\s+than|at\s+(?:least|most)|below|above|under|over|about))\s*$", re.I)
_BOUND_AFTER = re.compile(r"\s+(?:или\s+(?:меньше|больше|менее|более|выше|ниже)|or\s+(?:less|more))\b", re.I)
_RETRACTED = (r"(?:отозван|аннулирован|отмен[её]н)(?:а|о|ы)?|признан(?:а|о|ы)?\s+ошибочн\w+|"
              r"retracted|withdrawn|invalidated")
_RETRACTED_BEFORE = re.compile(
    rf"\b(?P<negated>не\s+|not\s+)?(?:{_RETRACTED}|отозванн\w+|аннулированн\w+|отозвали)"
    r"\s*(?:(?:прежн\w*|замер\w*|измерени\w*|значени\w*|результат\w*|measurement|reading|value)\b\s*)*"
    r"(?:в\s+|на\s+)?[:—–-]?\s*$", re.I)
_RETRACTED_AFTER = re.compile(rf"\s*(?:[—–-]\s*)?(?:(?:был[оаи]?|was|were|официально|officially)\s+)*"
                              rf"(?:{_RETRACTED})\b", re.I)


def _is_reported_quantity(line, start, end):
    """Whether this occurrence measures a result, as opposed to stating a goal."""
    if _BOUND_BEFORE.search(line[:start]) or _BOUND_AFTER.match(line[end:]):
        return False
    before = _CLAUSE_BREAK.split(line[:start])[-1]
    retraction = _RETRACTED_BEFORE.search(before)
    if (retraction and not retraction["negated"]) or _RETRACTED_AFTER.match(line[end:]):
        return False
    roles = list(_ROLE.finditer(before))
    if (roles and roles[-1].lastgroup == "unobserved") or re.search(r"\b(?:не|not)\s*$", before, re.I):
        return False
    after = line[end:]
    return not _TRAILING_TARGET.match(after)


def _count_in_quote(value, unit, line, dates, excerpts, *, check_role):
    # «6 из 10 успешных прогонов»: only the numerator is the observed count.
    # Match the whole number first, then inspect its left boundary so that a
    # rejected signed/grouped number cannot match again from a later digit.
    pattern = rf"(?<![0-9])({_COUNT_INTEGER})\s+(?i:из)\s+({_COUNT_INTEGER})\s+(?:{_COUNT_MODIFIER}\s+)*{unit}"
    for pair in re.finditer(pattern, line):
        if pair.start() and re.match(r"[\w.,:+−/-]", line[pair.start() - 1]):
            continue
        if _AFTER_COUNT_OF.search(line, 0, pair.start()):
            continue
        if any(a < pair.end(2) and pair.start() < b for a, b in dates):
            continue
        done, total = (Decimal(number.translate(_UNGROUP)) for number in pair.groups())
        if done == Decimal(value) and done <= total and any(a <= pair.start() and pair.end() <= b for a, b in excerpts):
            if not check_role or _is_reported_quantity(line, pair.start(), pair.end()):
                return True
    return False


def _check_quote(value, unit, date, quote, *, full_line=None, allow_counts=False):
    # A short quotation must contain a whole measured quantity from the
    # original line. Substrings of a signed value, a date or a group of
    # thousands can otherwise masquerade as independent measurements.
    line = full_line if full_line is not None else quote
    if full_line is not None:
        line, quote, dates = _dated_observation(date, line, quote)
    else:
        dates = _check_date(date, line)
    unit_pattern = re.escape(unit) + r"(?![\w/])"
    excerpts = [m.span() for m in re.finditer(re.escape(quote), line)]
    if allow_counts and unit[0].isalpha() and _count_in_quote(
            value, unit_pattern, line, dates, excerpts, check_role=full_line is not None):
        return
    units = re.compile(_QUANTITY + r"\s*" + unit_pattern)
    cited_quantity = False
    for m in units.finditer(line):
        # Earlier journals accepted «10 прогонов» within «6 из 10 прогонов».
        # Keep them readable. New observations always have the full source line.
        if allow_counts and full_line is not None and _AFTER_COUNT_OF.search(line, 0, m.start()):
            continue
        if any(a < m.end(1) and m.start(1) < b for a, b in dates):
            continue
        if _number(m[1].translate(_UNGROUP)) != value:
            continue
        if any(a <= m.start() and m.end() <= b for a, b in excerpts):
            cited_quantity = True
            if full_line is None or _is_reported_quantity(line, m.start(), m.end()):
                return
    if full_line is not None and (cited_quantity or any(role.lastgroup == "unobserved" for role in _ROLE.finditer(line))):
        raise ValueError("Укажите цитату с фактически измеренным значением.")
    if full_line is not None and line != full_line:
        raise ValueError(f"Фраза за {date} не подтверждает {value} {unit}. Уточните цитату или значение.")
    if allow_counts:
        raise ValueError("Приведите значение с единицей измерения или полный счёт «сколько из скольких» с единицей.")
    raise ValueError("В цитате должны быть записаны измеренное значение и его единица рядом.")


def _measurement_to_state(row):
    source = {k: v for k, v in row["source"].items() if k != "href"}
    return {"date": row["date"], "value": row["value"], "source": source}


def _legacy_ledger(record):
    """Visible dates and values are the record. The comment identifies their source."""
    lines = record["body"].splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == _HISTORY_START]
    ends = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == _HISTORY_END]
    if not starts and not ends and _SOURCE not in record["body"]:
        return [], None
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise ValueError("Проверьте границы истории измерений в карточке ключевого результата.")
    rows = []
    for i in range(starts[0] + 1, ends[0]):
        line = lines[i].rstrip("\r\n")
        if _SOURCE not in line and not re.match(r"^- [0-9]{4}-[0-9]{2}-[0-9]{2} · ", line):
            continue
        try:
            if not record.get("unit"):
                raise ValueError
            visible, raw_source = line.rsplit(_SOURCE, 1)
            stamp, _, details = visible.removeprefix("- ").partition(" · ")
            raw_value, _, suffix = details.partition(" ")
            if (not line.startswith("- ") or not raw_source.endswith(" -->")
                    or not suffix.startswith(storage.markdown_label(record["unit"]) + " · ")):
                raise ValueError
            date = _measured_date(stamp)
            value = _number(raw_value)
            source = evidence.linked_source(json.loads(raw_source[:-4]))
            _check_quote(value, record["unit"], date, source["quote"], allow_counts=True)
        except (KeyError, ValueError, TypeError) as error:
            raise storage.ConflictError(
                f'Проверьте измерение в «{record["title"]}», строка {i + record["body_start"]}.'
            ) from error
        rows.append((i, {"date": date, "value": value, "source": source}))
    return rows, ends[0]


def _ledger(record, *, root=None):
    """Return measurements newest-first; reads canonical JSON first with legacy Markdown fallback."""
    present, raw = state_store.get_domain(root, "key_result", record.get("id"), "measurements")
    if present:
        state_rel = state_store.relative_path(root, "key_result", record["id"])
        if not isinstance(raw, list):
            raise storage.ConflictError(f'Проверьте историю измерений в «{record["title"]}» ({state_rel}).')
        chronological = []
        for item in raw:
            try:
                if not isinstance(item, dict) or not record.get("unit"):
                    raise ValueError
                date = _measured_date(item["date"])
                value = _number(item["value"])
                source = evidence.linked_source(item["source"])
                _check_quote(value, record["unit"], date, source["quote"], allow_counts=True)
            except (KeyError, ValueError, TypeError) as error:
                raise storage.ConflictError(
                    f'Проверьте измерение в «{record["title"]}» ({state_rel}).'
                ) from error
            chronological.append({"date": date, "value": value, "source": source})
        return [(None, row) for row in reversed(chronological)], None
    return _legacy_ledger(record)


def _check_revision(record, revision):
    if revision != record["revision"]:
        raise storage.ConflictError("Карточка ключевого результата изменилась. Перечитайте её.")


def _valid_revision(revision):
    if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision):
        raise ValueError("Укажите прочитанную ревизию карточки ключевого результата.")


def _observation_replayed(newest_first, observation, *, fresh_revision):
    for previous in newest_first:
        if previous["date"] != observation["date"]:
            continue
        if previous["value"] == observation["value"] and all(
                previous["source"][key] == observation["source"][key] for key in ("id", "ref", "quote")):
            return True
        # A fresh edit can restore an earlier reading for that day. A delayed
        # retry may match any saved reading but must never write it again.
        if fresh_revision:
            break
    return False


def _identity(namespace, request_id, fields, payload):
    if request_id is None:
        return str(uuid.uuid4())
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
        raise ValueError("Некорректный идентификатор запроса.")
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    fields["creation_hash"] = fingerprint
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/{namespace}/" + request_id))


class KeyResults:
    def __init__(self, root):
        self.planning = planning.Planning(root)
        self.root = self.planning.root

    def _objectives(self, plan_ids=None):
        seen = set()
        for path in storage.iter_markdown_paths(self.root, folders=_KINDS.values()):
            try:
                record, _ = storage._parse_record(path, path.read_bytes(), kinds=_OBJECTIVE_KINDS,
                                                  optional_scalars=("plan_id",))
            except storage.UnmanagedMarkdown:
                continue
            identifier = record["id"]
            if identifier in seen:
                raise ValueError(f"Один ID цели найден в нескольких файлах: {identifier}")
            seen.add(identifier)
            if plan_ids is not None and record.get("plan_id") not in plan_ids:
                continue
            state_store.apply_revision(self.root, record)
            yield {"id": identifier, "title": record["title"], "planId": _text(record.get("plan_id"), "ID плана"),
                   "direction": _text(record.get("direction"), "ID направления"), "revision": record["revision"],
                   "path": path.relative_to(self.root).as_posix(), "creation_hash": record.get("creation_hash")}

    def card_paths(self):
        for path in storage.iter_markdown_paths(self.root, folders=_KINDS.values()):
            try:
                storage._parse_record(path, path.read_bytes(), kinds=("objective", "key_result"))
            except storage.UnmanagedMarkdown:
                continue
            yield path

    def objectives(self, plan_id=None):
        with storage._vault_lock(self.root, write=False):
            selected = {plan_id} if plan_id is not None else None
            return [{k: v for k, v in o.items() if k != "creation_hash"} for o in self._objectives(selected)]

    def _objective(self, identifier):
        found = [row for row in self._objectives() if row["id"] == identifier]
        if not found:
            raise FileNotFoundError(f"Цель не найдена: {identifier}")
        return found[0]

    def _active_plan(self, identifier, *, closed_message="План закрыт. Выберите активный план."):
        from .cycles import closed_metadata
        path, _, record, _ = self.planning._find("plan", identifier)
        if closed_metadata(record) is not None:
            raise storage.ConflictError(closed_message)
        return path, record

    def create_objective(self, title, *, plan_id, direction, request_id=None):
        fields = {"type": "objective", "schema_version": 1, "title": _text(title, "название цели"),
                  "plan_id": _text(plan_id, "ID плана"), "direction": _text(direction, "ID направления")}
        identifier = _identity("objective", request_id, fields, fields)
        fields["id"] = identifier
        with storage._write_lock(self.root):
            if request_id is not None:
                previous = next((o for o in self._objectives() if o["id"] == identifier), None)
                if previous:
                    if previous.pop("creation_hash") != fields["creation_hash"]:
                        raise storage.ConflictError("Идентификатор запроса уже использован с другими данными.")
                    return previous
            plan_path, plan = self._active_plan(fields["plan_id"])
            area_path = storage.find_record(self.root, fields["direction"])
            area = storage.read_record(area_path)
            if area["type"] != "direction":
                raise ValueError("Укажите ID существующего направления.")
            folder = storage._inside(self.root, _OBJECTIVE_KINDS["objective"])
            body = [f'# {storage.markdown_label(fields["title"])}', '',
                    "План — " + storage.markdown_link(plan["title"], plan_path, folder), '',
                    "Направление — " + storage.markdown_link(area["title"], area_path, folder), '']
            folder.mkdir(parents=True, exist_ok=True)
            storage._publish_record(self.root, fields, "\n".join(body), kinds=_OBJECTIVE_KINDS)
            result = self._objective(identifier)
            result.pop("creation_hash")
            return result

    def _entries(self, objective_ids=None):
        seen = set()
        for path in storage.iter_markdown_paths(self.root, folders=_KINDS.values()):
            data = path.read_bytes()
            try:
                record, header = _parse_key_result(path, data, objective_ids=objective_ids)
            except storage.UnmanagedMarkdown:
                continue
            if record["id"] in seen:
                raise ValueError(f'Один ID ключевого результата найден в нескольких файлах: {record["id"]}')
            seen.add(record["id"])
            if objective_ids is None or record.get("objective_id") in objective_ids:
                state_store.apply_revision(self.root, record)
                yield path, data, record, header

    def plan_task_ids(self, plan_ids):
        """Resolve only explicit parent IDs; a legacy goal title has no period."""
        if not plan_ids:
            return {}
        parents = {goal["id"]: goal["planId"] for goal in self._objectives(plan_ids)}
        plan_tasks = {}
        if parents:
            for _, _, record, _ in self._entries(parents):
                dest = plan_tasks.setdefault(parents[record["objective_id"]], {})
                dest.update(dict.fromkeys(planning._membership(record["body"])[0]))
        return {plan_id: list(tasks) for plan_id, tasks in plan_tasks.items()}

    def _active_board(self, path, plan, *, validate_dates=False):
        plan_id = plan["id"]
        goals = {o["id"]: o for o in self._objectives({plan_id})}
        directions = {goal["direction"] for goal in goals.values()}
        names = {r["id"]: r["title"] for r in storage.record_headers(self.root, ("direction",), directions)}
        for goal in goals.values():
            goal["directionTitle"] = names.get(goal["direction"])
            goal.pop("creation_hash")
            goal["results"] = []
        linked = {}
        empty_results = []
        if goals:
            project_cache = {}
            for result_path, _, record, _ in self._entries(goals):
                goal = goals[record["objective_id"]]
                result = self._summarize(result_path, record, parent=goal, project_cache=project_cache)
                ids, _ = planning._membership(record["body"])
                goal["results"].append({**result, "taskIds": ids})
                linked.update(dict.fromkeys(ids))
                if not ids:
                    empty_results.append(result["id"])
        view = self.planning._view(path, plan, validate_dates=validate_dates, linked_task_ids=linked,
                                   include_readiness=True)
        self.planning._group_titles(view)
        items = view["items"]
        gaps = {"unlinkedTaskIds": [t["id"] for t in items if t["id"] not in linked],
                "missingTaskIds": [t["id"] for t in items if t.get("missing")],
                "emptyObjectiveIds": [o["id"] for o in goals.values() if not o["results"]],
                "emptyResultIds": empty_results}
        structure = {"objectives": list(goals.values()), "gaps": gaps}
        from .okr_progress import enrich_board
        from .plan_scope import decisions
        exclusions = decisions(plan, root=self.root)
        if exclusions:
            view["exclusions"] = exclusions
        enrich_board(self.root, view, structure)
        return view, structure

    def board(self, plan_id):
        from .cycles import closed_metadata
        from .okr_progress import add_board_shares
        with storage._vault_lock(self.root, write=False):
            path, _, record, _ = self.planning._find("plan", plan_id)
            closed = closed_metadata(record)
            historical = closed is not None
            if historical:
                from .okr_progress import enrich_frozen_contributions
                plan = self.planning._view(path, record)
                structure = closed.get("okr")
                enrich_frozen_contributions(plan["items"], structure)
            else:
                plan, structure = self._active_board(path, record)
            add_board_shares(structure)
            items = plan.pop("items")
            empty = {"objectives": [], "gaps": {"unlinkedTaskIds": [], "emptyObjectiveIds": [],
                                                "missingTaskIds": [t["id"] for t in items if t.get("missing")],
                                                "emptyResultIds": []}}
            board = structure if structure is not None else empty
            needs_review = [row["id"] for row in items
                            if ((row.get("readiness") or {}).get("source") or {}).get("unavailable")]
            if needs_review:
                board["gaps"]["unavailableReadinessTaskIds"] = needs_review
            return {"plan": plan, "historical": historical, "hierarchyRecorded": structure is not None,
                    "items": items, **board}

    def _find(self, identifier):
        matches = [row for row in self._entries() if row[2]["id"] == identifier]
        if not matches:
            raise FileNotFoundError(f"Ключевой результат не найден: {identifier}")
        return matches[0]

    def _summarize(self, path, record, detailed=False, parent=None, project_cache=None):
        rows, _ = _ledger(record, root=self.root)
        # Markdown shows the newest first. When two observations share a date,
        # the one added last sits above its predecessor.
        history = sorted((row for _, row in reversed(rows)), key=lambda row: row["date"])
        measurement = _latest_observation(history)
        if not detailed:
            history = [measurement] if measurement else []
        for row in history:
            source = row["source"]
            try:
                row["source"] = evidence.resolve_source(self.root, source)
            except (ValueError, OSError):
                row["source"] = {**source, "unavailable": True}
        result = {k: record[k] for k in _LABELS}
        result.update(objectiveId=record.get("objective_id"), planId=None)
        if result["objectiveId"]:
            if parent is None:
                try:
                    parent = self._objective(result["objectiveId"])
                except FileNotFoundError:
                    result["missingObjective"] = True
            if parent is not None:
                result.update(objective=parent["title"], direction=parent["direction"], planId=parent["planId"])
        target = record.get("target")
        result.update(path=path.relative_to(self.root).as_posix(), revision=record["revision"],
                      target=target, targetLine=record["field_lines"]["target"] if target is not None else None,
                      measurement=measurement)
        if detailed:
            ids, _ = planning._membership(record["body"])
            needed = set(ids)
            tasks = {r["id"]: {"id": r["id"], "title": r["title"], "path": p.relative_to(self.root).as_posix()}
                     for p, _, r, _ in self.planning._entries("task") if r["id"] in needed} if ids else {}
            result["tasks"] = [tasks.get(k, {"id": k, "title": None, "path": None, "missing": True}) for k in ids]
            result["history"] = history
        from .okr_links import context_projects
        result["contextProjects"] = context_projects(self.root, record, project_cache)
        from .okr_criteria import summarize
        from .okr_progress import weight_fields
        result.update(summarize(self.root, record, history, detailed), **weight_fields(record, root=self.root))
        return result

    def add_criterion(self, identifier, **options):
        from .okr_criteria import add_criterion
        return add_criterion(self, identifier, **options)

    def observe_criterion(self, identifier, criterion_id, **options):
        from .okr_criteria import observe_criterion
        return observe_criterion(self, identifier, criterion_id, **options)

    def set_criterion_target(self, identifier, criterion_id, **options):
        from .okr_criteria import set_criterion_target
        return set_criterion_target(self, identifier, criterion_id, **options)

    def list(self, direction=None):
        with storage._vault_lock(self.root, write=False):
            parents = {o["id"]: o for o in self._objectives()}
            results = []
            project_cache = {}
            for path, _, record, _ in self._entries():
                parent = parents.get(record.get("objective_id"))
                area = parent["direction"] if parent else record["direction"]
                if direction is None or direction == area:
                    results.append(self._summarize(path, record, parent=parent, project_cache=project_cache))
            return results

    def show(self, identifier):
        with storage._vault_lock(self.root, write=False):
            path, _, record, _ = self._find(identifier)
            return self._summarize(path, record, detailed=True)

    def _task_link(self, directory, task_id):
        task = self.planning.task(task_id)
        link = storage.markdown_link(task["title"], self.root / task["path"], directory)
        return f"- {link} {storage.id_marker('task', task_id)}"

    def create(self, title, *, unit=None, objective=None, objective_id=None, direction=None,
               target=None, task_ids=(), request_id=None):
        fields = {"type": "key_result", "schema_version": 1, "title": _text(title, "название результата")}
        if objective_id is not None:
            if objective is not None or direction is not None:
                raise ValueError("Для цели по ID направление и название читаются из её карточки.")
            fields["objective_id"] = _text(objective_id, "ID цели")
        else:
            fields["objective"] = _text(objective, "цель")
        if unit is not None:
            fields["unit"] = _text(unit, "единицу измерения")
        elif target is not None:
            raise ValueError("Для числового ориентира укажите единицу измерения.")
        if objective_id is None:
            fields["direction"] = _text(direction, "ID направления")
        if target is not None:
            fields["target"] = _number(target)
        if not isinstance(task_ids, (tuple, list)):
            raise ValueError("Передайте список ID существующих задач.")
        ids = list(dict.fromkeys(_text(k, "ID задачи") for k in task_ids))
        identifier = _identity("key-result", request_id, fields, [fields, ids])
        fields["id"] = identifier
        with storage._write_lock(self.root):
            if request_id is not None:
                try:
                    path, _, existing, _ = self._find(identifier)
                except FileNotFoundError:
                    pass
                else:
                    if existing.get("creation_hash") != fields["creation_hash"]:
                        raise storage.ConflictError("Идентификатор запроса уже использован с другими данными.")
                    return self._summarize(path, existing, detailed=True)
            parent = None
            if objective_id is not None:
                parent = self._objective(fields["objective_id"])
                self._active_plan(parent["planId"])
                fields.update(objective=parent["title"], direction=parent["direction"])
            folder = storage._inside(self.root, _KINDS["key_result"])
            direction_path = storage.find_record(self.root, fields["direction"])
            area = storage.read_record(direction_path)
            if area["type"] != "direction":
                raise ValueError("Укажите ID существующего направления.")
            body = [f'# {storage.markdown_label(fields["title"])}', '',
                    storage.markdown_link(area["title"], direction_path, folder), '',
                    *([storage.markdown_link(parent["title"], self.root / parent["path"], folder), ''] if parent else []),
                    "## Связанные работы", '', planning._BEGIN,
                    *(self._task_link(folder, task_id) for task_id in ids), planning._END, '']
            folder.mkdir(parents=True, exist_ok=True)
            storage._publish_record(self.root, fields, "\n".join(body), kinds=_KINDS)
            return self.show(identifier)

    def _insert(self, entry, position, line):
        path, data, record, header = entry
        newline = storage.header_newline(header)
        lines = record["body"].splitlines(keepends=True)
        lines.insert(position, line + newline)
        updated = header + "".join(lines).encode()
        saved, _ = _parse_key_result(path, updated)
        state_store.apply_revision(self.root, saved)
        result = self._summarize(path, saved, detailed=True)
        storage.replace_bytes(path, data, updated)
        return result

    def assign_objective(self, identifier, objective_id, revision):
        _valid_revision(revision)
        objective_id = _text(objective_id, "ID цели")
        with storage._write_lock(self.root):
            path, original, record, header = self._find(identifier)
            if record.get("objective_id") == objective_id:
                return self._summarize(path, record, detailed=True)
            if record.get("objective_id"):
                raise storage.ConflictError("Ключевой результат уже привязан к другой цели.")
            _check_revision(record, revision)
            parent = self._objective(objective_id)
            self._active_plan(parent["planId"])
            if record["direction"] != parent["direction"]:
                raise ValueError("Выберите цель в том же направлении, что и ключевой результат.")
            header = storage._patch_header(header, record, {"objective_id": objective_id})
            newline = storage.header_newline(header)
            link = storage.markdown_link(parent["title"], self.root / parent["path"], path.parent)
            note = f"Цель плана — {link} {storage.id_marker('objective', objective_id)}"
            updated = header + (record["body"] + newline + newline + note + newline).encode()
            parsed, _ = _parse_key_result(path, updated)
            state_store.apply_revision(self.root, parsed)
            result = self._summarize(path, parsed, detailed=True, parent=parent)
            storage.replace_bytes(path, original, updated)
            return result

    def link(self, identifier, task_id, revision):
        from .okr_links import set_connection
        return set_connection(self, identifier, task_id, kind="task", present=True, revision=revision)

    def unlink(self, identifier, task_id, revision):
        from .okr_links import set_connection
        return set_connection(self, identifier, task_id, kind="task", present=False, revision=revision)

    def context_project(self, identifier, project_id, *, present, revision):
        from .okr_links import set_connection
        return set_connection(self, identifier, project_id, kind="project", present=present, revision=revision)

    def measure(self, identifier, *, value, date, source, revision):
        _valid_revision(revision)
        value, date = _number(value), _measured_date(date, observed=True)
        with storage._write_lock(self.root):
            entry = self._find(identifier)
            path, _, record, _ = entry
            if not record["unit"]:
                raise ValueError("У этого результата нет основной числовой метрики. Выберите критерий.")
            checked, full_line = evidence.verify_source_line(self.root, source)
            _check_quote(value, record["unit"], date, checked["quote"], full_line=full_line, allow_counts=True)
            rows, _ = _ledger(record, root=self.root)
            observation = {"value": value, "date": date, "source": checked}
            if _observation_replayed((past for _, past in rows), observation,
                                     fresh_revision=revision == record["revision"]):
                return self._summarize(path, record, detailed=True)
            _check_revision(record, revision)
            chronological = [_measurement_to_state(past) for _, past in reversed(rows)]
            chronological.append(_measurement_to_state(observation))
            _, state_bytes = state_store.write_domain(self.root, "key_result", record["id"], "measurements", chronological)
            saved = dict(record)
            state_store.apply_revision(self.root, saved, state_bytes=state_bytes)
            return self._summarize(path, saved, detailed=True)

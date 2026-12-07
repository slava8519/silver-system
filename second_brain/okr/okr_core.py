"""Low-level OKR parsers, measurement validation, and objective/KR iterators."""

from datetime import date as calendar_date
from decimal import Decimal
import hashlib
import json
import re
import uuid

from ..core import evidence, state_store, storage
from ..planning import plan_core


KR_KINDS = {"key_result": "Plans/OKR"}
OBJECTIVE_KINDS = {"objective": "Plans/OKR/Objectives"}
KR_FIELDS = ("objective", "objective_id", "unit", "target")
KR_LABELS = ("id", "title", "objective", "direction", "unit")


def require_line(value, label):
    if not isinstance(value, str) or not value.strip() or value.splitlines() != [value] or "\0" in value:
        raise ValueError(f"Укажите {label} одной строкой.")
    return value.strip()


def parse_number(value):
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


def parse_key_result(path, data, *, objective_ids=None):
    record, header = storage.parse_record(path, data, kinds=KR_KINDS, optional_scalars=KR_FIELDS)
    if objective_ids is not None and record.get("objective_id") not in objective_ids:
        return record, header
    for field in ("objective", "direction"):
        require_line(record.get(field), field)
    record.setdefault("unit", None)
    if record["unit"] is not None:
        require_line(record["unit"], "единицу измерения")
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
        record["target"] = parse_number(value) if value is not None and value.strip() else None
    if record.get("target") is not None and record["unit"] is None:
        raise ValueError("Для числового ориентира КР укажите единицу измерения.")
    return record, header


def measured_date(value, *, observed=False):
    if value is None:
        raise ValueError("Укажите дату измерения.")
    value = plan_core.validate_due(value)
    if observed and value > calendar_date.today().isoformat():
        raise ValueError("Дата фактического замера не может быть в будущем. Укажите дату наблюдения.")
    return value


def latest_observation(rows):
    """Latest entry effective today; future rows in older journals remain available in history."""
    today = calendar_date.today().isoformat()
    return next((row for row in reversed(rows) if row["date"] <= today), None)


GROUPED_INTEGER = r"[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3})+"
QUANTITY_PATTERN = rf"(?<![\w.,+−/-])([+−-]?(?:(?:{GROUPED_INTEGER}|[0-9]+)(?:[.,][0-9]+)?|[.,][0-9]+))"
UNGROUP_TRANS = str.maketrans("", "", " \u00a0\u202f")
COUNT_INTEGER = rf"(?:{GROUPED_INTEGER}|[0-9]+)"
AFTER_COUNT_OF = re.compile(r"[0-9]\s+из\s+$", re.IGNORECASE)
COUNT_MODIFIER = r"(?i:[а-яё-]+(?:ых|их))"


def check_observation_date(date, line):
    dates = evidence.date_spans(line)
    if dates and date not in dates.values():
        raise ValueError("Дата измерения расходится с датой в источнике.")
    return dates


def dated_observation(date, line, quote):
    """Select the same dated statement for both the source context and its quoted value."""
    dates = check_observation_date(date, line)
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
TARGET_PATTERN = (r"(?:целев\w*|целью|цель|цели|порог(?:а|ом|е|у|ов\w*)?|ориентир\w*|"
           r"план(?:а|у|ом|ов\w*)?|прогноз\w*|ожида\w*|target|threshold|goal|forecast|planned|expected)")
ACTUAL_PATTERN = (r"(?:факт(?:ическ\w*)?|измер\w*|замер\w*|получ\w*|зафиксир\w*|составил\w*|"
           r"подтвержд\w*|выполн\w*|достиг\w*|actual|measured|observed)")
UNATTAINED_PATTERN = (rf"(?:не\s+(?:(?:был[аио]?|удалось)\s+)?(?:{ACTUAL_PATTERN}|достичь|дошл\w*|набрал\w*)|"
               r"(?:not|never)\s+(?:yet\s+)?(?:reach\w*|achiev\w*|measur\w*|observ\w*|record\w*))")
ROLE_PATTERN = re.compile(rf"\b(?:(?P<unobserved>{UNATTAINED_PATTERN}|{TARGET_PATTERN})|{ACTUAL_PATTERN})\b", re.I)
CLAUSE_BREAK = re.compile(r"[;|!?()]|[.,](?!\d)|\b(?:но|однако|but)\b", re.I)
TRAILING_TARGET = re.compile(rf"\s*(?:(?:[—–-]|это|is|was)\s*(?:это\s+)?{TARGET_PATTERN}|"
                              rf"(?:(?:[—–-]|is|was)\s*)?{UNATTAINED_PATTERN})\b", re.I)
BOUND_BEFORE = re.compile(r"(?:[<>≤≥≠≈~]=?|!=|\b(?:ниже|выше|менее|более|меньше|больше|"
                           r"не\s+(?:выше|ниже|превышает|достигает)|до|свыше|от|около|примерно|"
                           r"less\s+than|more\s+than|at\s+(?:least|most)|below|above|under|over|about))\s*$", re.I)
BOUND_AFTER = re.compile(r"\s+(?:или\s+(?:меньше|больше|менее|более|выше|ниже)|or\s+(?:less|more))\b", re.I)
RETRACTED_PATTERN = (r"(?:отозван|аннулирован|отмен[её]н)(?:а|о|ы)?|признан(?:а|о|ы)?\s+ошибочн\w+|"
              r"retracted|withdrawn|invalidated")
RETRACTED_BEFORE = re.compile(
    rf"\b(?P<negated>не\s+|not\s+)?(?:{RETRACTED_PATTERN}|отозванн\w+|аннулированн\w+|отозвали)"
    r"\s*(?:(?:прежн\w*|замер\w*|измерени\w*|значени\w*|результат\w*|measurement|reading|value)\b\s*)*"
    r"(?:в\s+|на\s+)?[:—–-]?\s*$", re.I)
RETRACTED_AFTER = re.compile(rf"\s*(?:[—–-]\s*)?(?:(?:был[оаи]?|was|were|официально|officially)\s+)*"
                              rf"(?:{RETRACTED_PATTERN})\b", re.I)


def is_reported_quantity(line, start, end):
    """Whether this occurrence measures a result, as opposed to stating a goal."""
    if BOUND_BEFORE.search(line[:start]) or BOUND_AFTER.match(line[end:]):
        return False
    before = CLAUSE_BREAK.split(line[:start])[-1]
    retraction = RETRACTED_BEFORE.search(before)
    if (retraction and not retraction["negated"]) or RETRACTED_AFTER.match(line[end:]):
        return False
    roles = list(ROLE_PATTERN.finditer(before))
    if (roles and roles[-1].lastgroup == "unobserved") or re.search(r"\b(?:не|not)\s*$", before, re.I):
        return False
    after = line[end:]
    return not TRAILING_TARGET.match(after)


def count_in_quote(value, unit, line, dates, excerpts, *, check_role):
    pattern = rf"(?<![0-9])({COUNT_INTEGER})\s+(?i:из)\s+({COUNT_INTEGER})\s+(?:{COUNT_MODIFIER}\s+)*{unit}"
    for pair in re.finditer(pattern, line):
        if pair.start() and re.match(r"[\w.,:+−/-]", line[pair.start() - 1]):
            continue
        if AFTER_COUNT_OF.search(line, 0, pair.start()):
            continue
        if any(a < pair.end(2) and pair.start() < b for a, b in dates):
            continue
        done, total = (Decimal(number.translate(UNGROUP_TRANS)) for number in pair.groups())
        if done == Decimal(value) and done <= total and any(a <= pair.start() and pair.end() <= b for a, b in excerpts):
            if not check_role or is_reported_quantity(line, pair.start(), pair.end()):
                return True
    return False


def check_quote(value, unit, date, quote, *, full_line=None, allow_counts=False):
    line = full_line if full_line is not None else quote
    if full_line is not None:
        line, quote, dates = dated_observation(date, line, quote)
    else:
        dates = check_observation_date(date, line)
    unit_pattern = re.escape(unit) + r"(?![\w/])"
    excerpts = [m.span() for m in re.finditer(re.escape(quote), line)]
    if allow_counts and unit[0].isalpha() and count_in_quote(
            value, unit_pattern, line, dates, excerpts, check_role=full_line is not None):
        return
    units = re.compile(QUANTITY_PATTERN + r"\s*" + unit_pattern)
    cited_quantity = False
    for m in units.finditer(line):
        if allow_counts and full_line is not None and AFTER_COUNT_OF.search(line, 0, m.start()):
            continue
        if any(a < m.end(1) and m.start(1) < b for a, b in dates):
            continue
        if parse_number(m[1].translate(UNGROUP_TRANS)) != value:
            continue
        if any(a <= m.start() and m.end() <= b for a, b in excerpts):
            cited_quantity = True
            if full_line is None or is_reported_quantity(line, m.start(), m.end()):
                return
    if full_line is not None and (cited_quantity or any(role.lastgroup == "unobserved" for role in ROLE_PATTERN.finditer(line))):
        raise ValueError("Укажите цитату с фактически измеренным значением.")
    if full_line is not None and line != full_line:
        raise ValueError(f"Фраза за {date} не подтверждает {value} {unit}. Уточните цитату или значение.")
    if allow_counts:
        raise ValueError("Приведите значение с единицей измерения или полный счёт «сколько из скольких» с единицей.")
    raise ValueError("В цитате должны быть записаны измеренное значение и его единица рядом.")


def measurement_to_state(row):
    source = {k: v for k, v in row["source"].items() if k != "href"}
    return {"date": row["date"], "value": row["value"], "source": source}


def read_ledger(record, *, root=None):
    """Return measurements newest-first from canonical Settings/State/ JSON."""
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
                date = measured_date(item["date"])
                value = parse_number(item["value"])
                source = evidence.linked_source(item["source"])
                check_quote(value, record["unit"], date, source["quote"], allow_counts=True)
            except (KeyError, ValueError, TypeError) as error:
                raise storage.ConflictError(
                    f'Проверьте измерение в «{record["title"]}» ({state_rel}).'
                ) from error
            chronological.append({"date": date, "value": value, "source": source})
        return [(None, row) for row in reversed(chronological)], None
    return [], None


def check_revision(record, revision):
    if revision != record["revision"]:
        raise storage.ConflictError("Карточка ключевого результата изменилась. Перечитайте её.")


def valid_revision(revision):
    if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision):
        raise ValueError("Укажите прочитанную ревизию карточки ключевого результата.")


def observation_replayed(newest_first, observation, *, fresh_revision):
    for previous in newest_first:
        if previous["date"] != observation["date"]:
            continue
        if previous["value"] == observation["value"] and all(
                previous["source"][key] == observation["source"][key] for key in ("id", "ref", "quote")):
            return True
        if fresh_revision:
            break
    return False


def request_identity(namespace, request_id, fields, payload):
    if request_id is None:
        return str(uuid.uuid4())
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
        raise ValueError("Некорректный идентификатор запроса.")
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    fields["creation_hash"] = fingerprint
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/{namespace}/" + request_id))


def iter_objectives(root, plan_ids=None):
    seen = set()
    for path in storage.iter_markdown_paths(root, folders=KR_KINDS.values()):
        try:
            record, _ = storage.parse_record(path, path.read_bytes(), kinds=OBJECTIVE_KINDS,
                                              optional_scalars=("plan_id",))
        except storage.UnmanagedMarkdown:
            continue
        identifier = record["id"]
        if identifier in seen:
            raise ValueError(f"Один ID цели найден в нескольких файлах: {identifier}")
        seen.add(identifier)
        if plan_ids is not None and record.get("plan_id") not in plan_ids:
            continue
        state_store.apply_revision(root, record)
        yield {"id": identifier, "title": record["title"], "planId": require_line(record.get("plan_id"), "ID плана"),
               "direction": require_line(record.get("direction"), "ID направления"), "revision": record["revision"],
               "path": path.relative_to(root).as_posix(), "creation_hash": record.get("creation_hash")}


def iter_key_results(root, objective_ids=None):
    seen = set()
    for path in storage.iter_markdown_paths(root, folders=KR_KINDS.values()):
        data = path.read_bytes()
        try:
            record, header = parse_key_result(path, data, objective_ids=objective_ids)
        except storage.UnmanagedMarkdown:
            continue
        if record["id"] in seen:
            raise ValueError(f'Один ID ключевого результата найден в нескольких файлах: {record["id"]}')
        seen.add(record["id"])
        if objective_ids is None or record.get("objective_id") in objective_ids:
            state_store.apply_revision(root, record)
            yield path, data, record, header


def plan_task_ids(root, plan_ids):
    """Resolve only explicit parent IDs; a legacy goal title has no period."""
    if not plan_ids:
        return {}
    parents = {goal["id"]: goal["planId"] for goal in iter_objectives(root, plan_ids)}
    plan_tasks = {}
    if parents:
        for kr_path, _, record, _ in iter_key_results(root, parents):
            dest = plan_tasks.setdefault(parents[record["objective_id"]], {})
            dest.update(dict.fromkeys(plan_core.membership(record["body"], root=root, record=record, card_path=kr_path)[0]))
    return {plan_id: list(tasks) for plan_id, tasks in plan_tasks.items()}

"""Low-level OKR parsers, measurement validation, and objective/KR iterators."""

from __future__ import annotations

from datetime import date as calendar_date, datetime
from decimal import Decimal, localcontext
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Collection, Iterable, Iterator, Mapping, Sequence
import uuid

from ..core.card_fields import KR_FIELDS as KR_FIELDS
from ..core.entry_dates import validate_due
from ..core.types import EvidenceRef, Record
from ..core.text_utils import require_line as require_line
from ..core import evidence, state_store, storage
from ..people.visibility_api import require_shared_sources, resolve_event_source
from ..work import api as plan_core
from .contracts import CardEntry, Objective
from .metric_periods import DEFINITION_FIELDS, options, window_key


KR_KINDS = {"key_result": "Plans/OKR"}
OBJECTIVE_KINDS = {"objective": "Plans/OKR/Objectives"}
KR_LABELS = ("id", "title", "objective", "direction", "unit")


def parse_number(value: object) -> str:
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
    normalized = plain.rstrip("0").rstrip(".") if "." in plain else plain
    # A shorthand such as .000…1 can grow by one character on normalization.
    # Reject it before persistence if the stored value would be unreadable.
    if len(normalized) > 128:
        raise ValueError("Укажите число длиной до 128 символов.")
    return normalized


def parse_key_result(
    path: Path, data: bytes, *, objective_ids: Collection[str] | None = None,
) -> tuple[Record, bytes]:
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


def measured_date(value: object, *, observed: bool = False) -> str:
    if value is None:
        raise ValueError("Укажите дату измерения.")
    measured = validate_due(value)
    if measured is None:
        raise ValueError("Укажите дату измерения.")
    if observed and measured > calendar_date.today().isoformat():
        raise ValueError("Дата фактического замера не может быть в будущем. Укажите дату наблюдения.")
    return measured


def latest_observation(rows: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """Latest entry effective today; future rows in older journals remain available in history."""
    today = calendar_date.today().isoformat()
    return next((row for row in reversed(rows) if row["date"] <= today), None)


def effective_history(rows: Sequence[dict[str, Any]], field: str = "date") -> list[dict[str, Any]]:
    """Keep the original order of all known entries, including same-day corrections."""
    today = calendar_date.today().isoformat()
    return [row for row in rows if row[field] <= today]


GROUPED_INTEGER = r"[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3})+"
QUANTITY_PATTERN = rf"(?<![\w.,+−/-])([+−-]?(?:(?:{GROUPED_INTEGER}|[0-9]+)(?:[.,][0-9]+)?|[.,][0-9]+))"
UNGROUP_TRANS = str.maketrans("", "", " \u00a0\u202f")
COUNT_INTEGER = rf"(?:{GROUPED_INTEGER}|[0-9]+)"
COUNT_SEPARATOR = r"(?i:\s+(?:из|(?:out\s+)?of)\s+|\s*/\s*)"
AFTER_COUNT_OF = re.compile(rf"[0-9]{COUNT_SEPARATOR}$")
COUNT_MODIFIER = r"(?i:[а-яё-]+(?:ых|их))"


def check_observation_date(date: str, line: str) -> dict[tuple[int, int], str]:
    dates = evidence.date_spans(line)
    if dates and date not in dates.values():
        raise ValueError("Дата измерения расходится с датой в источнике.")
    return dates


def dated_observation(date: str, line: str, quote: str) -> tuple[str, str, dict[tuple[int, int], str]]:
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
           r"план(?:а|у|ом|ов\w*)?|прогноз\w*|ожида\w*|предварительная\s+оценка|оценка\s+готовности|"
           r"target|threshold|goal|forecast|planned|expected|estimated|estimate)")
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


def is_reported_quantity(line: str, start: int, end: int) -> bool:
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


def count_in_quote(
    value: str, unit: str, line: str, dates: dict[tuple[int, int], str], excerpts: Sequence[tuple[int, int]], *,
    check_role: bool,
) -> bool:
    pattern = rf"(?<![0-9])({COUNT_INTEGER}){COUNT_SEPARATOR}({COUNT_INTEGER})\s+(?:{COUNT_MODIFIER}\s+)*{unit}"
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


def check_quote(
    value: str, unit: str, date: str, quote: str, *, full_line: str | None = None, allow_counts: bool = False,
) -> None:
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


def verify_observation_source(root: Path, source: object) -> tuple[EvidenceRef, str]:
    """Verify the quoted fragment and retain its full context for date and value checks."""
    checked, line = evidence.verify_source_line(root, source, allow_originals=True)
    require_shared_sources(root, [checked])
    return checked, line


def resolve_observation_source(
    root: Path, source: Mapping[str, Any], *, records: dict[Path, Any],
) -> EvidenceRef:
    """Recheck receipts and current personal facts, including edits made after the measurement."""
    return resolve_event_source(root, source, records=records, bind_section=False)


def observation_reference(
    root: Path, source: Mapping[str, Any], *, records: dict[Path, Any],
) -> Mapping[str, Any]:
    try:
        return resolve_observation_source(root, source, records=records)
    except (ValueError, OSError):
        # A lost or restricted original can no longer authorize publication of the saved text.
        if evidence.is_original_path(source["path"]):
            source = {key: source[key] for key in ("path", "line", "id", "ref")}
        return {**source, "unavailable": True}


def protect_evidence_text(row: dict[str, Any]) -> dict[str, Any]:
    """Withhold free text that can repeat a restricted original, including the prior version of an edit."""
    def hidden(ref: Any) -> bool:
        return bool(isinstance(ref, dict) and ref.get("unavailable")
                    and isinstance(ref.get("path"), str) and evidence.is_original_path(ref["path"]))

    if any(hidden(ref) for ref in row.get("proposalSources") or ()):
        row.update(proposedMonth=None, proposalReason="", proposalUnavailable=True)
    if row.get("dueChanges") and row["dueChanges"][-1].get("evidenceUnavailable"):
        row["dueReason"] = None
    if hidden(row.get("source")) or any(hidden(ref) for ref in row.get("sources") or ()):
        if row.get("customerDecision") is True:
            row.update(customerDecision=False, evidenceUnavailable=True)
        for field in ("reason", "dueReason", "text", "blocked", "action"):
            if row.get(field):
                row[field] = ""
        if row.get("field") in ("latest", "brief"):
            row["after"] = ""
        for field in ("dateEvidence", "reportedEvidence"):
            row.pop(field, None)
    if row.get("field") in ("latest", "brief") and any(hidden(ref) for ref in row.get("beforeSources") or ()):
        row["before"] = ""
    return row


def visible_snapshot(root: Path, value: Any, *, compact_metrics: bool = False) -> Any:
    """Copy the view, preserving sealed decisions while checking original excerpts at display time."""
    records: dict[Path, Any] = {}

    def project(item: Any) -> Any:
        if isinstance(item, list):
            return [project(v) for v in item]
        if not isinstance(item, dict):
            return item
        if isinstance(item.get("path"), str) and evidence.is_original_path(item["path"]):
            fields = ("path", "line", "id", "ref")
            if item.get("unavailable") or not item.get("quote") or not all(item.get(k) for k in fields):
                return {**{k: item[k] for k in fields if k in item}, "unavailable": True}
            return dict(observation_reference(root, item, records=records))
        # Skip only metric histories, retaining outcome decisions and unrelated journals.
        omit: tuple[str, ...] = ()
        if compact_metrics and ("criteria" in item or "primary" in item):
            omit = ("history", "baselineHistory", "resolutionHistory", "targetHistory")
        return protect_evidence_text({key: project(v) for key, v in item.items() if key not in omit})

    return project(value)


def ratio_measurement(
    numerator: object, denominator: object, day: str, quote: str, *, full_line: str | None = None,
) -> dict[str, Any]:
    """One dated count pair, never two unrelated counts or an invented quoted percent."""
    if not all(re.fullmatch(r"[0-9]{1,60}", str(number)) for number in (numerator, denominator)):
        raise ValueError("Укажите числитель и знаменатель целыми неотрицательными числами.")
    n, d = int(str(numerator)), int(str(denominator))
    if n > d:
        raise ValueError("Числитель доли не может быть больше знаменателя.")
    line, excerpt, dates = dated_observation(day, full_line or quote, quote)
    pattern = rf"(?<![\w.,:+−/-])({COUNT_INTEGER}){COUNT_SEPARATOR}({COUNT_INTEGER})(?![\w/]|[.,]\d)"
    for pair in re.finditer(pattern, line):
        if AFTER_COUNT_OF.search(line, 0, pair.start()) or any(a < pair.end() and b > pair.start() for a, b in dates):
            continue
        if tuple(int(x.translate(UNGROUP_TRANS)) for x in pair.groups()) != (n, d):
            continue
        if not any(m.start() <= pair.start() and pair.end() <= m.end() for m in re.finditer(re.escape(excerpt), line)):
            continue
        if not is_reported_quantity(line, pair.start(), pair.end()):
            continue
        with localcontext() as ctx:
            ctx.prec = 30
            value = format(Decimal(n) * 100 / Decimal(d), "f") if d else None
        return {"value": value, "numerator": n, "denominator": d}
    raise ValueError("В одной строке источника укажите фактический счёт «сколько из скольких» за тот же период.")


def measurement_to_state(row: Mapping[str, Any]) -> dict[str, Any]:
    source = {k: v for k, v in row["source"].items() if k != "href"}
    return {**{k: row[k] for k in ("date", "value", "recordedAt", "version", "window", "numerator", "denominator",
                                   *DEFINITION_FIELDS) if k in row}, "source": source}


def read_ledger(
    record: Mapping[str, Any], *, root: Path | None = None,
) -> tuple[list[tuple[None, dict[str, Any]]], None]:
    """Return measurements newest-first from canonical Settings/State/ JSON."""
    present, raw = state_store.get_domain(root, "key_result", record.get("id"), "measurements")
    if present and root is not None:
        state_rel = state_store.relative_path(root, "key_result", record["id"])
        if not isinstance(raw, list):
            raise storage.ConflictError(f'Проверьте историю измерений в «{record["title"]}» ({state_rel}).')
        chronological: list[dict[str, Any]] = []
        for item in raw:
            try:
                if not isinstance(item, dict) or not record.get("unit"):
                    raise ValueError
                date = measured_date(item["date"])
                source = evidence.linked_source(item["source"], allow_originals=True)
                unit = require_line(item.get("unit", record["unit"]), "единицу измерения")
                period = item.get("period", "point")
                if "recordedAt" in item and not datetime.fromisoformat(item["recordedAt"]).tzinfo:
                    raise ValueError
                if period != "point" and (type(item.get("version")) is not int or item["version"] <= 0):
                    raise ValueError
                threshold = parse_number(item["target"]) if item.get("target") is not None else None
                options("numeric", unit, threshold, period=period,
                        mode=item.get("mode", "once"), ratio=item.get("ratio", False))
                if item.get("window") != window_key(period, date):
                    raise ValueError
                if item.get("ratio"):
                    pair = ratio_measurement(item["numerator"], item["denominator"], date, source["quote"])
                    value = pair["value"]
                    if value != item["value"]:
                        raise ValueError
                else:
                    value = parse_number(item["value"])
                    check_quote(value, unit, date, source["quote"], allow_counts=True)
            except (KeyError, ValueError, TypeError) as error:
                raise storage.ConflictError(
                    f'Проверьте измерение в «{record["title"]}» ({state_rel}).'
                ) from error
            chronological.append({**measurement_to_state(item), "date": date, "value": value, "source": source})
        return [(None, row) for row in reversed(chronological)], None
    return [], None


def check_write_base(root: Path, entry: CardEntry, before: bytes | None) -> None:
    """Don't combine a just-edited state file with an older validated prefix."""
    path, data, record, _ = entry
    actual = state_store.effective_revision(root, "key_result", record["id"], record["md_revision"], state_bytes=before)
    if path.is_symlink() or path.read_bytes() != data or actual != record["revision"]:
        raise storage.ConflictError("Карточка ключевого результата изменилась. Перечитайте её.")


def check_revision(record: Mapping[str, Any], revision: str) -> None:
    if revision != record["revision"]:
        raise storage.ConflictError("Карточка ключевого результата изменилась. Перечитайте её.")


def valid_revision(revision: object) -> None:
    if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision):
        raise ValueError("Укажите прочитанную ревизию карточки ключевого результата.")


def observation_replayed(
    newest_first: Iterable[Mapping[str, Any]], observation: Mapping[str, Any], *, fresh_revision: bool,
) -> bool:
    cited = evidence.source_identity(observation["source"])
    for previous in newest_first:
        if previous["date"] != observation["date"]:
            continue
        if (all(previous.get(k) == observation.get(k) for k in ("value", "window", "numerator", "denominator", "version"))
                and evidence.source_identity(previous["source"]) == cited):
            return True
        if fresh_revision:
            break
    return False


def request_identity(namespace: str, request_id: str | None, fields: dict[str, Any], payload: object) -> str:
    if request_id is None:
        return str(uuid.uuid4())
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
        raise ValueError("Некорректный идентификатор запроса.")
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    fields["creation_hash"] = fingerprint
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/{namespace}/" + request_id))


def iter_objectives(root: Path, plan_ids: Collection[str] | None = None) -> Iterator[Objective]:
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


def iter_key_results(root: Path, objective_ids: Collection[str] | None = None) -> Iterator[CardEntry]:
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


def plan_task_ids(root: Path, plan_ids: Collection[str]) -> dict[str, list[str]]:
    """Resolve only explicit parent IDs; a legacy goal title has no period."""
    if not plan_ids:
        return {}
    parents = {goal["id"]: goal["planId"] for goal in iter_objectives(root, plan_ids)}
    # Keep an empty entry for an OKR plan even before its first KR is created.
    plan_tasks: dict[str, dict[str, None]] = {plan_id: {} for plan_id in parents.values()}
    if parents:
        for kr_path, _, record, _ in iter_key_results(root, parents):
            dest = plan_tasks.setdefault(parents[record["objective_id"]], {})
            dest.update(dict.fromkeys(plan_core.membership(record["body"], root=root, record=record, card_path=kr_path)[0]))
    return {plan_id: list(tasks) for plan_id, tasks in plan_tasks.items()}

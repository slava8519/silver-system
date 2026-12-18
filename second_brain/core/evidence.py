"""Resolve and verify line citations to vault cards and preserved Inbox originals."""

from __future__ import annotations

from itertools import chain
import os
from pathlib import Path, PurePosixPath
import re
import stat
from typing import Any, Iterator, Mapping, Optional, Sequence, cast
from urllib.parse import quote

from . import archive_reader, citations, storage
from . import originals, receipts
from .event_calendar import check_expression_line, validate_event_basis
from .markdown_sections import same_section
from .types import EvidenceRef


_MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня",
           "июля", "августа", "сентября", "октября", "ноября", "декабря")
_DATE_PATTERNS = (
    re.compile(r"(?<!\d)(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})(?!\d)"),
    re.compile(r"(?<!\d)(?P<day>\d{1,2})\.(?P<month>\d{1,2})\.(?P<year>\d{4})(?!\d)"),
    re.compile(r"(?<!\d)(?P<day>\d{1,2})\s+(?P<month>" + "|".join(_MONTHS) + r")\s+(?P<year>\d{4})(?!\d)", re.I),
)
_ORIGINAL = re.compile(r"Sources/Originals/([0-9a-f]{64})\.(?:txt|md)\Z")
_NESTED_ORIGINAL_ROOTS = (("Sources", "Originals"), ("Sources", "Extracted"))
_NESTED_ORIGINAL_EXTS = frozenset({".md", ".txt"})
_MAX_ORIGINAL_BYTES = 16 * 1024 * 1024
_DAY_MONTH = re.compile(r"(?<!\w)(\d{1,2})\s+(" + "|".join(_MONTHS) + r")\b", re.I)
_RESULT = re.compile(
    r"\b(?:(?:заверш[её]н|выполнен|закончен|сделан|принят|сдан|готов|подписан|"
    r"получен|передан|отправлен|проверен|доставлен|опубликован|закрыт|утвержд[её]н|"
    r"пройден|подготовлен|согласован|собран|установлен|сравн[её]н)(?:а|о|ы)?|"
    r"(?:завершил|выполнил|закончил|сделал|принял|сдал|подписал|получил|передал|отправил|"
    r"проверил|доставил|опубликовал|закрыл|подготовил|согласовал|собрал|установил|"
    r"забрал|сравнил)(?:а|о|и)?|состоял(?:ась|ось|ся|ись)|"
    r"done|completed|finished|accepted|delivered|signed|received)\b", re.I)
_TENTATIVE_RESULT = re.compile(
    r"\?|(?<!в )\b(?:срок(?:а|и)?|дедлайн|deadline)\b|"
    r"\b(?:не|нет|ли|бы|если|якобы|возможно|вероятно|без\s+подтверждения|по\s+плану|"
    r"дат[ауы]\s+(?:сдачи|завершения|выполнения|окончания)|"
    r"частичн\w*|наполовину|почти|долж\w*|буд(?:ет|ут)|планир\w*|запланир\w*|ожида\w*|прогноз\w*|"
    r"no|not|never|without|cannot|[a-z]+n['’]t|if|should|will|expected|planned|partially|almost|"
    r"unconfirmed|unverified|maybe|might|could|would)\b", re.I)
_COMPLETION_SUBJECT = (r"(?:(?:отметк[ау]|факт|подтверждение)\s+(?:о\s+)?"
                       r"(?:завершени[ия]|выполнени[ия])|завершение|при[её]мк[ау])")
_WITHDRAWAL = re.compile(
    rf"\b(?:{_COMPLETION_SUBJECT}(?:\s+(?:задачи|работы))?\s+"
    rf"(?:снят[ао]?|отозван[ао]?|отмен[её]н[ао]?)|"
    rf"(?:снял[аи]?|отозвал[аи]?|отменил[аи]?)\s+{_COMPLETION_SUBJECT}|"
    r"(?:задача|работа)\s+(?:переоткрыта|возвращена\s+в\s+работу)|"
    r"(?:переоткрыл[аи]?\s+(?:задачу|работу)|вернул[аи]?\s+(?:задачу|работу)\s+в\s+работу)|"
    r"(?:task|work)\s+(?:was\s+)?reopened|completion\s+(?:was\s+)?(?:withdrawn|revoked))\b", re.I)


def _is_nested_original(relative: str) -> bool:
    if not relative or "\\" in relative or any(ord(c) < 32 for c in relative):
        return False
    path = PurePosixPath(relative)
    if path.as_posix() != relative or path.is_absolute():
        return False
    parts = path.parts
    if len(parts) < 3 or parts[:2] not in _NESTED_ORIGINAL_ROOTS:
        return False
    if any(part in ("", ".", "..") or part.startswith(".") for part in parts):
        return False
    return path.suffix.lower() in _NESTED_ORIGINAL_EXTS


def is_original_path(relative: str | PurePosixPath | Path) -> bool:
    rel_posix = relative.as_posix() if isinstance(relative, (PurePosixPath, Path)) else relative
    return _ORIGINAL.fullmatch(rel_posix) is not None or _is_nested_original(rel_posix)


SourceIdentity = tuple[str, str, str, Optional[int]]


def source_identity(source: Mapping[str, Any]) -> SourceIdentity:
    """An immutable original keeps its line numbers. Editable Markdown can move."""
    line = source["line"] if is_original_path(source.get("path", "")) else None
    return source["id"], source["ref"], source["quote"], line


def _read_nested_original(
    root: Path, relative: PurePosixPath, *, cache: dict[Path, Any] | None = None,
) -> tuple[str, list[str]]:
    target = storage.inside_vault(root, relative)
    cache_key = target.with_name(target.name + "\0nested")
    if cache is not None and cache_key in cache:
        return cast("tuple[str, list[str]]", cache[cache_key])
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(target, flags)
    except OSError as exc:
        if target.is_symlink():
            raise ValueError("Путь к оригиналу содержит символическую ссылку.") from exc
        if not target.exists():
            raise FileNotFoundError("Оригинал источника не найден.") from exc
        raise ValueError("Не удалось открыть оригинал источника.") from exc
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Ожидался обычный файл оригинала.")
        if info.st_size > _MAX_ORIGINAL_BYTES:
            raise ValueError("Файл оригинала слишком большой.")
        raw = stream.read(_MAX_ORIGINAL_BYTES + 1)
    if len(raw) > _MAX_ORIGINAL_BYTES or b"\x00" in raw:
        raise ValueError("Файл оригинала нельзя прочитать как текст.")
    digest = str(originals.bytes_digest(raw))
    lines = originals.decode_lines(raw)
    result = (digest, lines)
    if cache is not None:
        cache[cache_key] = result
        cache[target] = lines
    return result


def original_lines(root: Path, relative: str | PurePosixPath | Path, *, cache: dict[Path, Any] | None = None) -> list[str]:
    if isinstance(relative, str):
        rel_path = PurePosixPath(relative)
    elif isinstance(relative, Path):
        rel_path = PurePosixPath(relative.as_posix())
    else:
        rel_path = relative
    rel_posix = rel_path.as_posix()
    expected = root / rel_path
    if cache is not None and expected in cache:
        return cast("list[str]", cache[expected])
    if _ORIGINAL.fullmatch(rel_posix) is not None:
        path, lines = originals.original_text(root, rel_path.stem)
        if path != expected:
            raise storage.ConflictError("Путь не совпадает с сохранённым оригиналом.")
        if cache is not None:
            cache[path] = lines
        return lines
    if _is_nested_original(rel_posix):
        _, lines = _read_nested_original(root, rel_path, cache=cache)
        return lines
    raise ValueError("Укажите сохранённый текст в Sources/Originals/ или Sources/Extracted/.")


def original_identity_lines(
    root: Path, relative: PurePosixPath, *, cache: dict[Path, Any] | None = None,
) -> tuple[str, list[str]]:
    """Bind decoded source lines to the digest of the same original, before newline or BOM normalization."""
    if _ORIGINAL.fullmatch(relative.as_posix()) is not None:
        return relative.stem, original_lines(root, relative, cache=cache)
    if _is_nested_original(relative.as_posix()):
        return _read_nested_original(root, relative, cache=cache)
    raise ValueError("Укажите сохранённый текст в Sources/Originals/ или Sources/Extracted/.")


def date_spans(line: str) -> dict[tuple[int, int], str]:
    dates = {}
    for pattern in _DATE_PATTERNS:
        for match in pattern.finditer(line):
            month = match["month"].lower()
            number = _MONTHS.index(month) + 1 if month in _MONTHS else int(month)
            dates[match.span()] = f'{match["year"]}-{number:02}-{int(match["day"]):02}'
    return dates


def _source_shape(relative: Any, allow_originals: bool) -> PurePosixPath:
    if not isinstance(relative, str) or not relative or "\\" in relative or any(ord(c) < 32 for c in relative):
        raise ValueError("Укажите путь к заметке или проекту внутри хранилища.")
    path = PurePosixPath(relative)
    if archive_reader.archive_path(relative) and relative == path.as_posix():
        return path
    if allow_originals and is_original_path(relative):
        return path
    if (path.as_posix() != relative or len(path.parts) < 2 or path.parts[0] not in storage.KINDS.values()
            or path.suffix.lower() != ".md" or any(p.startswith(".") for p in path.parts)):
        if allow_originals:
            raise ValueError("Укажите заметку или проект в папках карточек либо сохранённый текст в Sources/Originals/.")
        raise ValueError("Укажите заметку или проект в папках карточек хранилища.")
    return path


def linked_source(source: Mapping[str, Any], *, allow_originals: bool = False) -> EvidenceRef:
    # Reconstruct links locally even if someone edited metadata in their text editor.
    path = _source_shape(source["path"], allow_originals)
    if (not isinstance(source["id"], str) or not source["id"] or type(source["line"]) is not int
            or source["line"] < 1 or not re.fullmatch("[0-9a-f]{64}", source["ref"])
            or "section" in source and (not isinstance(source["section"], str)
                                        or not re.fullmatch(r"[0-9a-f]{64}(?:\.[0-9a-f]{64})?", source["section"]))
            or not isinstance(source["quote"], str)):
        raise ValueError("Неполная ссылка на источник в карточке.")
    if path.parts[0] == "Sources":
        if _ORIGINAL.fullmatch(path.as_posix()) is not None:
            if source["id"] != path.stem:
                raise ValueError("ID оригинала не совпадает с путём.")
            return cast(EvidenceRef, {**source, "href": f'/original/{path.stem}?start={source["line"]}'})
        if not re.fullmatch("[0-9a-f]{64}", source["id"]):
            raise ValueError("ID оригинала должен быть SHA-256 файла.")
        encoded = quote(path.as_posix(), safe="/")
        return cast(EvidenceRef, {**source, "href": f'/original/?path={encoded}&start={source["line"]}'})
    return cast(EvidenceRef, {**source, "href": citations.source_link(source, source["line"], source["ref"], section=source.get("section"))})


def verify_source_line(
    root: Path, item: Any, *, records: dict[Path, Any] | None = None, allow_originals: bool = False, bind_section: bool = False
) -> tuple[EvidenceRef, str]:
    """Read the caller's quote and its complete line from the same file revision."""
    if not isinstance(item, dict):
        raise ValueError("Проверьте формат ссылки на строку.")
    relative = _source_shape(item.get("path"), allow_originals)
    path = storage.inside_vault(root, relative)
    number = item.get("line")
    if type(number) is not int or number < 1:
        raise ValueError("Укажите положительный номер строки источника.")
    if relative.parts[0] == "Sources":
        identifier, lines = original_identity_lines(root, relative, cache=records)
        if number > len(lines):
            raise ValueError("Укажите существующую строку оригинала.")
        line_text = lines[number - 1]
        source, _ = _verified(item, identifier, citations.line_ref(line_text), line_text)
        receipts.require_shared_original(root, identifier, number, source["quote"], line_text, cache=records)
        return source, line_text
    record: Mapping[str, Any]
    if records is not None and path in records:
        record = records[path]
    else:
        record = (archive_reader.read_path(root, relative) if archive_reader.archive_path(relative)
                  else storage.read_record(path, include_raw=True))
        if records is not None:
            records[path] = record
    if record["type"] not in ("note", "project", "direction", *archive_reader.ARCHIVE_TYPES):
        raise ValueError("Укажите строку заметки, проекта или направления.")
    if (record["type"] in ("project", "direction") and number >= record["body_start"] and item.get("id") == record["id"]
            and item.get("ref") and archive_reader.latest_plan(record, root=root) != item.get("archivePlan")):
        record, fragment = citations.open_card_citation(root, item)
        number = fragment["start"]
        item = {**item, "path": fragment["path"], "line": number, "id": record["id"]}
    elif number < record["body_start"]:
        maybe_fragment = next((s for _, s in citations.state_sources(root, path, record) if s["start"] == number), None)
        if maybe_fragment is None:
            raise ValueError("В шапке карточки доступны статус, срок, следующий шаг и владелец.")
        fragment = maybe_fragment
    else:
        fragment = citations.source_fragment(root, path, record, number, cited_ref=item.get("ref"),
                                             bind_section=bind_section or "section" in item)
    line_text = next(row["text"] for row in fragment["lines"] if row["n"] == number)
    source, line_text = _verified(item, record["id"], fragment["ref"], line_text)
    if record["type"] not in archive_reader.ARCHIVE_TYPES and "section" in item and (
            not isinstance(item["section"], str) or not same_section(item["section"], fragment.get("section", ""))):
        raise storage.ConflictError("Раздел источника изменился. Перечитайте основание.")
    if "section" in fragment:
        source["section"] = fragment["section"]
    if fragment.get("archivePlan"):
        source["archivePlan"] = fragment["archivePlan"]
    return source, line_text


def _verified(item: Mapping[str, Any], identifier: str, fingerprint: str, line_text: str) -> tuple[EvidenceRef, str]:
    quote = item.get("quote", line_text.strip())
    if not isinstance(quote, str) or not quote.strip() or len(quote) > 600 or quote not in line_text:
        raise ValueError("Укажите точную цитату из выбранной строки (до 600 символов).")
    if (("ref" in item and item["ref"] != fingerprint)
            or ("id" in item and item["id"] != identifier)):
        raise storage.ConflictError("Строка источника изменилась. Перечитайте основание.")
    source: EvidenceRef = {"path": item["path"], "line": item["line"], "id": identifier, "ref": fingerprint, "quote": quote}
    return source, line_text


def _completion_statements(line: str, dates: Mapping[tuple[int, int], str]) -> Iterator[tuple[int, int]]:
    start = 0
    for stop in re.finditer(r"[;!?]|\.(?!\d)|\Z", line):
        # "2026-11-20. Проверка завершена." is a single dated observation.
        if stop[0] == "." and any(start <= a and b <= stop.start()
                and not line[start:a].strip(" -*#\t") and line[b:stop.start()].strip() in ("", "года", "г")
                for a, b in dates):
            continue
        if stop.end() > start:
            yield start, stop.end()
        start = stop.end()


# The Inbox reviewer identifies the work and its extent. Reject obvious non-results
# in context without requiring any particular vocabulary for the work itself.
_NOT_WORK = re.compile(
    r"\b(?:план(?= на|\s*[:—-])|будем|буду|намерен\w*|предстоит|завтра|собираемся|надо|нужно|пересказ|повторяю|цитирую|"
    r"обсудили|обсуждали|без новостей|ничего нового|остал[аио]?с[ья] прежн\w*|неизмен\w*|план работ\w*|"
    r"созвон|состоялась встреча|прошла встреча|готов[аы]?\s+\w+ть|оценка готовности|"
    r"тишина|по-прежнему|без изменений|нет новостей|пока неизвест\w*|вариант(?:ы)?\s+[а-яa-z0-9]|"
    r"(?:включен[аоы]?|включил[аи]?|добавлен[аоы]?|добавил[аи]?) в план|added to (?:the )?plan|"
    r"plan(?:ned)?|tomorrow|discussed|meeting held|forwarded|quoted|withdrawn|estimated|ready to)\b", re.I)
_RETRACTION = re.compile(
    r"\b(?:ошибочно|это ошибка|опроверг\w*|отзываю|оспарива\w*|(?:уточнение|поправка|исправление)\s*:\s*"
    r"(?:.{0,80}\bне\b|ошиб\w*)|сообщение (?:отозвано|ошибочное)|retracted|reported in error)\b", re.I)
_PARTIAL = re.compile(
    r"\b(?:только (?:од\w+|перв\w+|часть)|частичн\w*|наполовину|почти|"
    r"(?:перв\w+|очередн\w+|промежуточн\w+)\s+(?:этап\w*|част\w*|шаг\w*)|"
    r"оста(?:лся|л[аои]сь|[её]тся|ются)(?!\s+(?:0\b|ноль\b))|"
    r"(?:требуется|нужна) доработ\w*|(?:выполн\w*|готов[аоы]?|заверш\w*) (?:только )?часть|половин[ау]|"
    r"(?:од\w+|дв[ае]|три|четыре|перв\w+)\s+из\s+\w+|ещ[её] не|предстоит|"
    r"завтра (?:ещ[её] )?\w+(?:им|ем|ём)|"
    r"partially|only (?:one|the first)|remaining|still to (?:do|go))\b", re.I)
_PERFORMED = re.compile(
    r"\b(?:[а-яё]{2,}(?:[аиыуеяо]л[аио]?|[аеё]н[аоы]?|лись|лся|лась|лось|[сзш]ли)|"
    r"прош(?:ли|ла|ло|[её]л)|принимаю|[a-z]{3,}ed|built|ran|sent|done)\b", re.I)
_CLAUSE = re.compile(r",\s+|\s+(?:и|но|а|and|but)\s+", re.I)


def partial_result(line: str) -> bool:
    """A remainder or incomplete counter cannot establish the entire deliverable."""
    if _PARTIAL.search(line):
        return True
    # A standalone readiness measurement can coexist with a separately confirmed
    # milestone. A percentage qualifying the result itself limits its extent.
    if re.search(r"\b(?:готов|выполнен|сделан|заверш[её]н)[аоы]?\s+(?:на\s+)?\d{1,2}(?:[.,]\d+)?\s*%", line, re.I):
        return True
    return any(int(m[1]) < int(m[2]) for m in re.finditer(
        r"(?<![\w./-])(\d{1,9})(?:\s+(?:из|of|out of)\s+|\s*/\s*)(\d{1,9})(?![\w/-]|\.\d)", line, re.I))


def confirmed_not_started(line: str, quote: str) -> bool:
    """Distinguish a dated zero or explicit non-start from a lack of news."""
    if ("?" in line or _RETRACTION.search(line) or _NOT_WORK.search(line)
            or re.search(r"\b(?:не|not)\s+0|\b(?:если|if|планиру\w*)\b", line, re.I)):
        return False
    return bool(re.search(r"\b(?:не (?:начинал[аи]?|приступал[аи]?|начат[аоы]?)|not (?:yet )?started)\b|"
                          r"(?<![\w.,])0(?:[.,]0+)?\s*%", quote, re.I))


def no_progress_report(line: str, quote: str, day: str) -> bool:
    """Reject explicit non-starts, retractions and planning-only updates as positive estimates."""
    return bool(_RETRACTION.search(line) or confirmed_not_started(line, quote)
                or (_NOT_WORK.search(line) and not reports_work(line, quote, day)))


def _performed_clause(statement: str, left: int, right: int, day: str) -> bool:
    """Require the result verb inside the quote, retaining the surrounding clause for negatives."""
    if re.search(r"\?|\b(?:если|бы|if|unless|пересказ|повторяю|цитирую|quoted|forwarded|"
                 r"в (?:прошлом|предыдущем|старом) (?:письме|сообщении|отч[её]те))\b", statement, re.I):
        return False
    start = 0
    for stop in chain(_CLAUSE.finditer(statement), (None,)):
        end = stop.start() if stop else len(statement)
        clause = statement[start:end]
        excerpt = statement[max(start, left):min(end, right)] if left < end and right > start else ""
        if (len(re.findall(r"[^\W\d_]+", excerpt)) >= 2
                and (_RESULT.search(excerpt) or _PERFORMED.search(excerpt))
                and not _NOT_WORK.search(clause) and not set(date_spans(clause).values()) - {day}
                and all(re.fullmatch(r"частичн\w*|наполовину|partially", m[0], re.I)
                        for m in _TENTATIVE_RESULT.finditer(clause))):
            return True
        if stop:
            start = stop.end()
    return False


def reports_work(line: str, quote: str, day: str) -> bool:
    """Check a linked work report, including a negation outside the selected words."""
    dates = date_spans(line)
    pos = line.find(quote)
    stop = pos + len(quote)
    if (pos < 0 or line.find(quote, pos + 1) >= 0 or line.lstrip().startswith(">")
            or _WITHDRAWAL.search(line) or _RETRACTION.search(line)
            or (pos and line[pos - 1].isalnum() and quote[0].isalnum())
            or (stop < len(line) and line[stop].isalnum() and quote[-1].isalnum())):
        return False
    for start, end in _completion_statements(line, dates):
        if end <= pos or start >= stop:
            continue
        fragment = line[max(start, pos):min(end, stop)]
        if len(re.findall(r"[^\W\d_]+", fragment)) < 2:
            continue
        # The primary quote should start with the result itself. Work still to
        # do in later sentences neither proves nor negates that result.
        return _performed_clause(line[start:end], pos-start, stop-start, day)
    return False


def _schedule_dates(date: str, line: str) -> dict[tuple[int, int], str]:
    dates = date_spans(line)
    for match in _DAY_MONTH.finditer(line):
        # A quotation ending before the year cannot discard a contradictory year in the source.
        if not any(start <= match.start() < end for start, end in dates):
            month = _MONTHS.index(match[2].lower()) + 1
            dates[match.span()] = f"{date[:4]}-{month:02}-{int(match[1]):02}"
    return dates


_FORECAST = re.compile(r"\b(?:прогноз\w*|ожида\w*|ориентир\w*|рассчитыва\w*|завершим|планируем|"
                       r"по (?:первой |новой )?оценке|forecast\w*|expect\w*|eta)\b", re.I)
_AGREED = re.compile(r"\b(?:согласован\w*|договорил\w*|дедлайн\w*|deadline|agreed|due)\b", re.I)
_START = re.compile(r"\b(?:начал[оа]|начинаем|начн[её]м|старт\w*|start(?:ing)?)\b", re.I)
_BASELINE = re.compile(r"\b(?:планов\w+ (?:конец|окончание|завершение)|базов\w+ дат\w*|"
                       r"(?:окончание|завершение) по плану|baseline|planned (?:end|finish))\b", re.I)


def _schedule_claims(field: str, date: str, quote: str, line: str) -> set[str]:
    """Collect explicit targets, excluding a report dateline, a deadline and a clipped year."""
    dates = _schedule_dates(date, line) if field == "forecast" else date_spans(line)
    cues = {"forecast": _FORECAST, "start": _START, "baseline": _BASELINE}
    if _RETRACTION.search(line) or _WITHDRAWAL.search(line):
        return set()
    claims = set()
    quoted = list(re.finditer(re.escape(quote), line))
    for left, right in _completion_statements(line, dates):
        sentence = line[left:right]
        if "?" in sentence or re.search(r"\b(?:если|if)\b", sentence, re.I):
            continue
        for match in re.finditer(r"[^,;]+", sentence):
            clause = match[0]
            cue = cues[field].search(clause)
            if not cue or re.search(r"\b(?:не|отмен\w*|not|cancelled)\b", clause, re.I):
                continue
            if field == "forecast" and _AGREED.search(clause):
                continue
            if (field != "start" and _START.search(clause)) or (field != "baseline" and _BASELINE.search(clause)):
                continue
            if field != "forecast" and re.search(r"\b(?:прогноз\w*|forecast\w*|eta)\b", clause, re.I):
                continue
            start, end = left + match.start(), left + match.end()
            for (a, b), target in dates.items():
                if not (start <= a and b <= end):
                    continue
                # A leading dateline can be followed by "года" or plain text,
                # without a full stop. Only an explicit date-as-label can precede the cue.
                if b <= start + cue.start():
                    if (line[b:start + cue.start()].strip() not in ("—", "–", "-")
                            or any(start + cue.end() <= x < end for x, _ in dates)):
                        continue
                if any(m.start() <= a and b <= m.end() for m in quoted):
                    claims.add(target)
    return claims


def confirms_forecast(root: Path, source: Mapping[str, Any], date: str) -> bool:
    """Only attach a second card as evidence if it actually states the chosen forecast."""
    verified, line = verify_source_line(root, source)
    return _schedule_claims("forecast", date, verified["quote"], line) == {date}


def _completion_date_in_quote(date: str, quote: str, line: str) -> bool:
    """Check the result and its date together, including the context outside a shortened quote."""
    if partial_result(line) or _RETRACTION.search(line) or _WITHDRAWAL.search(line):
        return False
    dates = _schedule_dates(date, line)
    for quoted in re.finditer(re.escape(quote), line):
        claimed = {(a, b): v for (a, b), v in dates.items() if quoted.start() <= a and b <= quoted.end()}
        if date not in claimed.values():
            continue
        completed: set[str] = set()
        for left, right in _completion_statements(line, dates):
            if _TENTATIVE_RESULT.search(line, left, right):
                continue
            if any(left <= a and b <= right for a, b in claimed) and any(
                    quoted.start() <= result.start() and result.end() <= quoted.end()
                    for result in _RESULT.finditer(line, left, right)):
                # Include every date in the full statement; a shorter quote must not hide ambiguity.
                completed.update(v for (a, b), v in dates.items() if left <= a and b <= right)
        if completed == {date}:
            return True
    return False


def _withdrawal_in_quote(quote: str, line: str) -> bool:
    for left, right in _completion_statements(line, date_spans(line)):
        if _TENTATIVE_RESULT.search(line, left, right):
            continue
        for decision in _WITHDRAWAL.finditer(line, left, right):
            if any(fragment.start() <= decision.start() and decision.end() <= fragment.end()
                   for fragment in re.finditer(re.escape(quote), line)):
                return True
    return False


def verify_sources(
    root: Path,
    provided: Any,
    *,
    allow_originals: bool = False,
    completion_date: str | None = None,
    forecast_date: str | None = None,
    planned_date: tuple[str, str] | None = None,
    clear_completion: bool = False,
    max_sources: int = 8,
) -> list[EvidenceRef]:
    if not isinstance(provided, list) or len(provided) > max_sources:
        raise ValueError("Укажите до восьми ссылок на отдельные строки." if max_sources == 8
                         else f"Укажите до {max_sources} ссылок на отдельные строки.")
    sources: list[EvidenceRef] = []
    confirmed_date = False
    claim = ("forecast", forecast_date) if forecast_date else planned_date
    targets: set[str] = set()
    withdrawn = False
    for item in provided:
        source, line = verify_source_line(root, item, allow_originals=allow_originals)
        if claim:
            targets.update(_schedule_claims(*claim, source["quote"], line))
        if completion_date and _completion_date_in_quote(completion_date, source["quote"], line):
            confirmed_date = True
        if clear_completion and _withdrawal_in_quote(source["quote"], line):
            withdrawn = True
        if source not in sources:
            sources.append(source)
    if planned_date and targets != {planned_date[1]}:
        raise ValueError("Для плановой даты укажите источник с датой или owner_confirmed=true и reason.")
    if forecast_date and targets != {forecast_date}:
        raise ValueError("Укажите строку с датой прогноза. Для расчётного прогноза укажите обоснование без цитаты.")
    if completion_date and not confirmed_date:
        raise ValueError("Укажите цитату с подтверждённым результатом и однозначной датой завершения "
                         "или явное подтверждение владельца.")
    if clear_completion and not withdrawn:
        raise ValueError("Укажите цитату об отмене завершения или явное решение владельца снять отметку.")
    return sources


def dated_quote(date: str, sources: Sequence[Mapping[str, Any]]) -> str | None:
    """Find a supplied quotation that states the complete event date."""
    for source in sources:
        if date in date_spans(source["quote"]).values():
            return cast(str, source["quote"])
    return None


def require_event_date(
    date: str, sources: Sequence[Mapping[str, Any]], basis: Mapping[str, Any] | None = None,
    *, root: Path | None = None,
) -> None:
    if basis is not None:
        validate_event_basis(date, sources, basis)
        for key, index in (("expression", "source"), ("anchor", "anchor_source")):
            if key in basis:
                source = sources[basis[index]]
                if root is None:
                    raise ValueError("Для проверки основания даты нужен оригинал.")
                _, text = verify_source_line(root, source, allow_originals=True)
                check_expression_line(text, source["quote"], basis[key])
    elif dated_quote(date, sources) is None:
        raise ValueError("Дата события должна быть подтверждена цитатой источника.")


def resolve_source(
    root: Path,
    reference: Mapping[str, Any],
    *,
    records: dict[Path, Any] | None = None,
    allow_originals: bool = False,
    bind_section: bool = False,
) -> EvidenceRef:
    """Resolve a previously saved passage after a file rename or a line move."""
    ref = linked_source(reference, allow_originals=allow_originals)
    try:
        source, _ = verify_source_line(root, ref, records=records, allow_originals=allow_originals,
                                       bind_section=bind_section)
        resolved = linked_source(source, allow_originals=allow_originals)
    except (OSError, ValueError):
        if is_original_path(ref["path"]):
            # An immutable original has no replacement card or moved passage.
            raise
        record, fragment = citations.open_card_citation(root, ref)
        line = next(v["text"] for v in fragment["lines"] if v["n"] == fragment["start"])
        if ref["quote"] not in line:
            raise storage.ConflictError("Цитата в исходной записи изменилась.")
        updated: dict[str, Any] = {**ref, "path": fragment["path"], "id": record["id"], "line": fragment["start"],
                                   "href": fragment["href"]}
        if record["type"] in archive_reader.ARCHIVE_TYPES:
            updated.pop("section", None)
        elif bind_section and fragment.get("section"):
            updated["section"] = fragment["section"]
        updated.pop("archivePlan", None)
        if fragment.get("archivePlan"):
            updated["archivePlan"] = fragment["archivePlan"]
        resolved = cast(EvidenceRef, updated)
    if bind_section and resolved.get("section") and not reference.get("section"):
        resolved["sectionState"] = "legacy"
    return resolved

"""Resolve and verify line citations to vault cards and preserved Inbox originals."""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
import re
import stat
from typing import Any, Mapping, Optional, Sequence, cast
from urllib.parse import quote

from . import archive_reader, citations, originals, receipts, storage
from .calendar_phrases import RUSSIAN_MONTHS
from .event_calendar import check_expression_line, validate_event_basis
from .markdown_sections import same_section
from .types import EvidenceRef, validate_literal_span


_DATE_PATTERNS = (
    re.compile(r"(?<!\d)(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})(?!\d)"),
    re.compile(r"(?<!\d)(?P<day>\d{1,2})\.(?P<month>\d{1,2})\.(?P<year>\d{4})(?!\d)"),
    re.compile(r"(?<!\d)(?P<day>\d{1,2})\s+(?P<month>" + "|".join(RUSSIAN_MONTHS) + r")\s+(?P<year>\d{4})(?!\d)", re.I),
)
_ORIGINAL = re.compile(r"Sources/Originals/([0-9a-f]{64})\.(?:txt|md)\Z")
_ORIGINAL_CI = re.compile(r"Sources/Originals/([0-9a-f]{64})\.(?:txt|md)\Z", re.IGNORECASE)
_NESTED_ORIGINAL_ROOTS = (("Sources", "Originals"), ("Sources", "Extracted"))
_NESTED_ORIGINAL_EXTS = frozenset({".md", ".txt"})
_MAX_ORIGINAL_BYTES = 16 * 1024 * 1024


def match_original_digest(relative: str | PurePosixPath | Path, *, case_insensitive: bool = False) -> str | None:
    """Return the lowercase 64-hex SHA-256 digest when relative is a content-addressed original path."""
    rel_posix = relative.as_posix() if isinstance(relative, (PurePosixPath, Path)) else relative
    match = (_ORIGINAL_CI if case_insensitive else _ORIGINAL).fullmatch(rel_posix)
    return match[1].lower() if match else None


def read_regular_utf8_file(
    target: Path,
    *,
    max_bytes: int = _MAX_ORIGINAL_BYTES,
    symlink_error: str = "Путь содержит символическую ссылку.",
    not_found_error: str = "Файл не найден.",
    open_error: str = "Не удалось открыть файл.",
    non_regular_error: str = "Ожидался обычный файл.",
    too_large_error: str = "Файл слишком большой.",
    binary_error: str = "Файл нельзя прочитать как текст.",
    encoding_error: str = "Файл не является корректным текстом UTF-8.",
) -> tuple[str, bytes]:
    """Read a regular UTF-8 text file with O_NOFOLLOW/O_NONBLOCK, size ceiling, and NUL rejection."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(target, flags)
    except OSError as exc:
        if target.is_symlink():
            raise ValueError(symlink_error) from exc
        if not target.exists():
            raise FileNotFoundError(not_found_error) from exc
        raise ValueError(open_error) from exc
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(non_regular_error)
        if info.st_size > max_bytes:
            raise ValueError(too_large_error)
        raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(too_large_error)
    if b"\x00" in raw:
        raise ValueError(binary_error)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(encoding_error) from exc
    if "\0" in text:
        raise ValueError(binary_error)
    return text, raw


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
    return match_original_digest(rel_posix) is not None or _is_nested_original(rel_posix)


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
    text, raw = read_regular_utf8_file(
        target,
        max_bytes=_MAX_ORIGINAL_BYTES,
        symlink_error="Путь к оригиналу содержит символическую ссылку.",
        not_found_error="Оригинал источника не найден.",
        open_error="Не удалось открыть оригинал источника.",
        non_regular_error="Ожидался обычный файл оригинала.",
        too_large_error="Файл оригинала слишком большой.",
        binary_error="Файл оригинала нельзя прочитать как текст.",
        encoding_error="Для разбора нужен текстовый файл в UTF-8.",
    )
    digest = str(originals.bytes_digest(raw))
    lines = text.splitlines()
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
    if match_original_digest(rel_posix) is not None:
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
    if match_original_digest(relative) is not None:
        return relative.stem, original_lines(root, relative, cache=cache)
    if _is_nested_original(relative.as_posix()):
        return _read_nested_original(root, relative, cache=cache)
    raise ValueError("Укажите сохранённый текст в Sources/Originals/ или Sources/Extracted/.")


def date_spans(line: str) -> dict[tuple[int, int], str]:
    dates = {}
    for pattern in _DATE_PATTERNS:
        for match in pattern.finditer(line):
            month = match["month"].lower()
            number = RUSSIAN_MONTHS.index(month) + 1 if month in RUSSIAN_MONTHS else int(month)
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
        if match_original_digest(path) is not None:
            if source["id"] != path.stem:
                raise ValueError("ID оригинала не совпадает с путём.")
            span_extra = (
                {"literal_span": list(validate_literal_span(source["quote"], source["literal_span"]))}
                if "literal_span" in source
                else {}
            )
            return cast(EvidenceRef, {**source, **span_extra, "href": f'/original/{path.stem}?start={source["line"]}'})
        if not re.fullmatch("[0-9a-f]{64}", source["id"]):
            raise ValueError("ID оригинала должен быть SHA-256 файла.")
        encoded = quote(path.as_posix(), safe="/")
        span_extra = (
            {"literal_span": list(validate_literal_span(source["quote"], source["literal_span"]))}
            if "literal_span" in source
            else {}
        )
        return cast(EvidenceRef, {**source, **span_extra, "href": f'/original/?path={encoded}&start={source["line"]}'})
    span_extra = (
        {"literal_span": list(validate_literal_span(source["quote"], source["literal_span"]))}
        if "literal_span" in source
        else {}
    )
    return cast(EvidenceRef, {
        **source,
        **span_extra,
        "href": citations.source_link(source, source["line"], source["ref"], section=source.get("section")),
    })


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
    source: dict[str, Any] = {"path": item["path"], "line": item["line"], "id": identifier, "ref": fingerprint, "quote": quote}
    if "literal_span" in item and item["literal_span"] is not None:
        start, end = validate_literal_span(quote, item["literal_span"])
        source["literal_span"] = [start, end]
    return cast(EvidenceRef, source), line_text


def verify_sources(
    root: Path,
    provided: Any,
    *,
    allow_originals: bool = False,
    max_sources: int = 8,
) -> list[EvidenceRef]:
    if not isinstance(provided, list) or len(provided) > max_sources:
        raise ValueError("Укажите до восьми ссылок на отдельные строки." if max_sources == 8
                         else f"Укажите до {max_sources} ссылок на отдельные строки.")
    sources: list[EvidenceRef] = []
    for item in provided:
        source, _ = verify_source_line(root, item, allow_originals=allow_originals)
        if source not in sources:
            sources.append(source)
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
                check_expression_line(
                    text,
                    source["quote"],
                    basis[key],
                    span=basis.get("span") if key == "expression" else None,
                )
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

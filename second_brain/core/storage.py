"""File-backed records for a Second Brain vault."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
import tempfile
import threading
import uuid
from contextlib import contextmanager, suppress
from datetime import date
from html import escape
from pathlib import Path
from typing import Any, BinaryIO, Callable, Collection, Iterable, Iterator, Mapping, Sequence, cast
from urllib.parse import quote

from .fs_ops import (BOM_UTF8, HELD_LOCKS, LINK_FALLBACK_ERRNOS, ConflictError, UnmanagedMarkdown, UnsupportedSchema,
                     inside_vault, link_exclusive, staged_write, vault_lock)
from .types import Record, Resolution


KINDS = {"direction": "Directions", "note": "Notes", "project": "Projects"}
STATE_FIELDS = ("status", "due", "next_step")
RESOLUTIONS = ("measured", "accepted_by_stakeholder", "cancelled")
PERSON_STATUSES = ("active", "inactive")
TEAM_STATUSES = ("active", "archived")
GROUP_KINDS = ("company", "division", "department", "team", "group")
PERSON_OPTIONAL_SCALARS = ("role", "focus", "external_id")
TEAM_OPTIONAL_SCALARS = ("group_kind", "external_id")
_COMMENT_ESCAPES = {ord(c): f"\\u{ord(c):04x}" for c in "<>\u0085\u2028\u2029"}
PROJECT_EVIDENCE_FIELDS = (*STATE_FIELDS, "owner")
REPORT_ISSUE_FIELDS = ("template_id", "template_version", "template_revision", "series_id", "period_start",
                       "period_end", "created_at", "as_of", "release_date", "editorial_status", "finalized_at",
                       "finalized_unavailable", "finalized_hash", "publication_status", "draft", "source_path",
                       "published_source", "draft_attempt", "draft_write_hash")
WEEKLY_REPORT_FIELDS = ("plan_id", "period_start", "period_end", "timezone")
EDITABLE = {"title", "aliases", "direction", "project_start", "resolution", *STATE_FIELDS}


def validate_resolution(value: object) -> Resolution | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in RESOLUTIONS:
        raise ValueError("Выберите статус закрытия: measured, accepted_by_stakeholder или cancelled.")
    return cast(Resolution, value)


def validate_group_kind(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in GROUP_KINDS:
        raise ValueError("Выберите тип подразделения: company, division, department, team или group.")
    return value


def validate_team_status(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in TEAM_STATUSES:
        raise ValueError("Выберите статус подразделения: active или archived.")
    return value


def validate_person_status(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in PERSON_STATUSES:
        raise ValueError("Выберите статус человека: active или inactive.")
    return value


def _one_line_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.splitlines() == [value] and "\0" not in value


def validate_contacts(value: object) -> str | list[str] | dict[str, str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        if not value.strip():
            return None
        if not _one_line_text(value):
            raise ValueError("Контакт должен быть одной непустой строкой.")
        return value.strip()
    if isinstance(value, list):
        cleaned = []
        for item in value:
            if not _one_line_text(item):
                raise ValueError("Каждый элемент contacts должен быть одной непустой строкой.")
            cleaned.append(item.strip())
        return cleaned or None
    if isinstance(value, dict):
        cleaned_map: dict[str, str] = {}
        for k, v in value.items():
            if not _one_line_text(k) or not _one_line_text(v):
                raise ValueError("Ключи и значения contacts должны быть непустыми строками.")
            cleaned_map[k.strip()] = v.strip()
        return cleaned_map or None
    raise ValueError("Поле contacts должно быть строкой, списком строк или словарём контактов.")
FOLDERS = (
    "Inbox", *KINDS.values(), "People", "Plans", "Tasks", "Reports", "Sources/Originals",
    "Sources/Processed", "Archive", "Settings/Formats", "Settings/Templates",
)
START_PAGES = {
    "Home.md": (
        "# Мой второй мозг\n\n[Первый шаг](Start-Here.md)\n\n"
        "[Направления](Directions/) · [Заметки](Notes/) · [Проекты](Projects/)\n"
    ),
    "Start-Here.md": (
        "# С чего начать\n\n"
        "Выберите постоянную область своей жизни или работы и попросите ИИ "
        "создать направление. Сохраните одно наблюдение своими словами. "
        "Можно добавить другое название, по которому вы его вспомните.\n\n"
        "Откройте новый чат и попросите найти наблюдение со ссылкой на строки "
        "в файле. Следующее направление можно добавить тем же способом.\n"
    ),
}
ENGLISH_START_PAGES = {
    "Home.md": (
        "# My Second Brain\n\n[First steps](Start-Here.md)\n\n"
        "[Areas](Directions/) · [Notes](Notes/) · [Projects](Projects/)\n"
    ),
    "Start-Here.md": (
        "# Getting started\n\nChoose an ongoing area of your life or work and ask your "
        "assistant to create it. Save one observation in your own words. You can add "
        "an alias you might use to find it again.\n\nOpen a new chat in this vault. Ask "
        "about your observation and follow the citation to the line in your Markdown file.\n"
    ),
}
LANGUAGE_FILE = "Settings/interface-language.txt"


def vault_language(root: str | Path) -> str:
    """Unconfigured vaults keep their original Russian first-run experience."""
    try:
        path = inside_vault(Path(root), LANGUAGE_FILE)
        if path.is_file() and path.stat().st_size <= 8 and path.read_bytes().strip() == b"en":
            return "en"
    except (OSError, ValueError):
        pass
    return "ru"


def replace_bytes(path: Path, before: bytes | None, after: bytes) -> None:
    """Atomically publish a new file or replace a known, unchanged version."""
    if before == after:
        return
    with staged_write(path, after) as staged:
        if before is None:
            try:
                link_exclusive(staged, path)
            except FileExistsError as error:
                raise ConflictError("Файл уже создан. Перечитайте его.") from error
            return
        if path.is_symlink() or not path.is_file() or path.read_bytes() != before:
            raise ConflictError("Файл изменился. Перечитайте его.")
        staged.chmod(stat.S_IMODE(path.stat().st_mode))
        os.replace(staged, path)


def comment_json(obj: Any) -> str:
    # Keep one Markdown comment line even when a quote contains Unicode breaks or HTML.
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).translate(_COMMENT_ESCAPES)


def markdown_label(text: str) -> str:
    # Keep imported text on one Markdown line even when a title contains markup.
    return re.sub(r"([\\\[\]*_`])", r"\\\1", escape(" ".join(text.splitlines()), quote=False))


def markdown_link(label: str, path: str | Path, base: str | Path) -> str:
    relative = Path(os.path.relpath(path, start=base)).as_posix()
    return f"[{markdown_label(label)}]({quote(relative)})"


def id_marker(entity: str, identifier: str) -> str:
    return f"<!-- {entity}-id: {quote(identifier, safe='')} -->"


def initialize(root: str | Path, language: str | None = None) -> Path:
    if language not in (None, "en", "ru"):
        raise ValueError("Choose English (en) or Russian (ru).")
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    for folder in FOLDERS:
        inside_vault(root, folder).mkdir(parents=True, exist_ok=True)
    locale = language or vault_language(root)
    pages = dict(ENGLISH_START_PAGES if locale == "en" else START_PAGES)
    if language is not None:
        pages[LANGUAGE_FILE] = language + "\n"
    for filename, content in pages.items():
        path = inside_vault(root, filename)
        if path.exists():
            if not path.is_file():
                raise ValueError(f"Ожидался файл: {path}")
            continue
        with staged_write(path, content.encode()) as staged:
            with suppress(FileExistsError):
                link_exclusive(staged, path)
    return root


def parse_scalar(value: str) -> str:
    """Read simple YAML strings used for the record's own fields."""
    value = value.strip()
    if value.startswith('"'):
        parsed, pos = json.JSONDecoder().raw_decode(value)
        if not value[pos:].strip() or value[pos:].lstrip().startswith("#"):
            return str(parsed)
        raise ValueError(f"Некорректное строковое поле: {value}")
    if value.startswith("'"):
        match = re.fullmatch(r"'((?:[^']|'')*)'(?:\s+#.*)?", value)
        if not match:
            raise ValueError(f"Некорректное строковое поле: {value}")
        return match[1].replace("''", "'")
    return re.split(r"\s+#", value, maxsplit=1)[0].strip()


def parse_aliases(value: str) -> list[str]:
    """Accept a flat YAML flow sequence of strings; block lists are read below."""
    if (not value.strip() or value.lstrip().startswith("#")
            or re.fullmatch(r"\s*(?:null|~)(?:\s+#.*)?\s*", value, re.I)):
        return []
    sequence = re.fullmatch(r"\s*\[(.*)\]\s*(?:#.*)?", value)
    if not sequence:
        raise ValueError(f"Ожидался список aliases: {value}")
    items = sequence[1].strip()
    aliases = []
    while items:
        item = re.match(r'''("(?:\\.|[^"\\])*"|'(?:''|[^'])*'|[^,'"[\]]+)\s*(,|$)''', items)
        if not item:
            raise ValueError(f"Некорректный алиас: {items}")
        aliases.append(parse_scalar(item[1]))
        items = items[item.end():].lstrip()
    return aliases


def _parse_contacts_inline(value: str) -> str | list[str] | dict[str, str] | None:
    """Parse an inline YAML contacts field: scalar string, flow list, flow dict, or empty."""
    stripped = value.strip()
    if (not stripped or stripped.startswith("#")
            or re.fullmatch(r"(?:null|~)(?:\s+#.*)?", stripped, re.I)):
        return None
    if stripped.startswith("["):
        return parse_aliases(value) or None
    if stripped.startswith("{"):
        text = re.sub(r"\s+#[^\"']*$", "", stripped)
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return validate_contacts(parsed)
        except ValueError:
            pass
        inner = re.fullmatch(r"\{(.*)\}", text)
        if not inner:
            raise ValueError(f"Некорректный словарь contacts: {value}")
        body = inner[1].strip()
        if not body:
            return None
        mapping = {}
        while body:
            pair = re.match(
                r'''("(?:\\.|[^"\\])*"|'(?:''|[^'])*'|[^:,{}\s]+)\s*:\s*("(?:\\.|[^"\\])*"|'(?:''|[^'])*'|[^,{}]+?)\s*(,|$)''',
                body,
            )
            if not pair:
                raise ValueError(f"Некорректный словарь contacts: {value}")
            mapping[parse_scalar(pair[1])] = parse_scalar(pair[2])
            body = body[pair.end():].lstrip()
        return validate_contacts(mapping)
    scalar = parse_scalar(value)
    return validate_contacts(scalar)


def record_content(data: bytes, body: bytes) -> dict[str, str]:
    return {"body": body.decode("utf-8"), "revision": hashlib.sha256(data).hexdigest()}


def frontmatter_start(first: bytes) -> bool:
    return first.removeprefix(BOM_UTF8).rstrip(b"\r\n") == b"---"


def header_newline(header: bytes) -> str:
    return "\r\n" if header.startswith((b"---\r\n", BOM_UTF8 + b"---\r\n")) else "\n"


def schema_version_error(value: object) -> str:
    version = " " + value if isinstance(value, str) and re.fullmatch(r"[0-9]{1,8}", value) else ""
    return f"Неподдерживаемая версия схемы{version}. Поддерживается schema_version 1."


def parse_record(path: str | Path, data: bytes, *, kinds: Collection[str] = KINDS, optional_scalars: Sequence[str] = ()) -> tuple[Record, bytes]:
    lines = data.splitlines(keepends=True)
    if not lines or not frontmatter_start(lines[0]):
        raise UnmanagedMarkdown(path)
    end = next((i for i in range(1, len(lines))
                if lines[i].rstrip(b"\r\n") in (b"---", b"...")), None)
    header_lines = lines[1:end]
    if not any(line.startswith(b"id:") for line in header_lines):
        raise UnmanagedMarkdown(path)
    types = [parse_scalar(line[5:].decode("utf-8")) for line in header_lines if line.startswith(b"type:")]
    if not any(kind in kinds for kind in types):
        raise UnmanagedMarkdown(path)
    if end is None:
        raise ValueError(f"Не закрыта YAML-шапка: {path}")
    if "project" in types:
        optional_scalars = (*optional_scalars, *PROJECT_EVIDENCE_FIELDS)
    if "person" in types:
        optional_scalars = (*optional_scalars, *PERSON_OPTIONAL_SCALARS, "contacts")
    if "team" in types:
        optional_scalars = (*optional_scalars, *TEAM_OPTIONAL_SCALARS)
    fields: dict[str, Any] = {}
    field_lines: dict[str, int] = {}
    key: str | None = None
    contacts_block = False
    for number, raw in enumerate(header_lines, 2):
        line = raw.decode("utf-8").rstrip("\r\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if key == "aliases" and re.match(r"^\s*-\s+", line):
            fields[key].append(parse_scalar(line.lstrip()[1:]))
            continue
        if key == "contacts" and contacts_block and line[0].isspace():
            if re.match(r"^\s*-\s+", line):
                item = parse_scalar(line.lstrip()[1:])
                cur = fields.get("contacts")
                if cur is None:
                    fields["contacts"] = [item]
                elif isinstance(cur, list):
                    cur.append(item)
                else:
                    raise ValueError(f"Некорректный формат contacts: {path}")
            else:
                sk, sep_c, sv = line.strip().partition(":")
                if not sep_c:
                    raise ValueError(f"Некорректный формат contacts: {path}")
                cur = fields.get("contacts")
                if cur is None:
                    fields["contacts"] = {parse_scalar(sk): parse_scalar(sv)}
                elif isinstance(cur, dict):
                    cur[parse_scalar(sk)] = parse_scalar(sv)
                else:
                    raise ValueError(f"Некорректный формат contacts: {path}")
            continue
        if line[0].isspace():
            continue
        contacts_block = False
        key, sep, value = line.partition(":")
        if not sep or key not in {"id", "type", "schema_version", "creation_hash", *EDITABLE, *optional_scalars}:
            continue
        if key == "project_start" and "project" not in types:
            continue
        if key == "resolution" and "project" not in types and "resolution" not in optional_scalars:
            continue
        if key in field_lines:
            raise ValueError(f"Повтор поля {key}: {path}")
        field_lines[key] = number
        if key == "aliases":
            fields[key] = parse_aliases(value)
        elif key == "contacts":
            stripped_val = value.strip()
            if not stripped_val or stripped_val.startswith("#"):
                contacts_block = True
            else:
                parsed_contacts = _parse_contacts_inline(value)
                if parsed_contacts is not None:
                    fields[key] = parsed_contacts
        elif key in (*STATE_FIELDS, "direction", "project_start", "resolution", *optional_scalars):
            # These optional fields were user-owned in older records. Keep complex
            # YAML values opaque; only show actual one-line scalars in the overview.
            value = value.strip()
            if value and not value.startswith(("#", "|", ">", "[", "{", "!", "*", "&")):
                scalar = parse_scalar(value)
                if isinstance(scalar, str) and (value[0] in "'\"" or scalar.lower() not in ("null", "~")):
                    fields[key] = scalar
        else:
            fields[key] = parse_scalar(value)
    if fields.get("type") not in kinds or not fields.get("id"):
        raise UnmanagedMarkdown(path)
    if fields.get("schema_version") != "1":
        raise UnsupportedSchema(f"{schema_version_error(fields.get('schema_version'))} Файл: {path}")
    if not fields.get("title"):
        raise ValueError(f"Пустое название записи: {path}")
    if "contacts" in fields:
        validated = validate_contacts(fields["contacts"])
        if validated is None:
            fields.pop("contacts", None)
        else:
            fields["contacts"] = validated
    fields["schema_version"] = 1
    fields.setdefault("aliases", [])
    fields.setdefault("direction", None)
    fields.update(
        field_lines=field_lines,
        body_start=end + 2,
        _path=str(path),
        **record_content(data, b"".join(lines[end + 1:])),
    )
    return cast(Record, fields), b"".join(lines[:end + 1])


def read_record(path: str | Path, *, include_raw: bool = False) -> Record:
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Ожидался обычный файл: {path}")
    data = path.read_bytes()
    record, _ = parse_record(path, data)
    if include_raw:
        record["raw"] = data.decode("utf-8")
    return record


def read_header(path: Path) -> bytes:
    """Read the complete frontmatter without loading the Markdown body."""
    with path.open("rb") as stream:
        return read_header_from(stream)


def read_header_from(stream: BinaryIO) -> bytes:
    first = stream.readline()
    if not frontmatter_start(first):
        return b""
    header = [first]
    for line in stream:
        header.append(line)
        if line.rstrip(b"\r\n") in (b"---", b"..."):
            break
    return b"".join(header)


def iter_markdown_paths(root: str | Path, *, folders: Iterable[str] | None = None) -> Iterator[Path]:
    root = Path(root).resolve()
    for folder in KINDS.values() if folders is None else folders:
        start = inside_vault(root, folder)
        if not start.is_dir():
            continue
        for current, directories, files in os.walk(start):
            directories[:] = sorted(d for d in directories if not (Path(current) / d).is_symlink())
            for name in sorted(files):
                path = Path(current) / name
                if path.suffix.lower() != ".md" or path.is_symlink() or not path.is_file():
                    continue
                yield path


def iter_records(root: str | Path, *, direction_ids: Iterable[str] | None = None, on_error: Callable[[Path, Exception], object] | None = None) -> Iterator[tuple[Path, Record]]:
    """When scoped, load bodies only for records belonging to the requested directions."""
    allowed = frozenset(direction_ids) if direction_ids is not None else None
    for path in iter_markdown_paths(root):
        if allowed is not None:
            header = read_header(path)
            field = b"id:" if header_has(header, b"type:", "direction") else b"direction:"
            if not header_matches(header, field, allowed):
                continue
        try:
            record = read_record(path)
        except UnmanagedMarkdown:
            continue
        except (OSError, ValueError) as error:
            if on_error is None:
                raise
            on_error(path, error)
            continue
        if allowed is None or (record["id"] if record["type"] == "direction" else record["direction"]) in allowed:
            yield path, record


def header_has(header: bytes, field: bytes, value: str) -> bool:
    return header_matches(header, field, (value,))


def header_matches(header: bytes, field: bytes, values: Collection[str]) -> bool:
    for line in header.splitlines():
        if line.startswith(field):
            try:
                if parse_scalar(line[len(field):].decode("utf-8")) in values:
                    return True
            except ValueError:
                continue
    return False


def partition_records(records: Iterable[tuple[Path, Record]], key: Callable[[Record], Any]) -> tuple[Iterable[tuple[Path, Record]], dict[Any, list[Path]]]:
    """Keep unique cards and retain all paths for every ambiguous lookup key."""
    unique: dict[Any, tuple[Path, Record]] = {}
    conflicts: dict[Any, list[Path]] = {}
    for path, record in records:
        identity = key(record)
        if identity in conflicts:
            conflicts[identity].append(path)
        elif identity in unique:
            other, _ = unique.pop(identity)
            conflicts[identity] = [other, path]
        else:
            unique[identity] = path, record
    return unique.values(), conflicts


def duplicate_message(paths: Sequence[str | Path]) -> str:
    shown = ", ".join(map(str, paths[:3]))
    remainder = f" (ещё {len(paths) - 3})" if len(paths) > 3 else ""
    return f"Один ID найден в нескольких файлах: {shown}{remainder}. Сверьте ID карточек."


def record_headers(root: str | Path, kinds: Collection[str], identifiers: Collection[str] | None = None, *, skip_invalid: bool = False) -> Iterator[Record]:
    """Read metadata by type and ID, also after moves between managed folders."""
    if identifiers is not None and not identifiers:
        return
    seen = set()
    for path in iter_markdown_paths(root):
        header = read_header(path)
        if not header_matches(header, b"type:", kinds):
            continue
        if identifiers is not None and not header_matches(header, b"id:", identifiers):
            continue
        try:
            record, _ = parse_record(path, header, kinds=kinds)
        except UnmanagedMarkdown:
            continue
        except ValueError:
            if skip_invalid:
                continue
            raise
        if record["id"] in seen:
            raise ValueError(f"Один ID найден в нескольких карточках: {record['id']}")
        seen.add(record["id"])
        record["path"] = path.relative_to(root).as_posix()
        yield record


def direction_headers(root: str | Path) -> Iterator[Record]:
    return record_headers(root, ("direction",))


def find_record(root: str | Path, record_id: str) -> Path:
    root = Path(root).resolve()
    matches = []
    for path in iter_markdown_paths(root):
        if not header_has(read_header(path), b"id:", record_id):
            continue
        try:
            record = read_record(path)
        except UnmanagedMarkdown:
            continue
        if record["id"] == record_id:
            matches.append(path)
    if not matches:
        raise FileNotFoundError(f"Запись не найдена: {record_id}")
    if len(matches) != 1:
        raise ConflictError(duplicate_message([p.relative_to(root) for p in matches]))
    return matches[0]


def safe_filename(title: str) -> str:
    # Keep user-facing titles intact in YAML, including punctuation unsafe in filenames.
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", title).strip(" .")
    safe = safe.encode("utf-8")[:166].decode("utf-8", errors="ignore").rstrip(" .") or "Record"
    if re.match(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", safe, re.I):
        safe = "_" + safe
    return safe


def validate_fields(values: Mapping[str, Any]) -> None:
    if "title" in values and not (isinstance(values["title"], str) and values["title"].strip()):
        raise ValueError("Укажите непустое название записи.")
    if "body" in values and not isinstance(values["body"], str):
        raise ValueError("Текст записи должен быть строкой.")
    if "aliases" in values:
        aliases = values["aliases"]
        if not isinstance(aliases, list) or not all(isinstance(a, str) and a.strip() for a in aliases):
            raise ValueError("Алиасы должны быть списком непустых строк.")
    for key in ("direction", "project_start", *STATE_FIELDS):
        value = values.get(key)
        if value is not None and not (isinstance(value, str) and value.strip() and value.splitlines() == [value]):
            raise ValueError(f"Поле {key} должно содержать одну непустую строку.")
    if "resolution" in values:
        validate_resolution(values["resolution"])


def iso_date(value: object) -> date | None:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    return None


def validate_project_dates(kind: str, record: Mapping[str, Any], changes: Mapping[str, Any]) -> None:
    if kind != "project":
        if "project_start" in changes:
            raise ValueError("Согласованное начало указывается только в карточке проекта.")
        return
    if not any(k in changes and changes[k] != record.get(k) for k in ("project_start", "due")):
        return
    start = iso_date(changes.get("project_start", record.get("project_start")))
    due = iso_date(changes.get("due", record.get("due")))
    if changes.get("project_start") is not None and changes["project_start"] != record.get("project_start") and start is None:
        raise ValueError("Согласованное начало проекта должно быть календарной датой ГГГГ-ММ-ДД.")
    if start and due and start > due:
        raise ValueError("Согласованное начало проекта позже его срока.")


def check_direction(root: str | Path, kind: str, direction: str | None) -> None:
    if direction is not None:
        if kind == "direction" or read_record(find_record(root, direction))["type"] != "direction":
            raise ValueError("Связь должна указывать на направление для заметки или проекта.")


def create(root: str | Path, kind: str, title: str, body: str = "", aliases: list[str] | None = None, direction: str | None = None,
           *, status: str | None = None, due: str | None = None, next_step: str | None = None, project_start: str | None = None, request_id: str | None = None) -> Path:
    root = Path(root).resolve()
    if not isinstance(kind, str) or kind not in KINDS:
        raise ValueError("Укажите тип записи.")
    fields: dict[str, Any] = {"type": kind, "schema_version": 1, "title": title, "aliases": [] if aliases is None else aliases}
    optional = {"direction": direction, "status": status, "due": due, "next_step": next_step,
                "project_start": project_start}
    fields.update({key: value for key, value in optional.items() if value is not None})
    validate_fields({**fields, "body": body})
    validate_project_dates(kind, {}, fields)
    if request_id is None:
        fields["id"] = str(uuid.uuid4())
        with write_lock(root):
            return publish_record(root, fields, body)
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
        raise ValueError("Некорректный идентификатор запроса.")

    # A retry locates the original file by ID even after a rename or an edit.
    # Both the initial request fingerprint and its data are published in one link.
    fields["id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, "second-brain/create/" + request_id))
    fields["creation_hash"] = hashlib.sha256(json.dumps([fields, body], sort_keys=True).encode()).hexdigest()
    with write_lock(root):
        try:
            previous = find_record(root, fields["id"])
        except FileNotFoundError:
            return publish_record(root, fields, body)
        if read_record(previous).get("creation_hash") != fields["creation_hash"]:
            raise ConflictError("Идентификатор запроса уже использован с другими данными.")
        return previous


def prepare_record_bytes(root: str | Path, fields: Mapping[str, Any], body: str, *, kinds: Mapping[str, str] = KINDS) -> tuple[Path, bytes]:
    kind = fields["type"]
    check_direction(root, kind, fields.get("direction"))
    header = "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in fields.items())
    data = ("---\n" + header + "---\n" + body).encode("utf-8")
    stem = safe_filename(fields["title"])
    path = inside_vault(root, Path(kinds[kind]) / f"{stem}.md")
    if path.exists():
        path = path.with_name(f"{stem} ({fields['id']}).md")
    return path, data


def publish_record(root: str | Path, fields: Mapping[str, Any], body: str, *, kinds: Mapping[str, str] = KINDS) -> Path:
    kind = fields["type"]
    check_direction(root, kind, fields.get("direction"))
    header = "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in fields.items())
    data = ("---\n" + header + "---\n" + body).encode("utf-8")
    stem = safe_filename(fields["title"])
    path = inside_vault(root, Path(kinds[kind]) / f"{stem}.md")
    with staged_write(path, data) as staged:
        try:
            link_exclusive(staged, path)
        except FileExistsError:
            path = path.with_name(f"{stem} ({fields['id']}).md")
            link_exclusive(staged, path)
    return path


PENDING_JOURNAL = ".second-brain-forecast-pending.json"
_TX_CARD_ROOTS = frozenset(("Directions", "Projects", "Notes", "Tasks", "Plans", "People", "Reports", "Archive"))


def tx_journal(root: str | Path) -> Path:
    return inside_vault(root, PENDING_JOURNAL)


def tx_allowed_path(rel: Path) -> bool:
    if rel.is_absolute() or ".." in rel.parts or not rel.parts or any(part.startswith(".") for part in rel.parts):
        return False
    if rel.parts[:2] in (("Settings", "State"), ("Archive", "State")) and rel.suffix.lower() == ".json":
        return True
    if rel.suffix.lower() != ".md":
        return False
    if rel.parts[0] in _TX_CARD_ROOTS or rel.parts[0] == "Settings" or rel.as_posix() == "Home.md":
        return True
    if rel.parts[:2] in (("Archive", "Tasks"), ("Archive", "ProjectHistory"), ("Archive", "DirectionHistory")):
        return True
    return rel.parts[:2] == ("Sources", "Processed")


def tx_read_journal(root: str | Path) -> tuple[dict[Path, tuple[bytes | None, str | None]], dict[Path, Path]]:
    journal = tx_journal(root)
    if not journal.exists():
        return {}, {}
    try:
        entries = json.loads(journal.read_bytes())
        versions: dict[Path, tuple[bytes | None, str | None]] = {}
        paired: dict[Path, Path] = {}
        if not isinstance(entries, list) or not entries:
            raise ValueError
        for entry in entries:
            rel = Path(entry["path"])
            after_hash = entry["afterHash"]
            if not tx_allowed_path(rel):
                raise ValueError
            if after_hash is not None and not (isinstance(after_hash, str) and re.fullmatch("[0-9a-f]{64}", after_hash)):
                raise ValueError
            path = inside_vault(root, rel)
            if path in versions:
                raise ValueError
            raw_before = entry["before"]
            if raw_before is None:
                if after_hash is None:
                    raise ValueError
                before_bytes = None
            elif isinstance(raw_before, str):
                before_bytes = raw_before.encode("utf-8")
            else:
                raise ValueError
            versions[path] = (before_bytes, after_hash)
            raw_paired = entry.get("pairedPath")
            if raw_paired is not None:
                if not isinstance(raw_paired, str) or rel.parts[:2] != ("Settings", "State"):
                    raise ValueError
                p_rel = Path(raw_paired)
                if not tx_allowed_path(p_rel) or p_rel.parts[:2] == ("Settings", "State"):
                    raise ValueError
                paired[path] = inside_vault(root, p_rel)
        if any(target not in versions for target in paired.values()):
            raise ValueError
        return versions, paired
    except (TypeError, KeyError, AttributeError, ValueError) as error:
        raise ConflictError(f"Повреждён журнал незавершённого сценария {journal.name}.") from error


def previous_versions(root: str | Path) -> dict[Path, tuple[bytes | None, str | None]]:
    return tx_read_journal(root)[0]


def recover_transaction(root: str | Path) -> None:
    """Restore only our published bytes. Leave an external editor's version intact."""
    versions, paired = tx_read_journal(root)
    if not versions:
        return
    external = []
    external_paths = set()

    def _restore_one(path: Path, before: bytes | None, after_hash: str | None) -> None:
        if before is None:
            if not path.exists():
                return
            if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == after_hash:
                path.unlink()
                return
            external.append(path.name)
            external_paths.add(path)
            return
        if after_hash is None:
            # Transaction deleted this file; restore it unless someone replaced it.
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                replace_bytes(path, None, before)
                return
            if path.is_file() and path.read_bytes() == before:
                return
            external.append(path.name)
            external_paths.add(path)
            return
        if path.is_file():
            current = path.read_bytes()
            if current == before:
                return
            if hashlib.sha256(current).hexdigest() == after_hash:
                replace_bytes(path, current, before)
                return
        external.append(path.name)
        external_paths.add(path)

    for path, (before, after_hash) in versions.items():
        if path not in paired:
            _restore_one(path, before, after_hash)
    for path, (before, after_hash) in versions.items():
        if path in paired:
            # If the paired Markdown card kept our new version plus an owner's external edit,
            # keep its matching structured state on the same generation too.
            if paired[path] in external_paths:
                continue
            _restore_one(path, before, after_hash)
    tx_journal(root).unlink()
    if external:
        raise ConflictError("При отмене сценария сохранены внешние правки: " + ", ".join(external))


def publish_transaction(root: str | Path, changes: Sequence[tuple[Any, ...]]) -> None:
    """Caller holds the exclusive lock and has verified the full scenario."""
    if not changes:
        return
    journal = tx_journal(root)
    entries = []
    normalized = []
    for item in changes:
        if len(item) == 4:
            path, before, after, paired_path = item
        else:
            path, before, after = item
            paired_path = None
        rel = path.relative_to(root)
        if not tx_allowed_path(rel):
            raise ValueError(f"Недопустимый путь для транзакционной записи: {rel.as_posix()}")
        if before is None and after is None:
            continue
        entry = {
            "path": rel.as_posix(),
            "before": None if before is None else before.decode("utf-8"),
            "afterHash": None if after is None else hashlib.sha256(after).hexdigest(),
        }
        if paired_path is not None:
            entry["pairedPath"] = paired_path.relative_to(root).as_posix()
        entries.append(entry)
        normalized.append((path, before, after))
    if not entries:
        return
    replace_bytes(journal, None, json.dumps(entries, ensure_ascii=False).encode())
    try:
        for path, before, after in normalized:
            if after is None:
                if path.is_symlink() or not path.is_file() or path.read_bytes() != before:
                    raise ConflictError("Файл изменился. Перечитайте его.")
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                replace_bytes(path, before, after)
        journal.unlink()
    except BaseException:
        recover_transaction(root)
        raise


@contextmanager
def write_lock(root: str | Path) -> Iterator[None]:
    with vault_lock(root, write=True):
        recover_transaction(root)
        yield


_QUOTES_OR_COMMENT = re.compile(rb'''"(?:\\.|[^"\\])*"|'(?:''|[^'])*'|(?:^|\s)(#.*)$''')


def editable_scalar(record: Mapping[str, Any], header: bytes, field: str) -> Any:
    """Read an optional scalar for editing, refusing opaque YAML owned by the user."""
    value = record.get(field)
    number = record["field_lines"].get(field)
    if number is None:
        return value
    lines = header.decode().splitlines()
    raw = lines[number - 1].partition(":")[2].strip()
    if value is None and raw and not raw.startswith("#") and not re.fullmatch(r"(?:null|~)(?:\s+#.*)?", raw, re.I):
        raise ValueError(f"Для изменения сложного поля {field} откройте Markdown.")
    following = next((line for line in lines[number:] if line.strip() and not line.lstrip().startswith("#")), "")
    if following.startswith((" ", "\t", "- ")) or following == "-":
        raise ValueError(f"Для изменения многострочного поля {field} откройте Markdown.")
    return value


def extract_comment(value: bytes) -> bytes:
    for match in _QUOTES_OR_COMMENT.finditer(value.rstrip(b"\r\n")):
        if match[1]:
            return match[1]
    return b""


def patch_header(header: bytes, record: Mapping[str, Any], changes: Mapping[str, Any]) -> bytes:
    """Rewrite only requested fields; leave order, unknown YAML and comments intact."""
    if not changes:
        return header
    lines = header.splitlines(keepends=True)
    newline = b"\r\n" if lines[0].endswith(b"\r\n") else b"\n"
    output = [lines[0]]
    pending = dict(changes)
    by_line = {n: k for k, n in record["field_lines"].items()}
    active = None

    def write_field(key: str, comment: bytes = b"") -> None:
        value = pending.pop(key)
        if value is not None:
            line = f"{key}: {json.dumps(value, ensure_ascii=False)}".encode()
            output.append(line + (b"  " + comment if comment else b"") + newline)
        elif comment:
            output.append(comment + newline)

    for number, raw in enumerate(lines[1:-1], 2):
        key = by_line.get(number)
        if key is not None and key in changes:
            active = key
            write_field(key, extract_comment(raw.partition(b":")[2]))
        elif not raw.strip() or raw.lstrip().startswith(b"#"):
            output.append(raw)
        elif active == "aliases" and re.match(rb"^\s*-\s", raw):
            comment = extract_comment(raw)
            if comment:
                output.append(comment + newline)
        elif active == "contacts" and raw[:1].isspace():
            comment = extract_comment(raw)
            if comment:
                output.append(comment + newline)
        elif active and raw[:1].isspace():
            raise ValueError(f"Для изменения многострочного поля {active} откройте Markdown.")
        else:
            active = None
            output.append(raw)
    for key in list(pending):
        write_field(key)
    return b"".join([*output, lines[-1]])


def markdown_newline(body: str, header: bytes) -> str:
    """Use the note's existing line ending when a text editor normalized its input."""
    first = re.search(r"\r\n|\n|\r", body)
    return first[0] if first else header_newline(header)


def edit(root: str | Path, record_id: str, revision: str, changes: Mapping[str, Any], *, preserve_newlines: bool = False, with_content: bool = False) -> Path | tuple[Path, bytes]:
    """Return the edited path, optionally with the exact bytes committed by this operation."""
    root = Path(root).resolve()
    if changes.keys() - (EDITABLE | {"body"}):
        raise ValueError("В изменении есть неподдерживаемые поля.")
    validate_fields(changes)
    with write_lock(root):
        path = find_record(root, record_id)
        data = path.read_bytes()
        record, header = parse_record(path, data)
        if record["id"] != record_id or record["revision"] != revision:
            raise ConflictError(f"Файл изменился. Перечитайте запись: {path}")
        for key in changes.keys() & {"direction", "project_start", "resolution", *STATE_FIELDS}:
            editable_scalar(record, header, key)
        if "resolution" in changes and record["type"] != "project":
            raise ValueError("Статус закрытия resolution в этой операции задаётся только для проекта.")
        validate_project_dates(record["type"], record, changes)
        if "direction" in changes and changes["direction"] != record["direction"]:
            check_direction(root, record["type"], changes["direction"])
        metadata = {key: value for key, value in changes.items()
                    if key != "body" and value != record.get(key)}
        body = changes.get("body", record["body"])
        if preserve_newlines and "body" in changes:
            # Browsers normalize a textarea's line endings even when the owner
            # only touched a title or added a single line to a Windows note.
            normalized = record["body"].replace("\r\n", "\n").replace("\r", "\n")
            if body == normalized:
                body = record["body"]
            elif "\r" not in body:
                body = body.replace("\n", markdown_newline(record["body"], header))
        if not metadata and body == record["body"]:
            return (path, data) if with_content else path
        header = patch_header(header, record, metadata)
        if body and not header.endswith((b"\r", b"\n")):
            header += b"\n"
        updated = header + body.encode("utf-8")
        with staged_write(path, updated) as staged:
            staged.chmod(stat.S_IMODE(path.stat().st_mode))
            if path.is_symlink() or path.read_bytes() != data:
                raise ConflictError(f"Файл изменился. Перечитайте запись: {path}")
            os.replace(staged, path)
    return (path, updated) if with_content else path


def update(root: str | Path, record_id: str, body: str, revision: str) -> Path:
    return cast(Path, edit(root, record_id, revision, {"body": body}))

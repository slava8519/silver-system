"""File-backed records for a Second Brain vault."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import uuid
from contextlib import contextmanager, suppress
from datetime import date
from html import escape
from pathlib import Path
from typing import Any, Callable, Collection, Iterable, Iterator, Mapping, Sequence, cast
from urllib.parse import quote

from . import fs_ops
from .fs_ops import (BOM_UTF8 as BOM_UTF8, HELD_LOCKS, LINK_FALLBACK_ERRNOS, ConflictError as ConflictError,
    UnmanagedMarkdown as UnmanagedMarkdown, UnsupportedSchema as UnsupportedSchema, inside_vault as inside_vault,
    link_exclusive as link_exclusive, staged_write as staged_write, vault_lock as vault_lock,
    PENDING_JOURNAL as PENDING_JOURNAL, tx_journal as tx_journal, tx_allowed_path as tx_allowed_path,
    tx_read_journal as tx_read_journal, previous_versions as previous_versions, replace_bytes as replace_bytes,
    safe_filename as safe_filename, frontmatter_start as frontmatter_start, header_newline as header_newline,
    read_header as read_header, read_header_from as read_header_from, read_version as read_version,
    visible_paths as visible_paths, visible_version as visible_version, PreviousVersions as PreviousVersions,
    extract_comment as extract_comment, patch_header as patch_header, markdown_newline as markdown_newline,
    is_personalization_path as is_personalization_path)
from .types import (Record as Record, Resolution, RESOLUTIONS, GROUP_KINDS as GROUP_KINDS, PERSON_STATUSES as PERSON_STATUSES,
    TEAM_STATUSES as TEAM_STATUSES, validate_resolution as validate_resolution, validate_group_kind as validate_group_kind,
    validate_team_status as validate_team_status, validate_person_status as validate_person_status,
    validate_contacts as validate_contacts)

KINDS = {"direction": "Directions", "note": "Notes", "project": "Projects"}
STATE_FIELDS = ("status", "due", "next_step")
PERSON_OPTIONAL_SCALARS = ("role", "focus", "external_id")
TEAM_OPTIONAL_SCALARS = ("group_kind", "external_id")
_COMMENT_ESCAPES = {ord(c): f"\\u{ord(c):04x}" for c in "<>\u0085\u2028\u2029"}
PROJECT_EVIDENCE_FIELDS = (*STATE_FIELDS, "owner")
REPORT_ISSUE_FIELDS = ("template_id", "template_version", "template_revision", "series_id", "period_start",
                       "period_end", "created_at", "as_of", "release_date", "editorial_status", "finalized_at",
                       "finalized_unavailable", "finalized_hash", "publication_status", "draft", "source_path",
                       "published_source", "draft_attempt", "draft_write_hash", "evidence_hash")
WEEKLY_REPORT_FIELDS = ("plan_id", "period_start", "period_end", "timezone")
EDITABLE = {"title", "aliases", "direction", "project_start", "resolution", *STATE_FIELDS}


FOLDERS = (
    "Inbox", *KINDS.values(), "People", "Plans", "Tasks", "Reports", "Sources/Originals",
    "Sources/Processed", "Archive", "Settings/Formats", "Settings/Templates",
)
START_PAGES = {
    "Home.md": ("# Мой второй мозг\n\n[Первый шаг](Start-Here.md)\n\n"
                "[Направления](Directions/) · [Заметки](Notes/) · [Проекты](Projects/)\n"),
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
    "Home.md": ("# My Second Brain\n\n[First steps](Start-Here.md)\n\n"
                "[Areas](Directions/) · [Notes](Notes/) · [Projects](Projects/)\n"),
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


def iter_markdown_paths(root: str | Path, *, folders: Iterable[str] | None = None) -> Iterator[Path]:
    yield from fs_ops.walk_markdown(root, KINDS.values() if folders is None else folders)


def versioned_paths(root: Path, folders: Iterable[str], versions: PreviousVersions) -> Iterator[Path]:
    folders = tuple(folders)
    paths = iter_markdown_paths(root, folders=folders)
    changes = {p: v for p, v in versions.items() if p.suffix.lower() == ".md" and not is_personalization_path(p.relative_to(root))}
    return visible_paths(paths, changes, (root / f for f in folders))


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


class HeaderCatalog:
    """Lazy snapshot of managed headers for one read operation under the vault lock."""

    def __init__(self) -> None:
        self.roots: dict[Path, list[tuple[Path, bytes]]] = {}

    def rows(self, root: str | Path) -> list[tuple[Path, bytes]]:
        base = Path(root).resolve()
        if base not in self.roots:
            self.roots[base] = [(p, read_header(p)) for p in iter_markdown_paths(base)]
        return self.roots[base]


def _headers(root: str | Path, catalog: HeaderCatalog | None) -> Iterable[tuple[Path, bytes]]:
    return catalog.rows(root) if catalog else ((p, read_header(p)) for p in iter_markdown_paths(root))


def record_headers(root: str | Path, kinds: Collection[str], identifiers: Collection[str] | None = None, *, skip_invalid: bool = False, catalog: HeaderCatalog | None = None) -> Iterator[Record]:
    """Read metadata by type and ID, also after moves between managed folders."""
    if identifiers is not None and not identifiers:
        return
    seen = set()
    for path, header in _headers(root, catalog):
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


def find_record(root: str | Path, record_id: str, *, catalog: HeaderCatalog | None = None) -> Path:
    root = Path(root).resolve()
    matches = []
    for path, header in _headers(root, catalog):
        if not header_has(header, b"id:", record_id):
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


def publish_transaction(root: str | Path, changes: Sequence[tuple[Any, ...]], *, case_name: str | None = None) -> None:
    fs_ops.publish_files(root, changes, replace_bytes, case_name=case_name)


def recover_transaction(root: str | Path) -> None:
    fs_ops.recover_files(root, replace_bytes)


@contextmanager
def write_lock(root: str | Path) -> Iterator[None]:
    with vault_lock(root, write=True):
        recover_transaction(root)
        yield


def editable_scalar(record: Mapping[str, Any], header: bytes, field: str) -> Any:
    """Read an optional scalar for editing, refusing opaque YAML owned by the user."""
    value = record.get(field)
    number = record["field_lines"].get(field)
    if number is None:
        return value
    lines = [line.decode() for line in header.splitlines()]
    raw = lines[number - 1].partition(":")[2].strip()
    if value is None and raw and not raw.startswith("#") and not re.fullmatch(r"(?:null|~)(?:\s+#.*)?", raw, re.I):
        raise ValueError(f"Для изменения сложного поля {field} откройте Markdown.")
    following = next((line for line in lines[number:] if line.strip() and not line.lstrip().startswith("#")), "")
    if following.startswith((" ", "\t", "- ")) or following == "-":
        raise ValueError(f"Для изменения многострочного поля {field} откройте Markdown.")
    return value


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

"""Immutable format versions, report series calendars and shared input contracts."""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from typing import Any, Iterable, Mapping, Sequence
import uuid

from ..core import brief, storage
from ..core.types import Record
from .report_defaults import BUILTIN_TEMPLATES, BUILTIN_TEMPLATES_EN

Row = Mapping[str, Any]
Result = dict[str, Any]
Sources = list[Result]

TEMPLATES = "Settings/Templates/Reports"
SERIES = "Settings/Formats/ReportSeries"
_CADENCE_DAYS = {"daily": 1, "weekly": 7, "biweekly": 14}
_CADENCE_MONTHS = {"monthly": 1, "quarterly": 3, "yearly": 12}
TEMPLATE_FIELDS = ("version", "audience", "guidance", "parent_revision")
ISSUE_FIELDS = storage.REPORT_ISSUE_FIELDS
_SCHEDULE_FIELDS = ("template_id", "cadence", "period_start")
SERIES_FIELDS = (*_SCHEDULE_FIELDS, "collection")
WEEKLY_COLLECTION = "WeeklyReviews"


def checked_text(value: object, name: str, maximum: int, *, line: bool = False, required: bool = True) -> str:
    if not isinstance(value, str) or len(value) > maximum or (required and not value.strip()):
        raise ValueError(f"Проверьте поле «{name}» (до {maximum} символов).")
    if "\x00" in value or (line and value.splitlines() != [value] and value):
        raise ValueError(f"Поле «{name}» должно содержать обычный текст" + (" в одну строку." if line else "."))
    return value.strip() if line else value.strip("\r\n")


def checked_id(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}", value):
        raise ValueError("Проверьте идентификатор.")
    return value


def version_number(value: object) -> int:
    if type(value) is int and 1 <= value <= 999999999:
        return value
    if isinstance(value, str) and re.fullmatch("[1-9][0-9]{0,8}", value):
        return int(value)
    raise ValueError("Номер версии должен быть положительным целым числом.")


def request_identity(kind: str, token: str | None) -> str:
    if token is None:
        return str(uuid.uuid4())
    token = checked_text(token, "Идентификатор запроса", 128, line=True)
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/{kind}/{token}"))


def content_hash(value: object) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def record_bytes(fields: Row, body: str) -> bytes:
    header = "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in fields.items() if v is not None)
    return ("---\n" + header + "---\n" + body).encode()


def page_of(items: Iterable[Row], limit: int, offset: int) -> Result:
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы от 1 до 100 и неотрицательное смещение.")
    page = brief.page(items, limit, offset)
    return {**page, "limit": limit, "offset": offset, "nextOffset": offset + limit if page["truncated"] else None}


def _template_bytes(identifier: str, version: int, values: Row, parent: str | None = None,
                    creation_hash: str | None = None) -> bytes:
    fields = {"type": "report_template", "schema_version": 1, "id": identifier, "version": version,
              **{k: values[k] for k in ("title", "audience", "guidance")},
              "parent_revision": parent, "creation_hash": creation_hash}
    return record_bytes(fields, values["body"].rstrip("\r\n") + "\n")


def template_path(root: Path | str, identifier: str, version: object) -> Path:
    return storage.inside_vault(root, Path(TEMPLATES) / checked_id(identifier) / f"v{version_number(version)}.md")


def _template_origin(identifier: str) -> str:
    return "builtin" if identifier in BUILTIN_TEMPLATES else "custom"


def _builtin_bytes(root: Path, identifier: str, language: str | None, revision: str | None) -> bytes:
    language = language or storage.vault_language(root)
    formats, alternate = ((BUILTIN_TEMPLATES_EN, BUILTIN_TEMPLATES) if language == "en"
                          else (BUILTIN_TEMPLATES, BUILTIN_TEMPLATES_EN))
    data = _template_bytes(identifier, 1, formats[identifier])
    # A caller may read in the browser, then save via the CLI in the vault's other language.
    # Honor the bytes the caller actually reviewed. Stored editions always take precedence.
    if revision is not None and sha256(data).hexdigest() != revision:
        other = _template_bytes(identifier, 1, alternate[identifier])
        if sha256(other).hexdigest() == revision:
            return other
    return data


def _parse_template(path: Path, data: bytes, identifier: str, version: int) -> Row:
    rec, _ = storage.parse_record(path, data, kinds=("report_template",), optional_scalars=TEMPLATE_FIELDS)
    if rec["id"] != identifier or version_number(rec.get("version")) != version:
        raise storage.ConflictError(f"Свойства версии не соответствуют файлу: {path.name}.")
    return rec


def template_record(root: Path, identifier: str, version: int, language: str | None = None,
                    revision: str | None = None) -> tuple[Result, Row]:
    path = template_path(root, identifier, version)
    if path.is_file():
        data = path.read_bytes()
        relative = path.relative_to(root).as_posix()
    elif identifier in BUILTIN_TEMPLATES and version == 1:
        data = _builtin_bytes(root, identifier, language, revision)
        relative = None
    else:
        raise FileNotFoundError("Версия шаблона не найдена.")
    rec = _parse_template(path, data, identifier, version)
    return {"id": identifier, "origin": _template_origin(identifier),
            "title": rec["title"], "version": version, "revision": rec["revision"],
            "audience": rec.get("audience", ""), "guidance": rec.get("guidance", ""),
            "body": rec["body"].rstrip("\r\n"), "path": relative}, rec


def _versions(root: Path, identifier: str) -> list[int]:
    directory = template_path(root, identifier, 1).parent
    versions = {1} if identifier in BUILTIN_TEMPLATES else set()
    if directory.is_dir():
        for item in directory.iterdir():
            match = re.fullmatch(r"v([1-9][0-9]{0,8})\.md", item.name)
            if match:
                versions.add(int(match[1]))
    if not versions:
        raise FileNotFoundError("Шаблон не найден.")
    return sorted(versions, reverse=True)


def freeze_builtin(root: Path, template: Row) -> None:
    if template["path"] is None:
        path = template_path(root, template["id"], 1)
        path.parent.mkdir(parents=True, exist_ok=True)
        storage.replace_bytes(path, None, _template_bytes(template["id"], 1, template))


def _template_warning(identifier: str, version: int | None) -> Result:
    path = Path(TEMPLATES) / identifier
    if version is not None:
        path /= f"v{version}.md"
    return {"path": path.as_posix(), "reason": "Не удалось прочитать версию шаблона. Проверьте файл и его свойства."}


def get_template(root: Path | str, id: str, version: int | None = None, *, language: str | None = None) -> Result:
    root = Path(root).resolve()
    with storage.vault_lock(root, write=False):
        versions = _versions(root, id)
        chosen = versions[0] if version is None else version_number(version)
        detail = template_record(root, id, chosen, language)[0]
        history = []
        warnings = []
        for n in versions:
            if n == chosen:
                title = detail["title"]
            else:
                try:
                    path = template_path(root, id, n)
                    if path.is_file():
                        title = _parse_template(path, storage.read_header(path), id, n)["title"]
                    else:
                        title = template_record(root, id, n, language)[0]["title"]
                except (ValueError, OSError):
                    warnings.append(_template_warning(id, n))
                    continue
            history.append({"version": n, "title": title})
        if warnings:
            detail.update(latestVersion=versions[0], warningCount=len(warnings), warnings=warnings[:20])
        return {**detail, "history": history}


def list_templates(root: Path | str, limit: int = 20, offset: int = 0, *, origin: str | None = None,
                   match: str | None = None, language: str | None = None) -> Result:
    root = Path(root).resolve()
    language = language or storage.vault_language(root)
    if origin not in (None, "builtin", "custom"):
        raise ValueError("Выберите происхождение шаблона: builtin или custom.")
    term = checked_text(match, "Поиск шаблона", 180, line=True, required=False).casefold() if match is not None else ""
    with storage.vault_lock(root, write=False):
        folder = storage.inside_vault(root, TEMPLATES)
        ids = dict.fromkeys(BUILTIN_TEMPLATES)
        if folder.is_dir():
            for path in sorted(folder.iterdir()):
                if path.is_dir() and not path.is_symlink() and re.fullmatch(r"[\w-]+", path.name, re.ASCII):
                    if any(re.fullmatch(r"v[1-9][0-9]*\.md", p.name) for p in path.iterdir()):
                        ids[path.name] = None
        rows = []
        warnings = []
        for identifier in ids:
            if origin is not None and _template_origin(identifier) != origin:
                continue
            version = None
            try:
                # Never silently substitute an older edition for an unreadable latest version.
                version = _versions(root, identifier)[0]
                template = template_record(root, identifier, version, language)[0]
            except (ValueError, OSError):
                warnings.append(_template_warning(identifier, version))
                continue
            if term and not any(term in template[k].casefold() for k in ("title", "audience")):
                continue
            rows.append({k: template[k] for k in ("id", "origin", "title", "audience", "version", "revision", "path")})
        page = page_of(rows, limit, offset)
        if warnings:
            page.update(warningCount=len(warnings), warnings=warnings[:limit])
        return page


def save_template(root: Path | str, *, title: str, audience: str, guidance: str, body: str, id: str | None = None,
                  revision: str | None = None, request_id: str | None = None, language: str | None = None) -> Result:
    root = Path(root).resolve()
    values = {"title": checked_text(title, "Название", 180, line=True),
              "audience": checked_text(audience, "Для кого", 600, line=True, required=False),
              "guidance": checked_text(guidance, "Редакционные правила", 16000, required=False),
              "body": checked_text(body, "Структура", 120000)}
    identifier = request_identity("report-template", request_id) if id is None else checked_id(id)
    with storage.write_lock(root):
        if id is None:
            if revision is not None:
                raise ValueError("Для правки существующего шаблона нужен его ID.")
            version = 1
            path = template_path(root, identifier, version)
            if path.exists():
                _, stored = template_record(root, identifier, 1)
                if stored.get("creation_hash") != content_hash(values):
                    raise storage.ConflictError("Запрос создания шаблона уже использован с другими данными.")
                return get_template(root, identifier, 1)
        else:
            previous = _versions(root, identifier)[0]
            current, stored = template_record(root, identifier, previous, language, revision)
            identical = all(current[k] == v for k, v in values.items())
            if revision != current["revision"]:
                if revision and revision == stored.get("parent_revision") and identical:
                    return get_template(root, identifier, previous, language=language)
                raise storage.ConflictError("Шаблон изменился. Перечитайте последнюю версию перед сохранением.")
            if identical:
                if current["path"] is None:
                    return {**current, "history": [{"version": 1, "title": current["title"]}]}
                return get_template(root, identifier, previous)
            freeze_builtin(root, current)
            version = previous + 1
            path = template_path(root, identifier, version)
            if template_record(root, identifier, previous)[0]["revision"] != revision:
                raise storage.ConflictError("Версия на диске изменилась во время сохранения.")
        path.parent.mkdir(parents=True, exist_ok=True)
        storage.replace_bytes(path, None, _template_bytes(identifier, version, values, revision,
                                                         content_hash(values) if id is None else None))
        return get_template(root, identifier, version)


def catalog_records(root: Path, folder: str, kind: str, fields: Sequence[str], *, by_path: bool = False,
                    warnings: list[Result] | None = None, approvals: bool = False) -> dict[str, Result]:
    """Read the pre-transaction generation and use full bodies for evidence checks."""
    rows: dict[str, Result] = {}
    pending = storage.previous_versions(root)
    for path in storage.versioned_paths(root, (folder,), pending):
        data = storage.read_version(path, pending) if path in pending else storage.read_header(path)
        if not re.search(rb"(?m)^type:[ \t]*[\"']?" + kind.encode() + rb"[\"']?[ \t]*(?:#.*)?\r?$", data):
            continue
        relative = path.relative_to(root).as_posix()
        try:
            rec, _ = storage.parse_record(path, data, kinds=(kind,), optional_scalars=fields)
            if approvals and path not in pending:
                rec, _ = storage.parse_record(path, path.read_bytes(), kinds=(kind,), optional_scalars=fields)
        except ValueError as error:
            if warnings is None:
                raise
            warnings.append({"path": relative, "reason": str(error).split(" Файл: ", 1)[0]})
            continue
        key = relative if by_path else rec["id"]
        if key in rows:
            raise storage.ConflictError(f"Один ID найден в нескольких файлах: {rows[key]['path']}, {relative}.")
        rows[key] = {**rec, "path": relative}
    return rows


def day(value: object) -> date:
    day = storage.iso_date(value)
    if day is None:
        raise ValueError("Укажите календарную дату в формате ГГГГ-ММ-ДД.")
    return day


def boundary(anchor: date, cadence: str, index: int) -> date:
    try:
        if cadence in _CADENCE_DAYS:
            return anchor + timedelta(days=index * _CADENCE_DAYS[cadence])
        month_number = anchor.year * 12 + anchor.month - 1 + _CADENCE_MONTHS[cadence] * index
        year, month = divmod(month_number, 12)
        return date(year, month + 1, min(anchor.day, calendar.monthrange(year, month + 1)[1]))
    except (OverflowError, KeyError, ValueError):
        raise ValueError("Период серии выходит за доступный диапазон календаря.")


def period_index(anchor: date, cadence: str, start: date) -> int:
    if cadence in _CADENCE_DAYS:
        index = (start - anchor).days // _CADENCE_DAYS[cadence]
    else:
        months = (start.year - anchor.year) * 12 + start.month - anchor.month
        index = months // _CADENCE_MONTHS[cadence]
    if index < 0 or boundary(anchor, cadence, index) != start:
        raise ValueError("Начало периода должно совпадать с календарём серии.")
    return index


def require_fields(row: Row, fields: Sequence[str]) -> None:
    for field in fields:
        if not row.get(field):
            raise ValueError(f"Заполните поле {field} в {row['path']}.")


def series_schedule(row: Row) -> tuple[date, str]:
    require_fields(row, _SCHEDULE_FIELDS)
    cadence = row["cadence"]
    if cadence not in (*_CADENCE_DAYS, *_CADENCE_MONTHS):
        raise ValueError(f"Проверьте периодичность серии в {row['path']}.")
    return day(row["period_start"]), cadence


def series_collection(row: Row) -> str:
    """Keep the default folder stable across title and template changes."""
    if "collection" not in row.get("field_lines", {}):
        return "Series-" + checked_id(row["id"])
    name = row.get("collection")
    if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,95}", name)
            or name.casefold() == WEEKLY_COLLECTION.casefold()
            or storage.safe_filename(name) != name):
        raise ValueError(f"Проверьте имя папки collection в {row['path']}.")
    return name


def series_record(root: Path, identifier: str) -> tuple[Row | None, dict[str, Result]]:
    """Resolve just one ID while retaining all folder claims, including duplicates."""
    records = catalog_records(root, SERIES, "report_series", SERIES_FIELDS, by_path=True)
    matches = [row for row in records.values() if row["id"] == identifier]
    if len(matches) > 1:
        paths = ", ".join(sorted(row["path"] for row in matches))
        raise storage.ConflictError(f"Один ID найден в нескольких файлах серий: {paths}.")
    return (matches[0] if matches else None), records


def series_folder(root: Path, series: Row, records: Mapping[str, Row]) -> Path:
    name = series_collection(series)
    for other in records.values():
        if other["id"] == series["id"]:
            continue
        try:
            occupied = series_collection(other)
        except ValueError:
            continue  # An invalid collection cannot claim a valid folder.
        if occupied.casefold() == name.casefold():
            raise storage.ConflictError(f"У двух серий одна папка {name}. Проверьте поле collection.")
    return storage.inside_vault(root, Path("Reports/Collections") / name)


def _series_view(row: Row, issues: Mapping[str, Row]) -> Result:
    anchor, cadence = series_schedule(row)
    starts = {r.get("period_start") for r in issues.values() if r.get("series_id") == row["id"]}
    index = 0
    while boundary(anchor, cadence, index).isoformat() in starts:
        index += 1
    return {"id": row["id"], "title": row["title"], "templateId": row["template_id"], "cadence": cadence,
            "collection": series_collection(row),
            "start": row["period_start"], "nextStart": boundary(anchor, cadence, index).isoformat(),
            "nextEnd": (boundary(anchor, cadence, index + 1) - timedelta(days=1)).isoformat(), "path": row["path"]}


def list_series(root: Path | str, limit: int = 20, offset: int = 0, due_on: str | None = None) -> Result:
    root = Path(root).resolve()
    if due_on is not None:
        due_on = day(due_on).isoformat()
    with storage.vault_lock(root, write=False):
        warnings: list[Result] = []
        records = catalog_records(root, SERIES, "report_series", SERIES_FIELDS, by_path=True, warnings=warnings)
        issues = catalog_records(root, "Reports", "report_issue", ISSUE_FIELDS, by_path=True, warnings=warnings)
        claimed: dict[str, list[str]] = {}
        for path, row in records.items():
            claimed.setdefault(row["id"], []).append(path)
        conflicts = [{"id": key, "paths": sorted(paths)} for key, paths in sorted(claimed.items()) if len(paths) > 1]
        rows = []
        for row in sorted(records.values(), key=lambda r: r["title"].casefold()):
            if len(claimed[row["id"]]) != 1:
                continue
            try:
                rows.append(_series_view(row, issues))
            except ValueError as error:
                warnings.append({"path": row["path"], "reason": str(error)})
        page = page_of((r for r in rows if due_on is None or r["nextEnd"] <= due_on), limit, offset)
        if conflicts:
            page.update(conflictCount=len(conflicts), conflicts=conflicts[:limit])
        if warnings:
            page.update(warningCount=len(warnings), warnings=warnings[:limit])
        return page


def get_series(root: Path | str, id: str) -> Result:
    root = Path(root).resolve()
    with storage.vault_lock(root, write=False):
        row, _ = series_record(root, checked_id(id))
        if row is None:
            raise FileNotFoundError("Серия не найдена.")
        warnings: list[Result] = []
        issues = catalog_records(root, "Reports", "report_issue", ISSUE_FIELDS, by_path=True, warnings=warnings)
        view = _series_view(row, issues)
        if warnings:
            view.update(warningCount=len(warnings), warnings=warnings[:1])
        return view


def create_series(root: Path | str, *, title: str, template_id: str, cadence: str, start: str,
                  request_id: str | None = None, language: str | None = None) -> Result:
    root = Path(root).resolve()
    title = checked_text(title, "Название", 180, line=True)
    if not isinstance(cadence, str) or cadence not in (*_CADENCE_DAYS, *_CADENCE_MONTHS):
        raise ValueError("Выберите периодичность серии.")
    boundary(day(start), cadence, 1)
    identifier = request_identity("report-series", request_id)
    key = content_hash([title, checked_id(template_id), cadence, start])
    with storage.write_lock(root):
        current, _ = series_record(root, identifier)
        if current is not None:
            if current.get("creation_hash") != key:
                raise storage.ConflictError("Запрос создания серии уже использован с другими данными.")
            return get_series(root, identifier)
        template = template_record(root, template_id, _versions(root, template_id)[0], language)[0]
        freeze_builtin(root, template)
        storage.inside_vault(root, SERIES).mkdir(parents=True, exist_ok=True)
        fields = {"type": "report_series", "schema_version": 1, "id": identifier, "title": title,
                  "template_id": template_id, "cadence": cadence, "period_start": start, "creation_hash": key}
        storage.publish_record(root, fields, "# " + storage.markdown_label(title) + "\n", kinds={"report_series": SERIES})
        return get_series(root, identifier)


def resolve_report_template_target(root: Path | str, template_id: str, version: int) -> dict[str, Any] | None:
    """Resolve a file-backed or built-in v1 report template target under caller's lock."""
    if type(version) is not int or version < 1:
        raise ValueError("Номер версии шаблона должен быть положительным целым числом.")
    checked_id(template_id)
    vault_root = Path(root).resolve()
    expected_path = template_path(vault_root, template_id, version)
    pending = storage.previous_versions(vault_root)
    matches: list[Record] = []
    for path in storage.versioned_paths(vault_root, (TEMPLATES,), pending):
        if any(part.startswith(".") for part in path.relative_to(vault_root).parts):
            continue
        data = storage.read_version(path, pending)
        header = storage.read_header_from(BytesIO(data))
        if path != expected_path and not storage.header_has(header, b"id:", template_id):
            continue
        try:
            rec, _ = storage.parse_record(path, data, kinds=("report_template",), optional_scalars=TEMPLATE_FIELDS)
        except storage.UnmanagedMarkdown:
            if path == expected_path:
                raise storage.ConflictError("invalid_scope")
            continue
        except ValueError as error:
            if path == expected_path:
                raise storage.ConflictError("invalid_scope") from error
            continue
        if path == expected_path:
            try:
                rec_ver = version_number(rec.get("version"))
            except ValueError as error:
                raise storage.ConflictError("invalid_scope") from error
            if rec["id"] != template_id or rec_ver != version:
                raise storage.ConflictError("invalid_scope")
            matches.append(rec)
            continue
        if rec["id"] == template_id:
            try:
                rec_ver = version_number(rec.get("version"))
            except ValueError:
                continue
            if rec_ver == version:
                raise storage.ConflictError("invalid_scope")
    if len(matches) > 1:
        raise storage.ConflictError("invalid_scope")
    if matches:
        return {"id": template_id, "version": version, "revision": matches[0]["revision"], "builtin": False}
    if version == 1 and template_id in BUILTIN_TEMPLATES:
        revision = content_hash({"kind": "report_template", "id": template_id, "version": 1, "builtin": True})
        return {"id": template_id, "version": 1, "revision": revision, "builtin": True}
    return None


def resolve_report_series_target(root: Path | str, series_id: str) -> dict[str, Any] | None:
    """Resolve a report series target under caller's lock."""
    checked_id(series_id)
    vault_root = Path(root).resolve()
    pending = storage.previous_versions(vault_root)
    matches: list[tuple[Record, bytes]] = []
    for path in storage.versioned_paths(vault_root, (SERIES,), pending):
        if any(part.startswith(".") for part in path.relative_to(vault_root).parts):
            continue
        data = storage.read_version(path, pending)
        header = storage.read_header_from(BytesIO(data))
        if not storage.header_has(header, b"id:", series_id):
            continue
        try:
            rec, rec_header = storage.parse_record(path, data, kinds=("report_series",), optional_scalars=SERIES_FIELDS)
        except storage.UnmanagedMarkdown:
            continue
        if rec["id"] == series_id:
            matches.append((rec, rec_header))
    if len(matches) > 1:
        raise storage.ConflictError("invalid_scope")
    if not matches:
        return None
    rec, rec_header = matches[0]
    field_lines = rec.get("field_lines", {})
    for key in _SCHEDULE_FIELDS:
        if key in field_lines:
            try:
                storage.editable_scalar(rec, rec_header, key)
            except ValueError as error:
                raise storage.ConflictError("invalid_scope") from error
    try:
        tpl_id = checked_id(rec.get("template_id"))
        cadence = rec.get("cadence")
        if not isinstance(cadence, str) or cadence not in (*_CADENCE_DAYS, *_CADENCE_MONTHS):
            raise ValueError("Проверьте периодичность серии.")
        start = rec.get("period_start")
        if not isinstance(start, str):
            raise ValueError("Укажите дату начала периода серии.")
        boundary(day(start), cadence, 1)
        versions = _versions(vault_root, tpl_id)
        if not versions or resolve_report_template_target(vault_root, tpl_id, versions[0]) is None:
            raise storage.ConflictError("invalid_scope")
    except (ValueError, FileNotFoundError) as error:
        raise storage.ConflictError("invalid_scope") from error
    return {"id": series_id, "revision": rec["revision"]}

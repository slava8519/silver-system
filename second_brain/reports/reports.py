"""Vault-native report issues, calendar series and append-only template versions."""

import calendar
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from urllib.parse import quote
import unicodedata
import uuid
from ..core import brief, evidence, state_store, storage
from ..core.markdown_sections import fenced_lines
from . import report_sources
from .report_defaults import BUILTIN_TEMPLATES, BUILTIN_TEMPLATES_EN
from .weekly_report import issue_catalog, legacy_snapshot_links

TEMPLATES = "Settings/Templates/Reports"
SERIES = "Settings/Formats/ReportSeries"
_CADENCE_DAYS = {"daily": 1, "weekly": 7, "biweekly": 14}
_CADENCE_MONTHS = {"monthly": 1, "quarterly": 3, "yearly": 12}
_FOOTER = "<!-- second-brain:report-evidence -->"
_END = "<!-- /second-brain:report-evidence -->"
_SOURCE = "<!-- report-source "
_TEMPLATE_LINK = {"ru": "Шаблон выпуска — ", "en": "Report template — "}
_EVIDENCE_HEADING = {"ru": "## Основания выпуска", "en": "## Supporting evidence"}
TEMPLATE_FIELDS = ("version", "audience", "guidance", "parent_revision")
ISSUE_FIELDS = storage.REPORT_ISSUE_FIELDS
SERIES_FIELDS = ("template_id", "cadence", "period_start")


def _text(value, name, maximum, *, line=False, required=True):
    if not isinstance(value, str) or len(value) > maximum or (required and not value.strip()):
        raise ValueError(f"Проверьте поле «{name}» (до {maximum} символов).")
    if "\x00" in value or (line and value.splitlines() != [value] and value):
        raise ValueError(f"Поле «{name}» должно содержать обычный текст" + (" в одну строку." if line else "."))
    return value.strip() if line else value.strip("\r\n")


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}", value):
        raise ValueError("Проверьте идентификатор.")
    return value


def _version(value):
    if type(value) is int and 1 <= value <= 999999999:
        return value
    if isinstance(value, str) and re.fullmatch("[1-9][0-9]{0,8}", value):
        return int(value)
    raise ValueError("Номер версии должен быть положительным целым числом.")


def _request_id(kind, token):
    if token is None:
        return str(uuid.uuid4())
    token = _text(token, "Идентификатор запроса", 128, line=True)
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/{kind}/{token}"))


def _hash(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _bytes(fields, body):
    header = "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in fields.items() if v is not None)
    return ("---\n" + header + "---\n" + body).encode()


def _page(items, limit, offset):
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы от 1 до 100 и неотрицательное смещение.")
    page = brief.page(items, limit, offset)
    return {**page, "limit": limit, "offset": offset, "nextOffset": offset + limit if page["truncated"] else None}


def _template_bytes(identifier, version, values, parent=None, creation_hash=None):
    fields = {"type": "report_template", "schema_version": 1, "id": identifier, "version": version,
              **{k: values[k] for k in ("title", "audience", "guidance")},
              "parent_revision": parent, "creation_hash": creation_hash}
    return _bytes(fields, values["body"].rstrip("\r\n") + "\n")


def template_path(root, identifier, version):
    return storage.inside_vault(root, Path(TEMPLATES) / _id(identifier) / f"v{_version(version)}.md")


def _template_origin(identifier):
    return "builtin" if identifier in BUILTIN_TEMPLATES else "custom"


def _builtin_bytes(root, identifier, language, revision):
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


def _template_record(root, identifier, version, language=None, revision=None):
    path = template_path(root, identifier, version)
    if path.is_file():
        data = path.read_bytes()
        relative = path.relative_to(root).as_posix()
    elif identifier in BUILTIN_TEMPLATES and version == 1:
        data = _builtin_bytes(root, identifier, language, revision)
        relative = None
    else:
        raise FileNotFoundError("Версия шаблона не найдена.")
    rec, _ = storage.parse_record(path, data, kinds=("report_template",), optional_scalars=TEMPLATE_FIELDS)
    if rec["id"] != identifier or _version(rec.get("version")) != version:
        raise storage.ConflictError(f"Свойства версии не соответствуют файлу: {path.name}.")
    return {"id": identifier, "origin": _template_origin(identifier),
            "title": rec["title"], "version": version, "revision": rec["revision"],
            "audience": rec.get("audience", ""), "guidance": rec.get("guidance", ""),
            "body": rec["body"].rstrip("\r\n"), "path": relative}, rec


def _versions(root, identifier):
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


def _freeze_builtin(root, template):
    if template["path"] is None:
        path = template_path(root, template["id"], 1)
        path.parent.mkdir(parents=True, exist_ok=True)
        storage.replace_bytes(path, None, _template_bytes(template["id"], 1, template))


def get_template(root, id, version=None, *, language=None):
    root = Path(root).resolve()
    with storage.vault_lock(root, write=False):
        versions = _versions(root, id)
        chosen = versions[0] if version is None else _version(version)
        detail = _template_record(root, id, chosen, language)[0]
        history = []
        for n in versions:
            if n == chosen:
                title = detail["title"]
            else:
                path = template_path(root, id, n)
                if path.is_file():
                    record, _ = storage.parse_record(path, storage.read_header(path), kinds=("report_template",))
                    title = record["title"]
                else:
                    title = _template_record(root, id, n, language)[0]["title"]
            history.append({"version": n, "title": title})
        return {**detail, "history": history}


def list_templates(root, limit=20, offset=0, *, origin=None, match=None, language=None):
    root = Path(root).resolve()
    language = language or storage.vault_language(root)
    if origin not in (None, "builtin", "custom"):
        raise ValueError("Выберите происхождение шаблона: builtin или custom.")
    term = _text(match, "Поиск шаблона", 180, line=True, required=False).casefold() if match is not None else ""
    with storage.vault_lock(root, write=False):
        folder = storage.inside_vault(root, TEMPLATES)
        ids = dict.fromkeys(BUILTIN_TEMPLATES)
        if folder.is_dir():
            for path in sorted(folder.iterdir()):
                if path.is_dir() and not path.is_symlink() and re.fullmatch(r"[\w-]+", path.name, re.ASCII):
                    if any(re.fullmatch(r"v[1-9][0-9]*\.md", p.name) for p in path.iterdir()):
                        ids[path.name] = None
        rows = []
        for identifier in ids:
            if origin is not None and _template_origin(identifier) != origin:
                continue
            version = _versions(root, identifier)[0]
            template = _template_record(root, identifier, version, language)[0]
            if term and not any(term in template[k].casefold() for k in ("title", "audience")):
                continue
            rows.append({k: template[k] for k in ("id", "origin", "title", "audience", "version", "revision", "path")})
        return _page(rows, limit, offset)


def save_template(root, *, title, audience, guidance, body, id=None, revision=None, request_id=None, language=None):
    root = Path(root).resolve()
    values = {"title": _text(title, "Название", 180, line=True),
              "audience": _text(audience, "Для кого", 600, line=True, required=False),
              "guidance": _text(guidance, "Редакционные правила", 16000, required=False),
              "body": _text(body, "Структура", 120000)}
    identifier = _request_id("report-template", request_id) if id is None else _id(id)
    with storage.write_lock(root):
        if id is None:
            if revision is not None:
                raise ValueError("Для правки существующего шаблона нужен его ID.")
            version = 1
            path = template_path(root, identifier, version)
            if path.exists():
                _, stored = _template_record(root, identifier, 1)
                if stored.get("creation_hash") != _hash(values):
                    raise storage.ConflictError("Запрос создания шаблона уже использован с другими данными.")
                return get_template(root, identifier, 1)
        else:
            previous = _versions(root, identifier)[0]
            current, stored = _template_record(root, identifier, previous, language, revision)
            identical = all(current[k] == v for k, v in values.items())
            if revision != current["revision"]:
                if revision and revision == stored.get("parent_revision") and identical:
                    return get_template(root, identifier, previous, language=language)
                raise storage.ConflictError("Шаблон изменился. Перечитайте последнюю версию перед сохранением.")
            if identical:
                if current["path"] is None:
                    return {**current, "history": [{"version": 1, "title": current["title"]}]}
                return get_template(root, identifier, previous)
            _freeze_builtin(root, current)
            version = previous + 1
            path = template_path(root, identifier, version)
            if _template_record(root, identifier, previous)[0]["revision"] != revision:
                raise storage.ConflictError("Версия на диске изменилась во время сохранения.")
        path.parent.mkdir(parents=True, exist_ok=True)
        storage.replace_bytes(path, None, _template_bytes(identifier, version, values, revision,
                                                         _hash(values) if id is None else None))
        return get_template(root, identifier, version)


def _records(root, folder, kind, fields, *, by_path=False, warnings=None, approvals=False):
    """Only the approval status of a signed issue needs the current body."""
    rows = {}
    for path in storage.iter_markdown_paths(root, folders=(folder,)):
        data = storage.read_header(path)
        if not re.search(rb"(?m)^type:[ \t]*[\"']?" + kind.encode() + rb"[\"']?[ \t]*(?:#.*)?\r?$", data):
            continue
        relative = path.relative_to(root).as_posix()
        try:
            rec, _ = storage.parse_record(path, data, kinds=(kind,), optional_scalars=fields)
            if approvals and rec.get("finalized_hash"):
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


def _day(value):
    day = storage.iso_date(value)
    if day is None:
        raise ValueError("Укажите календарную дату в формате ГГГГ-ММ-ДД.")
    return day


def _boundary(anchor, cadence, index):
    try:
        if cadence in _CADENCE_DAYS:
            return anchor + timedelta(days=index * _CADENCE_DAYS[cadence])
        month_number = anchor.year * 12 + anchor.month - 1 + _CADENCE_MONTHS[cadence] * index
        year, month = divmod(month_number, 12)
        return date(year, month + 1, min(anchor.day, calendar.monthrange(year, month + 1)[1]))
    except (OverflowError, KeyError, ValueError):
        raise ValueError("Период серии выходит за доступный диапазон календаря.")


def _period_index(anchor, cadence, start):
    if cadence in _CADENCE_DAYS:
        index = (start - anchor).days // _CADENCE_DAYS[cadence]
    else:
        months = (start.year - anchor.year) * 12 + start.month - anchor.month
        index = months // _CADENCE_MONTHS[cadence]
    if index < 0 or _boundary(anchor, cadence, index) != start:
        raise ValueError("Начало периода должно совпадать с календарём серии.")
    return index


def _require_fields(row, fields):
    for field in fields:
        if not row.get(field):
            raise ValueError(f"Заполните поле {field} в {row['path']}.")


def _series_schedule(row):
    _require_fields(row, SERIES_FIELDS)
    cadence = row["cadence"]
    if cadence not in (*_CADENCE_DAYS, *_CADENCE_MONTHS):
        raise ValueError(f"Проверьте периодичность серии в {row['path']}.")
    return _day(row["period_start"]), cadence


def _series_view(row, issues):
    anchor, cadence = _series_schedule(row)
    starts = {r.get("period_start") for r in issues.values() if r.get("series_id") == row["id"]}
    index = 0
    while _boundary(anchor, cadence, index).isoformat() in starts:
        index += 1
    return {"id": row["id"], "title": row["title"], "templateId": row["template_id"], "cadence": cadence,
            "start": row["period_start"], "nextStart": _boundary(anchor, cadence, index).isoformat(),
            "nextEnd": (_boundary(anchor, cadence, index + 1) - timedelta(days=1)).isoformat(), "path": row["path"]}


def list_series(root, limit=20, offset=0, due_on=None):
    root = Path(root).resolve()
    if due_on is not None:
        due_on = _day(due_on).isoformat()
    with storage.vault_lock(root, write=False):
        warnings = []
        records = _records(root, SERIES, "report_series", SERIES_FIELDS, warnings=warnings)
        issues = _records(root, "Reports", "report_issue", ISSUE_FIELDS, by_path=True, warnings=warnings)
        rows = []
        for row in sorted(records.values(), key=lambda r: r["title"].casefold()):
            try:
                rows.append(_series_view(row, issues))
            except ValueError as error:
                warnings.append({"path": row["path"], "reason": str(error)})
        page = _page((r for r in rows if due_on is None or r["nextEnd"] <= due_on), limit, offset)
        if warnings:
            page.update(warningCount=len(warnings), warnings=warnings[:limit])
        return page


def get_series(root, id):
    root = Path(root).resolve()
    with storage.vault_lock(root, write=False):
        row = _records(root, SERIES, "report_series", SERIES_FIELDS).get(_id(id))
        if row is None:
            raise FileNotFoundError("Серия не найдена.")
        warnings = []
        issues = _records(root, "Reports", "report_issue", ISSUE_FIELDS, by_path=True, warnings=warnings)
        view = _series_view(row, issues)
        if warnings:
            view.update(warningCount=len(warnings), warnings=warnings[:1])
        return view


def create_series(root, *, title, template_id, cadence, start, request_id=None, language=None):
    root = Path(root).resolve()
    title = _text(title, "Название", 180, line=True)
    if not isinstance(cadence, str) or cadence not in (*_CADENCE_DAYS, *_CADENCE_MONTHS):
        raise ValueError("Выберите периодичность серии.")
    _boundary(_day(start), cadence, 1)
    identifier = _request_id("report-series", request_id)
    key = _hash([title, _id(template_id), cadence, start])
    with storage.write_lock(root):
        records = _records(root, SERIES, "report_series", SERIES_FIELDS)
        if identifier in records:
            if records[identifier].get("creation_hash") != key:
                raise storage.ConflictError("Запрос создания серии уже использован с другими данными.")
            return get_series(root, identifier)
        template = _template_record(root, template_id, _versions(root, template_id)[0], language)[0]
        _freeze_builtin(root, template)
        storage.inside_vault(root, SERIES).mkdir(parents=True, exist_ok=True)
        fields = {"type": "report_series", "schema_version": 1, "id": identifier, "title": title,
                  "template_id": template_id, "cadence": cadence, "period_start": start, "creation_hash": key}
        storage.publish_record(root, fields, "# " + storage.markdown_label(title) + "\n", kinds={"report_series": SERIES})
        return get_series(root, identifier)


def _infer_root(record, root=None):
    if root is not None:
        return Path(root).resolve()
    raw_path = record.get("_path") if isinstance(record, dict) else None
    if raw_path:
        cpath = Path(raw_path).resolve()
        for parent in cpath.parents:
            if parent.name == "Reports":
                return parent.parent
    return None


def _state_sources(root, record):
    resolved = _infer_root(record, root)
    if resolved is None or not isinstance(record, dict) or not record.get("id"):
        return []
    present, raw = state_store.get_domain(resolved, "report_issue", record["id"], "sources")
    if not present:
        return []
    if not isinstance(raw, list):
        raise ValueError("Повреждён список оснований выпуска в структурированном состоянии.")
    validated = []
    for item in raw:
        report_sources.validate_saved(item)
        validated.append(dict(item))
    return validated


def _approval_hash(row, body):
    fields = ("id", "title", "template_id", "template_version", "template_revision", "series_id",
              "period_start", "period_end", "as_of", "release_date")
    values = [str(row.get(key) or "") for key in fields]
    return _hash([*values, body.replace("\r\n", "\n").replace("\r", "\n")])


def _approval_hash_v2(row, body, sources):
    fields = ("id", "title", "template_id", "template_version", "template_revision", "series_id",
              "period_start", "period_end", "as_of", "release_date")
    values = [str(row.get(key) or "") for key in fields]
    return _hash(["v2", *values, body.replace("\r\n", "\n").replace("\r", "\n"), sources])


def _approval_state(row, *, root=None):
    if row.get("editorial_status") != "final" or row.get("publication_status") == "posted":
        return None
    if not row.get("finalized_hash"):
        return "legacy"
    if _approval_hash(row, row["body"]) == row["finalized_hash"]:
        return "verified"
    if _FOOTER not in row["body"] and _SOURCE not in row["body"]:
        try:
            saved = _state_sources(root, row)
        except ValueError:
            return "changed"
        if _approval_hash_v2(row, row["body"], saved) == row["finalized_hash"]:
            return "verified"
    return "changed"


def _editorial_status(row, *, root=None):
    if row.get("publication_status") == "posted":
        return "posted"
    if "editorial_status" in row["field_lines"]:
        if _approval_state(row, root=root) == "changed":
            return "draft"
        status = row.get("editorial_status")
        return status if status in ("draft", "final") else None
    if "publication_status" in row["field_lines"]:
        return "draft" if row.get("publication_status") == "draft" else None
    if (row.get("draft") or "").lower() == "true":
        return "draft"
    return None


def _issue_summary(row, *, root=None):
    _require_fields(row, ("template_id", "template_version"))
    status = _editorial_status(row, root=root)
    approval = _approval_state(row, root=root)
    return {"id": row["id"], "title": row["title"], "kind": "report_issue", "path": row["path"],
            "templateId": row["template_id"], "templateVersion": _version(row["template_version"]),
            "seriesId": row.get("series_id"), "start": row.get("period_start"), "end": row.get("period_end"),
            "createdAt": row.get("created_at"), "asOf": row.get("as_of"),
            **({"editorialStatus": status} if status else {}),
            **({"approvalState": approval} if approval in ("changed", "legacy") else {}),
            **({"previousFinalizedAt" if approval == "changed" else "finalizedAt": row["finalized_at"]}
               if row.get("finalized_at") else {}),
            **({"releaseDate": row["release_date"]} if row.get("release_date") else {})}


def _publication_copy(root, row, body, sources, *, detail=False):
    """Compare the manuscript with the separate copy of the published text, when identified."""
    unknown = {"publicationState": "unknown"}
    if row.get("publication_status") != "posted":
        return {}
    if not row.get("source_path") and not row.get("published_source"):
        return unknown
    try:
        relative = row.get("published_source")
        if not relative:
            # Imported originals carry a digest of the original relative path in their filename.
            # Other documents cited by the same issue can themselves be published reports.
            digest = sha256(unicodedata.normalize("NFC", row["source_path"]).encode()).hexdigest()
            prefix = f"Sources/Originals/Import/{digest[:2]}/{digest[:12]} · "
            paths = {s["path"] for s in sources if s["path"].startswith(prefix)}
            if len(paths) != 1:
                return unknown
            relative = paths.pop()
        path = report_sources.relative_source_path(relative)
        if path.parts[:2] != ("Sources", "Originals"):
            return unknown
        if evidence.is_original_path(relative):
            data = "\n".join(evidence.original_lines(root, path)).encode()
        else:
            data = storage.inside_vault(root, path).read_bytes()
        header = storage.read_header_from(BytesIO(data))
        if not row.get("published_source") and not storage.header_has(header, b"publication_status:", "posted"):
            return unknown
        published = data[len(header):].decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        if not published.strip():
            return unknown
    except (OSError, ValueError):
        return unknown
    state = "current" if body.replace("\r\n", "\n").replace("\r", "\n") == published else "changed"
    result = {"publicationState": state}
    if detail:
        result["publishedPath"] = relative
        if state == "changed":
            result["publishedBody"] = published
    return result


def _legacy_summary(row):
    return {**row, "kind": "weekly_review", "templateId": None, "templateVersion": None, "seriesId": None,
            "createdAt": row.get("closedAt"), "asOf": None}


def list_issues(root, *, series_id=None, match=None, status=None, limit=20, offset=0):
    root = Path(root).resolve()
    if status not in (None, "draft", "final", "posted"):
        raise ValueError("Неизвестный статус выпуска.")
    term = _text(match, "Поиск по названию", 180, line=True, required=False).casefold() if match is not None else ""
    with storage.vault_lock(root, write=False):
        warnings = []
        rows = _records(root, "Reports", "report_issue", ISSUE_FIELDS, by_path=True, warnings=warnings, approvals=True)
        legacy, claimed = issue_catalog(root)
        for row in rows.values():
            claimed[row["id"]].add(row["path"])
        conflicts = [{"id": key, "paths": sorted(paths)} for key, paths in sorted(claimed.items()) if len(paths) > 1]
        items = []
        for row in rows.values():
            if len(claimed[row["id"]]) != 1 or (series_id is not None and row.get("series_id") != series_id):
                continue
            try:
                items.append(_issue_summary(row, root=root))
            except ValueError as error:
                warnings.append({"path": row["path"], "reason": str(error)})
        if status is not None:
            items = [item for item in items if item.get("editorialStatus") == status]
        elif series_id is None:
            items.extend(_legacy_summary(r) for r in legacy if len(claimed[r["id"]]) == 1)
        if term:
            items = [item for item in items if term in item["title"].casefold()]
        items.sort(key=lambda r: (r.get("releaseDate") or r.get("end") or (r.get("createdAt") or "")[:10],
                                  r.get("createdAt") or "", r["id"]),
                   reverse=True)
        page = _page(items, limit, offset)
        for item in page["items"]:
            if item.get("editorialStatus") != "posted":
                continue
            item["publicationState"] = "unknown"
            row = rows[item["path"]]
            if row.get("published_source") or row.get("source_path"):
                try:
                    path = storage.inside_vault(root, item["path"])
                    full, _ = storage.parse_record(path, path.read_bytes(), kinds=("report_issue",),
                                                    optional_scalars=ISSUE_FIELDS)
                    body, sources = issue_content(full, root=root)
                    item.update(_publication_copy(root, full, body, sources))
                except (ValueError, OSError):
                    warnings.append({"path": item["path"], "reason": "Не удалось сверить редакцию выпуска."})
        if conflicts:
            page.update(conflictCount=len(conflicts), conflicts=conflicts[:limit])
        if warnings:
            page.update(warningCount=len(warnings), warnings=warnings[:limit])
        return page


_TEMPLATE_LINK_LINE = re.compile(
    r"^(?:Шаблон выпуска — |Report template — )\[(?:\\.|[^\]\\])*\]\([^)]+\)\s*$"
)


def _issue_parts(record, *, root=None):
    """Separate authored text from the exact stored Markdown of the evidence appendix."""
    lines = record["body"].splitlines(keepends=True)
    first = record["body_start"]
    code, unclosed = fenced_lines(lines)
    # Legacy mode: explicit <!-- second-brain:report-evidence --> / <!-- /second-brain:report-evidence --> markers
    # outside fenced code, OR (after an unclosed fence) a real legacy appendix at the end of the file.
    last_tpl = next(
        (i for i in range(len(lines) - 1, -1, -1)
         if (i not in code or i > unclosed) and _TEMPLATE_LINK_LINE.fullmatch(lines[i].rstrip("\r\n"))),
        None,
    )
    tail_is_legacy = (
        last_tpl is not None and last_tpl >= 2
        and lines[last_tpl - 2].rstrip("\r\n") == _FOOTER
        and not lines[last_tpl - 1].strip()
    )
    has_legacy = tail_is_legacy or any(
        lines[i].rstrip("\r\n") in (_FOOTER, _END) or lines[i].rstrip("\r\n").startswith(_SOURCE)
        for i in range(len(lines))
        if i not in code
    )
    if has_legacy:
        appendix = next((i for i in range(len(lines) - 3, unclosed, -1)
                         if lines[i].rstrip("\r\n") == _FOOTER and not lines[i+1].strip()
                         and any(lines[i+2].startswith(prefix + "[") for prefix in _TEMPLATE_LINK.values())), len(lines))
        start = end = None
        saved = []
        for index, raw in enumerate(lines):
            if index in code and not (start is None and index == appendix or start == appendix and end is None):
                continue
            line = raw.rstrip("\r\n")
            if line == _FOOTER:
                if start is not None:
                    raise ValueError(f"Раздел оснований выпуска открыт повторно, строка {first + index}.")
                start = index
            elif line == _END:
                if start is None or end is not None:
                    raise ValueError(f"Лишняя закрывающая отметка раздела оснований, строка {first + index}.")
                end = index
            elif start is not None and end is None and line.startswith(_SOURCE):
                try:
                    if not line.endswith(" -->"):
                        raise ValueError
                    source = json.loads(line[len(_SOURCE):-4])
                    report_sources.validate_saved(source)
                except ValueError as error:
                    raise ValueError(f"Повреждена запись основания выпуска, строка {first + index}.") from error
                saved.append(source)
        if start is not None and end is None:
            raise ValueError(f"В выпуске не закрыт раздел оснований, строка {first + start}.")
        if start is None:
            return record["body"], "", "", saved
        return "".join(lines[:start]), "".join(lines[start:end + 1]), "".join(lines[end + 1:]), saved

    # Pure CommonMark mode: detect managed template link + optional ## Основания выпуска / ## Supporting evidence.
    saved = _state_sources(root, record)
    start = None
    for index in range(len(lines) - 1, -1, -1):
        if index in code and index <= unclosed:
            continue
        if _TEMPLATE_LINK_LINE.fullmatch(lines[index].rstrip("\r\n")):
            start = index
            break
    if start is None:
        return record["body"], "", "", saved
    end = start
    lang = "en" if lines[start].startswith(_TEMPLATE_LINK["en"]) else "ru"
    cursor = start + 1
    while cursor < len(lines) and not lines[cursor].strip():
        cursor += 1
    if cursor < len(lines) and lines[cursor].rstrip("\r\n") == _EVIDENCE_HEADING[lang]:
        end = cursor
        cursor += 1
        while cursor < len(lines) and not lines[cursor].strip():
            cursor += 1
        while cursor < len(lines) and lines[cursor].startswith("- "):
            end = cursor
            cursor += 1
    return "".join(lines[:start]), "".join(lines[start:end + 1]), "".join(lines[end + 1:]), saved


def issue_content(record, *, root=None):
    before, _, after, saved = _issue_parts(record, root=root)
    return (before + after).strip("\r\n"), saved


def _extract_issue(root, id):
    path = _issue_path(root, id)
    data = path.read_bytes()
    try:
        record, _ = storage.parse_record(path, data, kinds=("report_issue",), optional_scalars=ISSUE_FIELDS)
    except storage.UnmanagedMarkdown:
        for issue in issue_catalog(root)[0]:
            if issue["id"] == id:
                path = storage.inside_vault(root, issue["path"])
                record, _ = storage.parse_record(path, path.read_bytes(), kinds=("weekly_review",))
                body = record["body"].strip("\r\n")
                links = legacy_snapshot_links(root, issue, body)
                return {**_legacy_summary(issue), "revision": record["revision"], "body": body,
                        **({"legacySnapshotLinks": links} if links else {})}, []
        raise FileNotFoundError("Выпуск не найден.")
    body, saved = issue_content(record, root=root)
    return {**_issue_summary({**record, "path": path.relative_to(root).as_posix()}, root=root), "body": body,
            **_publication_copy(root, record, body, saved, detail=True),
            **({"finalizedUnavailable": record["finalized_unavailable"]} if record.get("finalized_unavailable") and _editorial_status(record, root=root) == "final" else {}),
            "revision": record["revision"], "templateRevision": record.get("template_revision")}, saved


def _source_href(identifier, index):
    return f"/report-source/{quote(identifier, safe='')}?index={index}#cited-line"


def get_issue(root, id):
    root = Path(root).resolve()
    with storage.vault_lock(root, write=False):
        issue, saved = _extract_issue(root, id)
        originals = {}
        issue["sources"] = [{**report_sources.resolve(root, s, _source_href(id, i), originals=originals), "keep": _hash(s)}
                            for i, s in enumerate(saved)]
        if issue["kind"] == "report_issue":
            try:
                path = template_path(root, issue["templateId"], issue["templateVersion"])
                issue["templateChanged"] = sha256(path.read_bytes()).hexdigest() != issue["templateRevision"]
            except (OSError, ValueError):
                issue["templateChanged"] = True
        return issue


def read_issue_source(root, id, index):
    root = Path(root).resolve()
    with storage.vault_lock(root, write=False):
        _, saved = _extract_issue(root, id)
        if type(index) is not int or not 0 <= index < len(saved):
            raise FileNotFoundError("Основание выпуска не найдено.")
        return report_sources.resolve(root, saved[index], _source_href(id, index), context=True)


def _source_rows(root, sources, language):
    folder = storage.inside_vault(root, "Reports")
    lines = [_EVIDENCE_HEADING[language], ""] if sources else []
    line_label = "line" if language == "en" else "строка"
    quotes = ("“", "”") if language == "en" else ("«", "»")
    for item in sources:
        label = f"{item['path']} · {line_label} {item['line']}"
        link = storage.markdown_link(label, root / item["path"], folder)
        claim = storage.markdown_label(item["claim"]) + " — " if item.get("claim") else ""
        lines.append(f"- {claim}{quotes[0]}{storage.markdown_label(item['quote'])}{quotes[1]} · {link}")
    return lines


def _render_issue(root, body, template, sources, language):
    folder = storage.inside_vault(root, "Reports")
    link = storage.markdown_link(template["title"] + f" · v{template['version']}", root / template["path"], folder)
    parts = [body, "", _TEMPLATE_LINK[language] + link]
    rows = _source_rows(root, sources, language)
    if rows:
        parts.extend(["", *rows])
    parts.append("")
    return "\n".join(parts)


def _edited_sources(root, record, requested, newline):
    before, appendix, after, saved = _issue_parts(record, root=root)
    if not isinstance(requested, list) or len(requested) > 60:
        raise ValueError("Укажите до 60 ссылок на строки источников.")
    kept = {_hash(item): item for item in saved}
    sources = []
    for item in requested:
        if isinstance(item, dict) and item.keys() == {"keep"}:
            old = kept.get(item["keep"]) if isinstance(item["keep"], str) else None
            if old is None:
                raise storage.ConflictError("Список оснований изменился. Перечитайте выпуск.")
            checked = old
        else:
            checked, = report_sources.verify(root, [item])
        if checked not in sources:
            sources.append(checked)
    if sources == saved:
        return record["body"], None
    if not appendix:
        template, _ = _template_record(root, record["template_id"], _version(record["template_version"]))
        rendered = _render_issue(root, "", template, sources, storage.vault_language(root)).lstrip("\n").replace("\n", newline)
        return before.rstrip("\r\n") + newline * 2 + rendered, sources
    lines = appendix.splitlines(keepends=True)
    is_legacy = any(raw.rstrip("\r\n") in (_FOOTER, _END) for raw in lines)
    # Replace just the managed source list. Separate notes around the list and the
    # exact link to the chosen template edition stay where the owner put them.
    language = "en" if any(line.startswith(_TEMPLATE_LINK["en"] + "[") for line in lines) else "ru"
    if is_legacy:
        visible_rows = _source_rows(root, saved, language)
        expected = (
            [*visible_rows[:2], *[
                line
                for row, item in zip(visible_rows[2:], saved)
                for line in (row, _SOURCE + storage.comment_json(item) + " -->")
            ]]
            if saved else []
        )
        start = next((i for i, raw in enumerate(lines) if raw.rstrip("\r\n") == _EVIDENCE_HEADING[language]), len(lines) - 1)
        if [line.rstrip("\r\n") for line in lines[start:start+len(expected)]] != expected:
            raise storage.ConflictError("Раздел оснований изменён вручную. Сверьте его Markdown перед заменой источников.")
        # Upgrade legacy appendix to pure CommonMark cleanly when editing sources!
        lines[start:start+len(expected)] = [line + newline for line in _source_rows(root, sources, language)]
        cleaned = []
        for raw in lines:
            if raw.rstrip("\r\n") in (_FOOTER, _END):
                continue
            cleaned.append(raw)
        while cleaned and not cleaned[0].strip():
            cleaned.pop(0)
        while cleaned and not cleaned[-1].strip():
            cleaned.pop()
        return before + "".join(cleaned) + after, sources

    expected = _source_rows(root, saved, language)
    new_rows = _source_rows(root, sources, language)
    if not saved:
        if new_rows:
            if lines and not lines[-1].endswith(("\r", "\n")):
                lines[-1] += newline
            lines.extend([newline, *(line + newline for line in new_rows)])
        return before + "".join(lines) + after, sources
    start = next((i for i, raw in enumerate(lines) if raw.rstrip("\r\n") == _EVIDENCE_HEADING[language]), None)
    if start is None or [line.rstrip("\r\n") for line in lines[start:start+len(expected)]] != expected:
        raise storage.ConflictError("Раздел оснований изменён вручную. Сверьте его Markdown перед заменой источников.")
    if new_rows:
        lines[start:start+len(expected)] = [line + newline for line in new_rows]
    else:
        cut_start = start - 1 if start > 0 and not lines[start - 1].strip() else start
        del lines[cut_start:start + len(expected)]
    return before + "".join(lines) + after, sources


def _validate_issue_prose(body):
    body_lines = body.splitlines()
    code, _ = fenced_lines(body_lines)
    if any(n not in code and (_FOOTER in line or _END in line) for n, line in enumerate(body_lines)):
        raise ValueError("В текст выпуска попала служебная разметка источников.")
    if not any(line.strip() and not re.match(r"^\s*#{1,6}(?:\s|$)", line) for line in body_lines):
        raise ValueError("Добавьте текст выпуска под заголовками.")


def _require_filled_template(body, template):
    if body.strip().replace("\r\n", "\n") == template["body"].strip().replace("\r\n", "\n"):
        raise ValueError("Заполните шаблон текстом выпуска.")


def _check_final_text(root, record, prose):
    template, _ = _template_record(root, _id(record["template_id"]), _version(record["template_version"]))
    if record.get("template_revision") and template["revision"] != record["template_revision"]:
        raise storage.ConflictError("Файл использованной версии шаблона изменился. Сверьте его перед сохранением выпуска.")
    _validate_issue_prose(prose)
    _require_filled_template(prose, template)


def _draft_write_intact(record, data):
    line = record["field_lines"].get("draft_write_hash")
    if not line or record.get("editorial_status") != "draft" or record.get("publication_status"):
        return False
    lines = data.splitlines(keepends=True)
    del lines[line - 1]
    return record["draft_write_hash"] == sha256(b"".join(lines)).hexdigest()


def issue_request(root, request_id):
    """Resolve a one-off issue submission even when its response was lost."""
    identifier = _request_id("report-issue", _text(request_id, "Идентификатор запроса", 128, line=True))
    root = Path(root).resolve()
    with storage.vault_lock(root, write=False):
        try:
            path = _issue_path(root, identifier)
        except FileNotFoundError:
            return {"found": False}
        data = path.read_bytes()
        record, _ = storage.parse_record(path, data, kinds=("report_issue",), optional_scalars=ISSUE_FIELDS)
        return {"found": True, "id": identifier, "revision": record["revision"],
                "attempt": record.get("draft_attempt"), "canRevise": _draft_write_intact(record, data)
                and path.parent == root / "Reports"}


def save_issue(root, *, title, body, template_id, template_version, sources=None, series_id=None,
               start=None, end=None, request_id=None, template_revision=None, as_of=None, draft=False,
               draft_attempt=None, retry_revision=None, language=None):
    root = Path(root).resolve()
    if type(draft) is not bool:
        raise ValueError("Для поля draft укажите true или false.")
    title = _text(title, "Название", 180, line=True)
    body = _text(body, "Текст выпуска", 120000)
    _validate_issue_prose(body)
    if start is not None or end is not None or series_id is not None:
        first, last = _day(start), _day(end)
        if first > last:
            raise ValueError("Конец периода должен быть не раньше начала.")
    version = _version(template_version)
    identifier = _request_id("report-issue", request_id)
    if series_id is not None:
        identifier = str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/report-period/{_id(series_id)}/{start}"))
    if draft_attempt is not None:
        _id(draft_attempt)
        if not request_id or series_id is not None:
            raise ValueError("Для повтора разового выпуска нужен идентификатор запроса.")
    if retry_revision is not None and (not draft_attempt or not isinstance(retry_revision, str)
                                       or not re.fullmatch(r"[0-9a-f]{64}", retry_revision)):
        raise ValueError("Для повтора нужна прочитанная ревизия разового выпуска.")
    fingerprint = [title, body, _id(template_id), version, sources or [], series_id, start, end]
    if as_of is not None:
        as_of = _day(as_of).isoformat()
        fingerprint.append(as_of)
    if draft:
        fingerprint.append({"draft": True})
    key = _hash(fingerprint)
    with storage.write_lock(root):
        folder = storage.inside_vault(root, "Reports")
        if not folder.is_dir():
            raise ValueError("В выбранном хранилище нужна папка Reports.")
        _, claimed = issue_catalog(root)
        previous = None
        if claimed.get(identifier):
            path = _issue_path(root, identifier)
            try:
                data = path.read_bytes() if retry_revision else storage.read_header(path)
                old, _ = storage.parse_record(path, data, kinds=("report_issue",), optional_scalars=ISSUE_FIELDS)
            except storage.UnmanagedMarkdown:
                raise storage.ConflictError(f"Этот ID уже записан в {path.relative_to(root)}.")
            if old.get("creation_hash") == key:
                return {**get_issue(root, identifier), "replayed": True}
            if not retry_revision:
                raise storage.ConflictError("Выпуск для этого периода или запроса уже существует с другими данными.")
            if old["revision"] != retry_revision or path.parent != folder or not _draft_write_intact(old, data):
                raise storage.ConflictError("Сохранённый выпуск изменился. Откройте его и сверьте правку.")
            previous = data
        elif retry_revision:
            raise storage.ConflictError("Сохранённый выпуск больше не найден. Проверьте карточку перед повтором.")
        if series_id is not None:
            series = _records(root, SERIES, "report_series", SERIES_FIELDS).get(series_id)
            if series is None:
                raise FileNotFoundError("Серия не найдена.")
            anchor, cadence = _series_schedule(series)
            if series["template_id"] != template_id:
                raise ValueError("Выберите шаблон этой серии.")
            index = _period_index(anchor, cadence, first)
            if last != _boundary(anchor, cadence, index + 1) - timedelta(days=1):
                raise ValueError("Конец периода должен совпадать с календарём серии.")
        selected = _template_record(root, template_id, version, language, template_revision)[0]
        if template_revision is not None and template_revision != selected["revision"]:
            raise storage.ConflictError("Файл выбранной версии шаблона изменился. Проверьте текст перед сохранением.")
        _require_filled_template(body, selected)
        evidence = report_sources.verify(root, sources)
        _freeze_builtin(root, selected)
        template = _template_record(root, template_id, version)[0]
        if template["revision"] != selected["revision"]:
            raise storage.ConflictError("Версия шаблона на диске изменилась во время подготовки выпуска.")
        now = datetime.now(timezone.utc).isoformat()
        fields = {"type": "report_issue", "schema_version": 1, "id": identifier, "title": title,
                  "template_id": template_id, "template_version": version, "template_revision": template["revision"],
                  "created_at": now, "creation_hash": key, "editorial_status": "draft" if draft else "final",
                  **({} if draft else {"finalized_at": now}),
                  **({"as_of": as_of} if as_of is not None else {}),
                  **({"series_id": series_id} if series_id else {}),
                  **({"period_start": start, "period_end": end} if start is not None else {})}
        rendered = _render_issue(root, body, template, evidence, language or storage.vault_language(root))
        if not draft:
            fields["finalized_hash"] = _approval_hash_v2(fields, rendered, evidence)
        if previous is not None:
            fields["created_at"] = old["created_at"]
        if draft_attempt is not None and draft:
            fields["draft_attempt"] = draft_attempt
            fields["draft_write_hash"] = sha256(_bytes(fields, rendered)).hexdigest()
        if previous is not None:
            after_bytes = _bytes(fields, rendered)
            if evidence or state_store.read_state(root, "report_issue", identifier) is not None:
                s_path, s_before, s_after = state_store.prepare_domains(
                    root, "report_issue", identifier, {"sources": evidence}
                )
                tx = [(path, previous, after_bytes)]
                if s_after != s_before:
                    tx.append((s_path, s_before, s_after, path))
                storage.publish_transaction(root, tx)
            else:
                storage.replace_bytes(path, previous, after_bytes)
        else:
            storage.publish_record(root, fields, rendered, kinds={"report_issue": "Reports"})
            if evidence:
                state_store.write_domains(root, "report_issue", identifier, {"sources": evidence})
        return {**get_issue(root, identifier), "replayed": False}


def _issue_path(root, id):
    _id(id)
    matches = [path for path in storage.iter_markdown_paths(root, folders=("Reports",))
               if storage.header_has(storage.read_header(path), b"id:", id)]
    if not matches:
        raise FileNotFoundError("Выпуск не найден.")
    if len(matches) != 1:
        paths = ", ".join(sorted(path.relative_to(root).as_posix() for path in matches))
        raise storage.ConflictError(f"Один ID найден в нескольких файлах отчётов: {paths}.")
    return matches[0]


def _edited_issue_body(record, prose, newline, *, root=None):
    before, appendix, after = record["body"], "", ""
    authored = record["type"] == "report_issue"
    if authored:
        before, appendix, after, _ = _issue_parts(record, root=root)
    previous = (before + after).strip("\r\n").replace("\r\n", "\n").replace("\r", "\n")
    if previous == prose:
        return record["body"]
    prose = prose.replace("\n", newline)
    result = prose + (newline if record["body"].endswith(("\n", "\r")) else "")
    if not authored:
        return result
    _validate_issue_prose(prose)
    # A manual addition can follow the managed appendix. Keep its position
    # if either side is still identifiable in the edited text.
    suffix = after.rstrip("\r\n")
    prefix = before.lstrip("\r\n")
    if appendix and suffix and prose.endswith(suffix) and (prose == suffix or prose[:-len(suffix)].endswith(newline)):
        result = prose[:-len(suffix)] + appendix + after
    elif after.strip() and prefix and prose.startswith(prefix):
        result = prefix + appendix + prose[len(prefix):] + newline
    elif appendix:
        result = prose + newline * 2 + appendix
    visible, kept, tail, _ = _issue_parts({**record, "body": result}, root=root)
    if kept != appendix or (visible + tail).strip("\r\n") != prose:
        raise ValueError("Проверьте границы блоков кода возле раздела оснований выпуска.")
    return result


def _approval_history(header, record, *, root=None):
    if not record.get("finalized_at"):
        return header
    previous = {"finalizedAt": record["finalized_at"]}
    if record.get("finalized_hash"):
        previous["contentHash"] = record["finalized_hash"]
        if _approval_state(record, root=root) == "verified":
            previous["revision"] = record["revision"]
    else:
        previous["approvalState"] = "unknown"
    if record.get("finalized_unavailable"):
        previous["finalizedUnavailable"] = record["finalized_unavailable"]
    newline = storage.header_newline(header)
    lines = header.splitlines(keepends=True)
    _, appendix, _, _ = _issue_parts(record, root=root)
    label = "# Previous approval: " if any(line.startswith(_TEMPLATE_LINK["en"] + "[")
                                          for line in appendix.splitlines()) else "# Предыдущее утверждение: "
    lines.insert(-1, (label + json.dumps(previous, ensure_ascii=False) + newline).encode())
    return b"".join(lines)


def edit_issue(root, id, *, revision, body, sources=None):
    """Update the reviewed prose and, when supplied, the ordered evidence list."""
    root = Path(root).resolve()
    if not isinstance(revision, str) or not revision:
        raise ValueError("Для сохранения нужна прочитанная версия выпуска.")
    body = _text(body, "Текст выпуска", 3 * 1024 * 1024).replace("\r\n", "\n").replace("\r", "\n")
    with storage.write_lock(root):
        path = _issue_path(root, id)
        data = path.read_bytes()
        record, header = storage.parse_record(path, data, kinds=("report_issue", "weekly_review"), optional_scalars=ISSUE_FIELDS)
        if record["id"] != id or record["revision"] != revision:
            raise storage.ConflictError("Выпуск изменился. Перечитайте его перед сохранением.")
        if (record["type"] == "report_issue" and _editorial_status(record, root=root) in ("final", "posted")
                and record.get("template_id") and record.get("template_version")):
            _check_final_text(root, record, body)
        newline = storage.markdown_newline(record["body"], header)
        body = _edited_issue_body(record, body, newline, root=root)
        new_sources = None
        if sources is not None:
            if record["type"] != "report_issue" or _editorial_status(record, root=root) == "posted":
                raise ValueError("Список оснований можно изменить в выпуске по шаблону до публикации.")
            body, new_sources = _edited_sources(root, {**record, "body": body}, sources, newline)
        if (record["type"] == "report_issue" and record.get("editorial_status") == "final"
                and record.get("publication_status") != "posted" and (body != record["body"] or new_sources is not None)):
            header = storage.patch_header(header, record, {"editorial_status": "draft", "finalized_at": None,
                                                           "finalized_unavailable": None, "finalized_hash": None})
            header = _approval_history(header, record, root=root)
        if not header.endswith((b"\n", b"\r")):
            header += newline.encode()
        updated = header + body.encode()
        if new_sources is not None:
            s_path, s_before, s_after = state_store.prepare_domains(
                root, "report_issue", id, {"sources": new_sources}
            )
            tx = [(path, data, updated)]
            if s_after != s_before:
                tx.append((s_path, s_before, s_after, path))
            storage.publish_transaction(root, tx)
        else:
            storage.replace_bytes(path, data, updated)
        return {"id": id, "path": path.relative_to(root).as_posix(), "revision": sha256(updated).hexdigest()}


def finalize_issue(root, id, *, revision, reviewed_unavailable=None):
    """Approve the draft revision the owner read, preserving the issue and its source appendix."""
    root = Path(root).resolve()
    with storage.write_lock(root):
        path = _issue_path(root, id)
        data = path.read_bytes()
        try:
            record, header = storage.parse_record(path, data, kinds=("report_issue",), optional_scalars=ISSUE_FIELDS)
        except storage.UnmanagedMarkdown:
            raise ValueError("Финализировать можно только черновик выпуска по шаблону.")
        if record["id"] != id or record["revision"] != revision:
            raise storage.ConflictError("Выпуск изменился. Перечитайте текст перед финализацией.")
        receipt = {"id": id, "path": path.relative_to(root).as_posix(), "revision": revision}
        status = _editorial_status(record, root=root)
        approval = _approval_state(record, root=root)
        if approval == "verified":
            return {**receipt, "editorialStatus": status, "finalizedAt": record.get("finalized_at")}
        if status != "draft" and approval != "legacy":
            raise ValueError("Финализировать можно выпуск со статусом «Черновик».")
        if reviewed_unavailable is None:
            reviewed_unavailable = []
        if not isinstance(reviewed_unavailable, list) or any(type(i) is not int or i < 1 for i in reviewed_unavailable):
            raise ValueError("Укажите порядковые номера недоступных источников выпуска, начиная с 1.")
        originals = {}
        prose, saved = issue_content(record, root=root)
        _check_final_text(root, record, prose)
        unavailable = [i + 1 for i, source in enumerate(saved)
                       if not report_sources.resolve(root, source, _source_href(id, i), originals=originals)["available"]]
        if unavailable != sorted(reviewed_unavailable):
            raise storage.ConflictError("Доступность источников изменилась. Перечитайте выпуск и сверьте основания.")
        storage.editable_scalar(record, header, "editorial_status")
        if storage.editable_scalar(record, header, "finalized_at") and approval not in ("changed", "legacy"):
            raise ValueError("В черновике уже задано время финализации. Сверьте свойства выпуска.")
        now = datetime.now(timezone.utc).isoformat()
        is_legacy_md = _FOOTER in record["body"] or _SOURCE in record["body"]
        seal = _approval_hash(record, record["body"]) if is_legacy_md else _approval_hash_v2(record, record["body"], saved)
        fields = {"editorial_status": "final", "finalized_at": now, "finalized_hash": seal,
                  "finalized_unavailable": ", ".join(map(str, unavailable)) if unavailable else None}
        updated_header = storage.patch_header(header, record, fields)
        if approval in ("changed", "legacy"):
            updated_header = _approval_history(updated_header, record, root=root)
        updated = updated_header + data[len(header):]
        storage.replace_bytes(path, data, updated)
        return {**receipt, "editorialStatus": "final", "finalizedAt": now, "revision": sha256(updated).hexdigest()}

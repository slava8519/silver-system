"""Read canonical card identities and resolve their current, typed relationships."""

from __future__ import annotations

from collections import defaultdict
from io import BytesIO
import os
from pathlib import Path
import posixpath
import re
from typing import Any, Iterable, Iterator, Mapping, Sequence, cast
from urllib.parse import unquote, urlsplit

from ..core import archive_reader, evidence, linked_facts, project_layout, state_store, storage
from ..planning import api as planning
from ..projects import api as projects
from ..project_records import api as project_records
from ..inbox import api as routing
from ..okr import api as okr_api
from ..people import api as people_api
from ..reports import api as reports
from ..core.markdown_sections import fenced_lines
from ..core.types import Record


_FOLDERS = (*storage.KINDS.values(), "Tasks", "Plans", "People", "Reports",
            reports.TEMPLATES, reports.SERIES)
_FIELDS: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(storage.KINDS, ()),
    "person": (*storage.PERSON_OPTIONAL_SCALARS, "contacts"), "team": storage.TEAM_OPTIONAL_SCALARS,
    "task": planning.TASK_SCALARS,
    "plan": (planning.CYCLE_SEAL,), "objective": ("plan_id",), "key_result": okr_api.KR_FIELDS, "gantt_group": planning.GROUP_FIELDS,
    "report_issue": reports.ISSUE_FIELDS, "report_series": reports.SERIES_FIELDS,
    "weekly_review": ("plan_id",), "report_template": reports.TEMPLATE_FIELDS,
}
_SCOPES: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(storage.KINDS, tuple(storage.KINDS.values())),
    "task": ("Tasks",), "plan": ("Plans",), "person": ("People",), "team": ("People",),
    "key_result": ("Plans/OKR",), "objective": ("Plans/OKR",),
    "gantt_group": (planning.GROUP_FOLDER,),
    "weekly_review": ("Reports",), "report_issue": ("Reports",),
    "report_series": (reports.SERIES,), "report_template": (reports.TEMPLATES,),
}


def _paths(root: Path, report: Any = None) -> Iterator[Path]:
    def unreadable(path: Path) -> None:
        if report is None:
            raise OSError(f"Не удалось прочитать раздел карточек: {path}")
        report.unreadable("record.unreadable", path, 0, "Не удалось прочитать раздел карточек.")

    for folder in _FOLDERS:
        start = root / folder
        try:
            storage.inside_vault(root, folder)
            if not start.exists():
                continue
            if not start.is_dir():
                unreadable(start)
                continue
            for current, dirs, files in os.walk(start, onerror=lambda exc: unreadable(Path(exc.filename))):
                cur_path = Path(current)
                # People.paths excludes hidden names; the general Markdown reader accepts them.
                dirs[:] = sorted(
                    d for d in dirs if not (cur_path / d).is_symlink() and (folder != "People" or not d.startswith("."))
                )
                for name in sorted(files):
                    path = cur_path / name
                    if folder == "People" and name.startswith("."):
                        continue
                    if path.suffix.lower() == ".md" and not path.is_symlink() and path.is_file():
                        yield path
        except (ValueError, OSError):
            unreadable(start)


def _in_scope(root: Path, path: Path, kind: str) -> bool:
    return any(root / folder in path.parents for folder in _SCOPES[kind])


def card_headers(root: Path) -> Iterator[tuple[Path, Record]]:
    """Read just the frontmatter of cards in the same folders used by the integrity check."""
    for path in _paths(root):
        header = storage.read_header(path)
        try:
            record, _ = storage.parse_record(path, header, kinds=_SCOPES)
        except storage.UnmanagedMarkdown:
            continue
        if _in_scope(root, path, record["type"]):
            yield path, record


def _kind(data: bytes) -> str | None:
    """Admit free-form Markdown and foreign schemas alongside managed cards."""
    lines = BytesIO(data)
    if not storage.frontmatter_start(lines.readline()):
        return None
    fields: dict[bytes, bytes] = {}
    types: list[bytes] = []
    for line in lines:
        if line.rstrip(b"\r\n") in (b"---", b"..."):
            break
        key, sep, raw = line.partition(b":")
        if sep and key in (b"type", b"id", b"schema_version"):
            fields[key] = raw
        if sep and key == b"type":
            types.append(raw)
    if b"id" not in fields and b"schema_version" not in fields:
        return None  # YAML "type: note" occurs in ordinary Obsidian frontmatter too.
    for raw in types:
        value = storage.parse_scalar(raw.decode())
        if value in _FIELDS:
            return value
    if b"id" in fields and b"schema_version" in fields and not fields.get(b"type", b"").strip():
        raise ValueError("Отсутствует тип карточки.")
    return None


def _header_problem(data: bytes) -> tuple[int, str]:
    fields: dict[str, str] = {}
    lines = BytesIO(data)
    next(lines, None)
    for number, raw in enumerate(lines, 2):
        if raw.rstrip(b"\r\n") in (b"---", b"..."):
            break
        key, sep, value = raw.partition(b":")
        if not sep or key not in (b"type", b"id", b"title", b"schema_version"):
            continue
        name = key.decode("ascii")
        if name in fields:
            return number, f"Поле {name} повторяется в YAML-шапке."
        try:
            fields[name] = storage.parse_scalar(value.decode())
        except ValueError:
            return number, f"Не удалось прочитать поле {name} в YAML-шапке."
        if not fields[name].strip():
            return number, f"В YAML-шапке оставлено пустое поле {name}."
        if name == "schema_version" and fields[name] != "1":
            return number, storage.schema_version_error(fields[name])
    else:
        return 1, "В начале карточки отсутствует закрывающая граница YAML-шапки."
    for name in ("type", "id", "title", "schema_version"):
        if name not in fields:
            return 1, f"В YAML-шапке карточки отсутствует поле {name}."
    return 1, "Проверьте формат полей карточки и кодировку UTF-8."


_ARCHIVE_LINK = re.compile(
    r'''(?<!\\)\[(?:\\.|[^\[\]\\])*\]\(\s*(?:<([^>]+)>|([^()\s]+))(?:\s+(?:"[^"]*"|'[^']*'))?\s*\)'''
    r"|(?<!\\)\[\[([^|#\]]+)(?:#[^|\]]*)?(?:\|[^\]]*)?\]\]"
)
_INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)")


def _archive_references(root: Path, path: Path, data: bytes) -> Iterator[tuple[Path, int, str]]:
    if b"ProjectHistory/" not in data and b"DirectionHistory/" not in data:
        return
    lines = data.decode("utf-8", errors="replace").splitlines()
    protected, _ = fenced_lines(lines, comments=True)
    seen: set[str] = set()
    for i, line in enumerate(lines):
        if i in protected or ("ProjectHistory/" not in line and "DirectionHistory/" not in line):
            continue
        for match in _ARCHIVE_LINK.finditer(_INLINE_CODE.sub("", line)):
            wiki = match[3]
            if wiki:
                name = wiki.strip().removesuffix(".md") + ".md"
                base = path.parent.relative_to(root) if name.startswith(("./", "../")) else Path()
            else:
                try:
                    url = urlsplit(match[1] or match[2])
                except ValueError:
                    continue
                if url.scheme or url.netloc or url.path.startswith("/"):
                    continue
                name = unquote(url.path)
                base = path.parent.relative_to(root)
            target = posixpath.normpath((base / name).as_posix())
            if archive_reader.archive_path(target) and target not in seen:
                seen.add(target)
                yield path, i + 1, target


def _check_sources(
    root: Path, path: Path, source_lines: Iterable[tuple[int, Mapping[str, Any]]], report: Any,
    *, prefix: str = "okr", subject: str = "измерения КР", allow_originals: bool = False,
) -> None:
    records: dict[Path, Any] = {}
    for number, source in source_lines:
        location = f'{source["path"]}, строка {source["line"]}'
        try:
            if allow_originals and prefix in ("okr", "readiness", "resolution"):
                okr_api.resolve_observation_source(root, source, records=records)
            else:
                evidence.resolve_source(root, source, records=records, allow_originals=allow_originals)
        except (FileNotFoundError, ValueError):
            report.add(
                f"{prefix}.source_unavailable", path, number,
                f"Не удалось подтвердить цитату {subject}. Проверьте {location}.",
            )
        except OSError:
            report.unreadable(
                f"{prefix}.source_unreadable", path, number,
                f"Не удалось прочитать основание {subject}: {location}.",
            )


def _unresolved_section_links(
    root: Path, path: Path, record: Mapping[str, Any], heading: str, allowed_kinds: tuple[str, ...],
) -> Iterator[tuple[int, str]]:
    """Yield (line_no, norm_rel) for relative links inside `heading` that don't resolve to a live card."""
    lines = record["body"].splitlines()
    window = people_api.link_sections.section_window(lines, heading)
    if window is None:
        return
    _, body_start, end = window
    code, _ = fenced_lines([line.rstrip("\r\n") for line in lines], comments=False)
    for i in range(body_start, end):
        if i in code or not lines[i].strip():
            continue
        for _, _, norm in people_api.link_sections.extract_line_links(root, path.parent, lines[i]):
            if norm.startswith("People/") and people_api.link_sections.read_card_id(root, norm, allowed_kinds) is None:
                yield int(record["body_start"]) + i, norm


def _plan_or_kr_body_links(
    root: Path, record: Mapping[str, Any], path: Path, report: Any, relative: str, lines: list[str], base: int,
) -> Iterator[tuple[str, str, int]]:
    kind = record["type"]
    if kind == "plan":
        project_records.events_for(root, record, relative)
        refs, broken = planning.report_integrity(root, record["id"])
        for relative_report in broken:
            report.add("gantt.snapshot", root / relative_report, 0, "Снимок отчёта отсутствует или изменён.")
        closed = planning.closed_metadata(record)
        if closed:
            planning.frozen_rows(record, closed)
            return
        okr_api.metric_bindings(root, record["id"])
        histories = okr_api.outcome_events(root, record["id"])
        refs.extend(ref for entries in histories.values() for ref in entries[-1]["sources"])
        _check_sources(root, path, ((0, ref) for ref in refs), report, prefix="gantt",
                       subject="отчёта или результата", allow_originals=True)
        planning.decisions(record, root=root)
        planning.check_parents(planning.parent_links(record["body"], root=root, plan_id=record["id"]))
    task_ids, task_lines, _, _ = planning.membership_lines(
        record["body"], root=root, record=record, card_path=path
    )
    for identifier in task_ids:
        yield identifier, "task", base + int(task_lines.get(identifier, 0))
    if kind == "plan":
        projects, _ = project_records.read_members(lines, root=root, plan=record, card_path=path)
    else:
        projects, _, _ = okr_api.context_project_rows(root, record, card_path=path)
    for identifier, (index, _) in projects.items():
        yield identifier, "project", base + max(int(index), 0)
    if kind == "key_result":
        rows, _ = okr_api.read_ledger(record, root=root)
        source_lines = [(0 if i is None else base + int(i), row["source"]) for i, row in rows]
        okr_api.read_criteria(record, root=root, source_lines=source_lines)
        okr_api.read_weights(record, root=root)
        _check_sources(root, path, source_lines, report, allow_originals=True)


def _task_body_links(
    root: Path, record: Mapping[str, Any], path: Path, report: Any, relative: str, base: int,
) -> Iterator[tuple[str, str, int]]:
    for identifier, index in planning.predecessor_section(record, root=root)[1].items():
        yield identifier, "task", base + max(int(index), 0)
    for key in ("start", "baseline", "due", "forecast", "completed"):
        val = record.get(key)
        if val and storage.iso_date(str(val)) is None:
            report.add("record.date", path, record["field_lines"][key], f"Укажите существующую календарную дату в поле {key}.")
    start, due = (storage.iso_date(str(record[k])) if record.get(k) else None for k in ("start", "due"))
    if start and due and start > due:
        report.add("record.date", path, record["field_lines"]["due"], "Согласованный срок раньше начала работы.")
    planning.row_fields(record, all_entries=True, root=root)
    planning.read_history(record, relative, root=root)
    planning.dependency_history(record, relative, root=root)
    completion_sources = (
        (change["line"], source) for change in planning.schedule_history(record, relative, root=root)
        if change["field"] == "completed" for source in change["sources"]
    )
    _check_sources(root, path, completion_sources, report, prefix="completion", subject="завершения задачи", allow_originals=True)
    readings = okr_api.read_readings(record, root=root)
    _check_sources(
        root, path, ((row["line"], row["source"]) for row in readings if row["source"]),
        report, prefix="readiness", subject="готовности задачи", allow_originals=True,
    )
    if record.get("resolution") is not None:
        try:
            storage.validate_resolution(record["resolution"])
        except ValueError as error:
            report.add("record.resolution", path, record["field_lines"].get("resolution"), str(error))
    present_res, raw_res = state_store.get_domain(root, "task", record["id"], "resolution")
    if present_res and raw_res is not None:
        res_entry = okr_api.validate_resolution_state(raw_res, state_store.relative_path(root, "task", record["id"]))
        if res_entry.get("source"):
            _check_sources(root, path, ((0, res_entry["source"]),), report, prefix="resolution", subject="закрытия задачи", allow_originals=True)


def _person_body_links(
    root: Path, record: Mapping[str, Any], path: Path, report: Any, base: int, org_ctx: dict[str, Any] | None,
) -> Iterator[tuple[str, str, int]]:
    if record.get("status") is not None:
        try:
            storage.validate_person_status(record["status"])
        except ValueError as error:
            report.add("record.status", path, record["field_lines"].get("status", 1), str(error))
    if record.get("contacts") is not None:
        try:
            storage.validate_contacts(record["contacts"])
        except ValueError as error:
            report.add("record.contacts", path, record["field_lines"].get("contacts", 1), str(error))
    mgr_id, mgr_idx, _ = people_api.read_person_manager(root, path, record)
    if mgr_id is not None:
        mgr_line = base + max(mgr_idx if mgr_idx is not None else 0, 0)
        if mgr_id == record["id"]:
            report.add("org.self_manager", path, mgr_line, "Человек не может быть собственным руководителем.")
        else:
            yield mgr_id, "person", mgr_line
    else:
        for uline, unorm in _unresolved_section_links(root, path, record, people_api.MANAGER_HEADING, ("person",)):
            report.add("record.reference", path, uline, f"Не удалось найти карточку руководителя по ссылке {unorm}.")
    if org_ctx is not None:
        org_ctx["person_status"][record["id"]] = (record.get("status") or "active", record["title"])
    for fact in people_api.parse_facts(record, root=root).values():
        report.fact_source(path, fact)
        yield fact["direction"], "direction", fact["cardLine"] - 1


def _team_body_links(
    root: Path, record: Mapping[str, Any], path: Path, report: Any, base: int, org_ctx: dict[str, Any] | None,
) -> Iterator[tuple[str, str, int]]:
    if record.get("group_kind") is not None:
        try:
            storage.validate_group_kind(record["group_kind"])
        except ValueError as error:
            report.add("record.group_kind", path, record["field_lines"].get("group_kind", 1), str(error))
    if record.get("status") is not None:
        try:
            storage.validate_team_status(record["status"])
        except ValueError as error:
            report.add("record.status", path, record["field_lines"].get("status", 1), str(error))
    parent_id, parent_idx, _, _ = people_api.read_group_parent(root, path, record)
    if parent_id is not None:
        p_line = base + max(parent_idx if parent_idx is not None else 0, 0)
        yield parent_id, "team", p_line
        if org_ctx is not None:
            org_ctx["team_parents"][record["id"]] = (parent_id, path, p_line)
    else:
        for uline, unorm in _unresolved_section_links(root, path, record, people_api.PARENT_HEADING, ("team",)):
            report.add("record.reference", path, uline, f"Не удалось найти родительское подразделение по ссылке {unorm}.")
    leads, _ = people_api.read_group_leads(root, path, record)
    resolved_lead_lines = {base + max(idx, 0) for _, idx in leads.values() if idx >= 0}
    for uline, unorm in _unresolved_section_links(root, path, record, people_api.LEADS_HEADING, ("person",)):
        if uline not in resolved_lead_lines:
            report.add("record.reference", path, uline, f"Не удалось найти руководителя по ссылке {unorm}.")
    lead_entries: list[tuple[str, int]] = []
    for identifier, index in leads.values():
        lead_line = base + max(index, 0)
        yield identifier, "person", lead_line
        lead_entries.append((identifier, lead_line))
    if org_ctx is not None:
        org_ctx["team_leads"].append((record["id"], record.get("status") or "active", path, lead_entries))
    members, _ = people_api.read_group_links(root, path, record)
    for identifier, index in members.values():
        yield identifier, "person", base + max(index, 0)


def _direction_or_project_body_links(
    root: Path, record: Mapping[str, Any], path: Path, report: Any, declared_archives: set[str],
) -> None:
    kind = record["type"]
    project_layout.parse_layout(record, strict=True, root=root)
    present_entries, raw_entries = state_store.get_domain(root, kind, record["id"], "entries")
    if present_entries:
        project_layout.validate_entries(raw_entries)
    if kind == "project":
        present_refresh, raw_refresh = state_store.get_domain(root, "project", record["id"], "refreshState")
        if present_refresh:
            projects.validate_state(raw_refresh)
        if record.get("resolution") is not None:
            try:
                storage.validate_resolution(record["resolution"])
            except ValueError as error:
                report.add("record.resolution", path, record["field_lines"].get("resolution"), str(error))
        present_res, raw_res = state_store.get_domain(root, "project", record["id"], "resolution")
        if present_res and raw_res is not None:
            res_entry = okr_api.validate_resolution_state(raw_res, state_store.relative_path(root, "project", record["id"]))
            if res_entry.get("source"):
                _check_sources(root, path, ((0, res_entry["source"]),), report, prefix="resolution", subject="закрытия проекта", allow_originals=True)
    present_applied, raw_applied = state_store.get_domain(root, kind, record["id"], "appliedInboxEvents")
    if present_applied:
        routing.validate_applied_inbox_events(raw_applied)
    present_brief, raw_brief = state_store.get_domain(root, kind, record["id"], "briefHistory")
    if present_brief:
        project_records.validate_brief_history(raw_brief)
    for relative_archive in archive_reader.pointers(record, root=root):
        declared_archives.add(relative_archive)
        try:
            archived = archive_reader.read_path(root, relative_archive, owner=(path, record))
            project_layout.parse_layout(archived, strict=True)
        except (ValueError, OSError) as error:
            report.add("project.archive", path, 0, f"Не удалось проверить архив {relative_archive}: {error}")
    if kind == "project":
        start, due = (storage.iso_date(str(record[k])) if record.get(k) else None for k in ("project_start", "due"))
        if start and due and start > due:
            report.add("record.date", path, record["field_lines"]["due"], "Согласованный срок раньше начала проекта.")


def _body_links(
    root: Path, record: Mapping[str, Any], path: Path, report: Any, declared_archives: set[str],
    *, org_ctx: dict[str, Any] | None = None,
) -> Iterator[tuple[str, str, int]]:
    """Yield (stable ID, expected kind, one-based source line)."""
    kind, base = record["type"], record["body_start"]
    relative = path.relative_to(root).as_posix()
    lines = record["body"].splitlines()
    if kind in ("plan", "objective", "key_result", "gantt_group"):
        planning.row_fields(record, all_entries=True, root=root)
    if kind in ("objective", "key_result", "task"):
        okr_api.wording_history(record, root=root)
    if kind in ("plan", "key_result"):
        yield from _plan_or_kr_body_links(root, record, path, report, relative, lines, base)
    elif kind == "task":
        yield from _task_body_links(root, record, path, report, relative, base)
    elif kind == "person":
        yield from _person_body_links(root, record, path, report, base, org_ctx)
    elif kind == "team":
        yield from _team_body_links(root, record, path, report, base, org_ctx)
    elif kind in ("direction", "project"):
        _direction_or_project_body_links(root, record, path, report, declared_archives)


def _check_state_files(root: Path, report: Any, identities: Mapping[str, Sequence[tuple[Path, int, str]]]) -> None:
    """Validate structured JSON state files under Settings/State/."""
    from ..personalization.api import check as check_preferences

    # This check must still run when only an orphan Markdown card survives.
    # Do not publish IDs, file names or preferred values in the shared report.
    for code in sorted(set(check_preferences(root))):
        report.add(f"personalization.{code}", root / "Settings", 0,
                   "Проверьте настройки в разделе «Персонализация».")
    base = root / state_store.STATE_DIR
    try:
        storage.inside_vault(root, state_store.STATE_DIR)
    except ValueError:
        report.unreadable("state.unreadable", base, 0, "Раздел структурированного состояния недоступен.")
        return
    if not base.exists():
        return
    if base.is_symlink() or not base.is_dir():
        report.unreadable("state.unreadable", base, 0, "Раздел структурированного состояния недоступен.")
        return
    for kind, state_path in state_store.iter_state_files(root):
        try:
            raw = state_path.read_bytes()
        except OSError:
            report.unreadable("state.unreadable", state_path, 0, "Не удалось прочитать файл структурированного состояния.")
            continue
        try:
            if kind == "card_question":
                routing.parse_card_question(root, state_path, raw)
                continue
            data = state_store.parse_state(root, state_path, raw, expected_kind=kind)
            if "linkedFacts" in data:
                linked_facts.validate_bindings(data["linkedFacts"])
        except storage.ConflictError as error:
            report.add("state.structure", state_path, 0, str(error))
            continue
        if kind == "owner":
            owner_file = storage.inside_vault(root, people_api.OWNER_PROFILE_PATH)
            if data["id"] != "profile" or not owner_file.is_file():
                report.add("state.orphan", state_path, 0, "Не найден профиль владельца для файла структурированного состояния.")
            continue
        if kind == "capture":  # A request outlives its Inbox path.
            continue
        if kind == "receipt":
            receipt_file = storage.inside_vault(root, f"Sources/Processed/{data['id']}.md")
            if not receipt_file.is_file():
                report.add("state.orphan", state_path, 0, "Не найдена квитанция для файла структурированного состояния.")
            continue
        matches = identities.get(data["id"], ())
        if not any(found == kind for _, _, found in matches):
            report.add("state.orphan", state_path, 0, "Не найдена карточка для файла структурированного состояния.")


_REFS: dict[str, dict[str, str]] = {
    "note": {"direction": "direction"}, "project": {"direction": "direction"},
    "task": {"direction": "direction", "project": "project"},
    "key_result": {"direction": "direction", "objective_id": "objective"},
    "objective": {"plan_id": "plan", "direction": "direction"},
    "gantt_group": {"plan_id": "plan"},
    "report_issue": {"series_id": "report_series"},
}


def _owner(root: Path, report: Any, links: list[tuple[Path, int, str, str]]) -> None:
    path = root / people_api.OWNER_PROFILE_PATH
    try:
        storage.inside_vault(root, people_api.OWNER_PROFILE_PATH)
        if path.exists():
            if not path.is_file():
                raise OSError("Недоступен файл профиля.")
            refs, _ = people_api.read_owner_links(root, path, path.read_text(encoding="utf-8").splitlines())
            for field, (identifier, index) in refs.items():
                links.append((path, index + 1, identifier, "person" if field == "owner" else "team"))
    except OSError:
        report.unreadable("record.unreadable", path, 1, "Не удалось прочитать профиль владельца.")
    except ValueError:
        if path.is_symlink() or path.parent.is_symlink():
            report.unreadable("record.unreadable", path, 1, "Профиль недоступен по обычному пути хранилища.")
        else:
            report.add("record.structure", path, 1, "Проверьте разметку связей профиля владельца.")


def check_records(root: Path, report: Any, *, coverage: dict[str, int] | None = None) -> int:
    """Inspect every declared card; retain only identities and link coordinates between files."""
    identities: defaultdict[str, list[tuple[Path, int, str]]] = defaultdict(list)
    external_ids: defaultdict[tuple[str, str], list[tuple[Path, int]]] = defaultdict(list)
    links: list[tuple[Path, int, str, str]] = []
    template_versions: dict[tuple[Any, Any], str] = {}
    issue_templates: list[tuple[Path, int, tuple[Any, Any], Any]] = []
    archive_links: list[tuple[Path, int, str]] = []
    declared_archives: set[str] = set()
    org_ctx: dict[str, Any] = {"person_status": {}, "team_parents": {}, "team_leads": []}
    checked = 0
    audit = reports.ReportAudit(root)
    for path in _paths(root, report):
        try:
            data = path.read_bytes()
        except OSError:
            report.unreadable("record.unreadable", path, 1, "Не удалось прочитать файл карточки.")
            continue
        archive_links.extend(_archive_references(root, path, data))
        kind = None
        try:
            kind = _kind(data)
            if kind is None:
                continue
            if kind == "key_result":
                record, _ = okr_api.parse_key_result(path, data)
            else:
                record, _ = storage.parse_record(path, data, kinds=(kind,), optional_scalars=_FIELDS[kind])
            if not people_api.is_single_line(record["id"]) or not record["title"].strip():
                raise ValueError("Проверьте ID и название.")
        except (ValueError, TypeError, AttributeError):
            checked += 1
            if kind == "report_issue":
                audit.counts["skippedReports"] += 1
            line, message = _header_problem(data)
            report.add("record.header", path, line, message)
            continue
        checked += 1
        if not _in_scope(root, path, kind):
            if kind == "report_issue":
                audit.counts["skippedReports"] += 1
            report.add(
                "record.location", path, record["field_lines"]["type"],
                "Такую карточку приложение ищет в " + " / ".join(_SCOPES[kind]) + ".",
            )
            continue
        identifier = record["id"]
        rec_map = cast("Mapping[str, Any]", record)
        if kind == "report_template":
            # Versions of the same template intentionally share an ID.
            try:
                expected_path = reports.template_path(root, identifier, rec_map.get("version"))
                if path != expected_path:
                    raise ValueError("Путь версии шаблона.")
                template_versions[(identifier, rec_map["version"])] = record["revision"]
            except ValueError:
                report.add(
                    "record.template_version", path, record["field_lines"].get("version", 1),
                    "Проверьте ID, номер версии шаблона и имя его файла.",
                )
            continue
        if kind == "report_issue":
            issue_templates.append((
                path, record["field_lines"].get("template_version", 1),
                (rec_map.get("template_id"), rec_map.get("template_version")), rec_map.get("template_revision"),
            ))
        identities[identifier].append((path, record["field_lines"]["id"], kind))
        ext_id = record.get("external_id")
        if kind in ("person", "team") and isinstance(ext_id, str) and ext_id:
            external_ids[(kind, ext_id)].append((path, record["field_lines"].get("external_id", 1)))
        report.record_id(kind, identifier)
        for field, target in _REFS.get(kind, {}).items():
            ref_val = rec_map.get(field)
            if ref_val:
                links.append((path, record["field_lines"][field], str(ref_val), target))
            elif kind == "objective":
                report.add("record.header", path, record["field_lines"].get(field, 1), f"В карточке цели требуется поле {field}.")
        try:
            if kind == "report_issue":
                for code, number, reason in audit.inspect(record):
                    report.add(code, path, number, reason)
            for target, expected, line in _body_links(root, record, path, report, declared_archives, org_ctx=org_ctx):
                links.append((path, line, target, expected))
        except OSError:
            report.unreadable("record.unreadable", path, 0, "Не удалось прочитать состояние карточки.")
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError) as error:
            # The parser can embed private text in its error; publish only a known coordinate.
            coordinate = re.search(r"строк(?:а|е) (\d+)\.", str(error))
            line = int(coordinate[1]) if coordinate else min(record["body_start"], len(data.splitlines()))
            report.add("record.structure", path, line, "Проверьте служебные разделы и разметку в теле карточки.")
    _owner(root, report, links)
    _check_state_files(root, report, identities)
    for path, line, target in archive_links:
        if target not in declared_archives:
            report.add("project.archive", path, line, f"В карточке проекта отсутствует служебная ссылка на квартальный архив {target}.")
    for path, line, template, expected_revision in issue_templates:
        revision = template_versions.get(template)
        if revision is None:
            report.add("record.template_version", path, line, "Не найдена сохранённая версия шаблона выпуска.")
        elif expected_revision and expected_revision != revision:
            report.add("record.template_version", path, line, "Содержимое сохранённой версии шаблона изменилось.")
    for entries in identities.values():
        if len(entries) < 2:
            continue
        for i, (path, line, _) in enumerate(entries):
            other = entries[1 if i == 0 else 0][0].relative_to(root).as_posix()
            report.add("record.duplicate_id", path, line, f"Этот ID также записан в {other}.")
    for (ext_kind, ext_val), ext_entries in external_ids.items():
        if len(ext_entries) < 2:
            continue
        for i, (path, line) in enumerate(ext_entries):
            other = ext_entries[1 if i == 0 else 0][0].relative_to(root).as_posix()
            report.add("record.duplicate_external_id", path, line, f"Повторяющийся external_id «{ext_val}» ({ext_kind}) также указан в {other}.")
    parent_map = {tid: p_info[0] for tid, p_info in org_ctx["team_parents"].items()}
    for tid, (parent_id, t_path, t_line) in org_ctx["team_parents"].items():
        try:
            people_api.check_parent_cycle(parent_map, tid, parent_id)
        except ValueError:
            report.add("org.parent_cycle", t_path, t_line, "Обнаружен цикл в подчинении подразделений.")
    for _, t_status, t_path, lead_entries in org_ctx["team_leads"]:
        if t_status == "archived":
            continue
        for lead_id, lead_line in lead_entries:
            p_info = org_ctx["person_status"].get(lead_id)
            if p_info and p_info[0] == "inactive":
                report.warn("org.inactive_lead", t_path, lead_line, f"Руководитель активного подразделения имеет статус inactive ({p_info[1]}).")
    for path, line, target, kind in links:
        matches = identities.get(target, ())
        if not matches or not any(found == kind for _, _, found in matches):
            report.add("record.reference", path, line, f"По указанному ID не найдена карточка типа {kind}.")
    if coverage is not None:
        coverage.update(audit.counts)
    return checked

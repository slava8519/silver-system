"""Read canonical card identities and resolve their current, typed relationships."""

from __future__ import annotations

from collections import defaultdict
from io import BytesIO
import os
from pathlib import Path
from typing import Any, Iterator, Mapping, cast

from ..core import storage
from ..core.types import PLAN_SCALARS, Record
from ..okr import api as okr_api
from ..people import api as people_api
from ..planning import api as planning
from ..reports import api as reports
from . import check_record_links as record_links
from . import state_sync


_FOLDERS = (*storage.KINDS.values(), "Tasks", "Plans", "People", "Reports",
            reports.TEMPLATES, reports.SERIES)
_FIELDS: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(storage.KINDS, ()),
    "person": (*storage.PERSON_OPTIONAL_SCALARS, "contacts"), "team": storage.TEAM_OPTIONAL_SCALARS,
    "task": planning.TASK_SCALARS,
    "plan": PLAN_SCALARS, "objective": ("plan_id",), "key_result": okr_api.KR_FIELDS, "gantt_group": planning.GROUP_FIELDS,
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
_REFS: dict[str, dict[str, str]] = {
    "note": {"direction": "direction"}, "project": {"direction": "direction"},
    "task": {"direction": "direction", "project": "project"},
    "key_result": {"direction": "direction", "objective_id": "objective"},
    "objective": {"plan_id": "plan", "direction": "direction"},
    "gantt_group": {"plan_id": "plan"},
    "report_issue": {"series_id": "report_series"},
}


def _paths(root: Path, report: Any = None, *, unreadable_folders: set[str] | None = None) -> Iterator[Path]:
    def unreadable(path: Path, folder: str) -> None:
        if unreadable_folders is not None:
            unreadable_folders.add(folder)
        if report is None:
            raise OSError(f"Не удалось прочитать раздел карточек: {path}")
        state_sync.emit_finding(
            report, "unreadable", "record.unreadable", path, 0,
            "Не удалось прочитать раздел карточек.",
            group=f"cards:unreadable:{folder}", area="cards",
        )

    for folder in _FOLDERS:
        start = root / folder
        try:
            storage.inside_vault(root, folder)
            if not start.exists():
                continue
            if not start.is_dir():
                unreadable(start, folder)
                continue
            def on_walk_error(exc: OSError, fld: str = folder) -> None:
                unreadable(Path(exc.filename), fld)
            for current, dirs, files in os.walk(start, onerror=on_walk_error):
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
            unreadable(start, folder)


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


def _error_line(error: BaseException, record: Mapping[str, Any], data: bytes) -> int:
    raw_line = getattr(error, "line", None)
    if raw_line is None and error.__cause__ is not None:
        raw_line = getattr(error.__cause__, "line", None)
    if type(raw_line) is int and raw_line >= 1:
        return raw_line
    return min(record["body_start"], len(data.splitlines()))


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
    live_records: dict[tuple[str, str], tuple[Path, Mapping[str, Any]]] = {}
    unreadable_folders: set[str] = set()
    unreadable_kinds: set[str] = set()
    report_evidence_issues: set[str] = set()
    plan_seal_issues: set[str] = set()
    checked = 0
    audit = reports.ReportAudit(root)
    for path in _paths(root, report, unreadable_folders=unreadable_folders):
        try:
            data = path.read_bytes()
        except OSError:
            unreadable_kinds.add("cards")
            state_sync.emit_finding(
                report, "unreadable", "record.unreadable", path, 1,
                "Не удалось прочитать файл карточки.",
                group=f"cards:unreadable:{path.relative_to(root).as_posix()}", area="cards",
            )
            continue
        archive_links.extend(record_links.archive_references(root, path, data))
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
        live_records[(kind, identifier)] = (path, record)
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
                    if code == "report.evidence":
                        report_evidence_issues.add(identifier)
                    state_sync.emit_finding(
                        report, "error", code, path, number, reason,
                        group=f"entity:report_issue:{identifier}",
                    )
            for target, expected, line in record_links.body_links(
                root, record, path, report, declared_archives, org_ctx=org_ctx
            ):
                links.append((path, line, target, expected))
        except OSError:
            unreadable_kinds.add(kind)
            state_sync.emit_finding(
                report, "unreadable", "record.unreadable", path, 0,
                "Не удалось прочитать состояние карточки.",
                group=f"entity:{kind}:{identifier}", area="cards",
            )
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError) as error:
            if kind == "plan" and planning.CYCLE_SEAL in record["field_lines"]:
                plan_seal_issues.add(identifier)
            # The parser can embed private text in its error; publish only a structured line coordinate.
            line = _error_line(error, record, data)
            state_sync.emit_finding(
                report, "error", "record.structure", path, line,
                "Проверьте служебные разделы и разметку в теле карточки.",
                group=f"entity:{kind}:{identifier}",
            )
    for folder in unreadable_folders:
        for scope_kind, scope_dirs in _SCOPES.items():
            if folder in scope_dirs:
                unreadable_kinds.add(scope_kind)
    if not record_links.check_owner_links(root, report, links):
        unreadable_kinds.add("owner")
    record_links.check_state_files(
        root, report, identities,
        live_records=live_records,
        unreadable_kinds=unreadable_kinds,
        report_evidence_issues=report_evidence_issues,
        plan_seal_issues=plan_seal_issues,
    )
    record_links.finalize_collected_checks(
        root, report,
        identities=identities,
        external_ids=external_ids,
        links=links,
        template_versions=template_versions,
        issue_templates=issue_templates,
        archive_links=archive_links,
        declared_archives=declared_archives,
        org_ctx=org_ctx,
    )
    if coverage is not None:
        coverage.update(audit.counts)
    return checked

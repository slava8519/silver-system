"""Read-only catalog, publication comparison and source resolution."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Any
import unicodedata
from urllib.parse import quote

from ..core import state_store, storage
from ..core.types import Record
from . import report_sources
from .report_formats import (ISSUE_FIELDS, Row, Result, Sources, catalog_records, checked_id, checked_text,
                             content_hash, page_of, require_fields, resolve_report_template_target,
                             template_path, version_number)
from .report_content import approval_state, editorial_status, issue_content, review_evidence
from .weekly_report import issue_catalog, legacy_snapshot_links


def _issue_summary(row: Row, *, root: Path | None = None) -> Result:
    require_fields(row, ("template_id", "template_version"))
    status = editorial_status(row, root=root)
    approval = approval_state(row, root=root)
    return {"id": row["id"], "title": row["title"], "kind": "report_issue", "path": row["path"],
            "templateId": row["template_id"], "templateVersion": version_number(row["template_version"]),
            "seriesId": row.get("series_id"), "start": row.get("period_start"), "end": row.get("period_end"),
            "createdAt": row.get("created_at"), "asOf": row.get("as_of"),
            **({"editorialStatus": status} if status else {}),
            **({"approvalState": approval} if approval in ("changed", "legacy") else {}),
            **({"previousFinalizedAt" if approval == "changed" else "finalizedAt": row["finalized_at"]}
               if row.get("finalized_at") else {}),
            **({"releaseDate": row["release_date"]} if row.get("release_date") else {})}


def _publication_copy(root: Path, row: Row, body: str, sources: Sources, *, detail: bool = False) -> Result:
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
        data = "\n".join(report_sources.publication_lines(root, path)).encode()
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


def _legacy_summary(row: Row) -> Result:
    return {**row, "kind": "weekly_review", "templateId": None, "templateVersion": None, "seriesId": None,
            "createdAt": row.get("closedAt"), "asOf": None}


def list_issues(root: Path | str, *, series_id: str | None = None, match: str | None = None,
                status: str | None = None, limit: int = 20, offset: int = 0) -> Result:
    root = Path(root).resolve()
    if status not in (None, "draft", "final", "posted"):
        raise ValueError("Неизвестный статус выпуска.")
    term = checked_text(match, "Поиск по названию", 180, line=True, required=False).casefold() if match is not None else ""
    with storage.vault_lock(root, write=False):
        warnings: list[Result] = []
        rows = catalog_records(root, "Reports", "report_issue", ISSUE_FIELDS, by_path=True, warnings=warnings, approvals=True)
        legacy, claimed = issue_catalog(root)
        for row in rows.values():
            claimed[row["id"]].add(row["path"])
        conflicts = [{"id": key, "paths": sorted(paths)} for key, paths in sorted(claimed.items()) if len(paths) > 1]
        items = []
        for row in rows.values():
            if len(claimed[row["id"]]) != 1 or (series_id is not None and row.get("series_id") != series_id):
                continue
            try:
                item = _issue_summary(row, root=root)
                try:
                    warning = review_evidence(root, row).warning
                except (ValueError, OSError):
                    warning = "Не удалось прочитать основания выпуска. Сверьте Markdown и файл состояния."
                if warning:
                    item["evidenceWarning"] = warning
                    warnings.append({"path": row["path"], "reason": warning})
                items.append(item)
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
        page = page_of(items, limit, offset)
        for item in page["items"]:
            if item.get("editorialStatus") != "posted":
                continue
            item["publicationState"] = "unknown"
            row = rows[item["path"]]
            if row.get("published_source") or row.get("source_path"):
                try:
                    body, sources = issue_content(row, root=root)
                    item.update(_publication_copy(root, row, body, sources))
                except (ValueError, OSError):
                    warnings.append({"path": item["path"], "reason": "Не удалось сверить редакцию выпуска."})
        if conflicts:
            page.update(conflictCount=len(conflicts), conflicts=conflicts[:limit])
        if warnings:
            page.update(warningCount=len(warnings), warnings=warnings[:limit])
        return page


def _extract_issue(root: Path, id: str) -> tuple[Result, Sources]:
    path = issue_path(root, id)
    data = storage.read_version(path, storage.previous_versions(root))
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
    review = review_evidence(root, record)
    body, saved = review.prose, review.sources
    state_store.apply_revision(root, record, state_bytes=review.raw_state)
    return {**_issue_summary({**record, "path": path.relative_to(root).as_posix()}, root=root), "body": body,
            **_publication_copy(root, record, body, saved, detail=True),
            **({"evidenceWarning": review.warning} if review.warning else {}),
            **({"finalizedUnavailable": record.get("finalized_unavailable")} if record.get("finalized_unavailable") and editorial_status(record, root=root) == "final" else {}),
            "revision": record["revision"], "templateRevision": record.get("template_revision")}, saved


def source_href(identifier: str, index: int) -> str:
    return f"/report-source/{quote(identifier, safe='')}?index={index}#cited-line"


def get_issue(root: Path | str, id: str) -> Result:
    root = Path(root).resolve()
    with storage.vault_lock(root, write=False):
        issue, saved = _extract_issue(root, id)
        originals: dict[Path, Any] = {}
        issue["sources"] = [{**report_sources.resolve(root, s, source_href(id, i), originals=originals), "keep": content_hash(s)}
                            for i, s in enumerate(saved)]
        if issue["kind"] == "report_issue":
            try:
                path = template_path(root, issue["templateId"], issue["templateVersion"])
                issue["templateChanged"] = sha256(path.read_bytes()).hexdigest() != issue["templateRevision"]
            except (OSError, ValueError):
                issue["templateChanged"] = True
        return issue


def read_issue_source(root: Path | str, id: str, index: int) -> Result:
    root = Path(root).resolve()
    with storage.vault_lock(root, write=False):
        _, saved = _extract_issue(root, id)
        if type(index) is not int or not 0 <= index < len(saved):
            raise FileNotFoundError("Основание выпуска не найдено.")
        return report_sources.resolve(root, saved[index], source_href(id, index), context=True)


def issue_path(root: Path, id: str) -> Path:
    checked_id(id)
    pending = storage.previous_versions(root)
    paths = storage.versioned_paths(root, ("Reports",), pending)
    matches = [path for path in paths
               if storage.header_has(storage.read_header(path) if path not in pending else storage.read_version(path, pending),
                                     b"id:", id)]
    if not matches:
        raise FileNotFoundError("Выпуск не найден.")
    if len(matches) != 1:
        locations = ", ".join(sorted(path.relative_to(root).as_posix() for path in matches))
        raise storage.ConflictError(f"Один ID найден в нескольких файлах отчётов: {locations}.")
    return matches[0]


def resolve_report_issue_target(root: Path | str, kind: str, identifier: str) -> dict[str, Any] | None:
    """Resolve a report_issue or weekly_review target under caller's lock."""
    if kind not in ("report_issue", "weekly_review"):
        raise ValueError("Проверьте тип выпуска.")
    checked_id(identifier)
    vault_root = Path(root).resolve()
    pending = storage.previous_versions(vault_root)
    matches: list[tuple[Record, bytes]] = []
    optional = tuple(dict.fromkeys((*ISSUE_FIELDS, *storage.WEEKLY_REPORT_FIELDS, "closed_at")))
    for path in storage.versioned_paths(vault_root, ("Reports",), pending):
        if any(part.startswith(".") for part in path.relative_to(vault_root).parts):
            continue
        data = storage.read_version(path, pending)
        header = storage.read_header_from(BytesIO(data))
        if not storage.header_has(header, b"id:", identifier):
            continue
        try:
            rec, rec_header = storage.parse_record(
                path, data, kinds=("report_issue", "weekly_review"), optional_scalars=optional,
            )
        except storage.UnmanagedMarkdown:
            continue
        if rec["id"] == identifier:
            matches.append((rec, rec_header))
    if len(matches) > 1:
        raise storage.ConflictError("invalid_scope")
    if not matches or matches[0][0]["type"] != kind:
        return None
    rec, rec_header = matches[0]
    field_lines = rec.get("field_lines", {})
    parent_key = "series_id" if kind == "report_issue" else "plan_id"
    if parent_key in field_lines:
        try:
            storage.editable_scalar(rec, rec_header, parent_key)
        except ValueError as error:
            raise storage.ConflictError("invalid_scope") from error
        parent_val = rec.get(parent_key)
        if not isinstance(parent_val, str) or not parent_val.strip() or parent_val.splitlines() != [parent_val]:
            raise storage.ConflictError("invalid_scope")
    if kind == "report_issue":
        for key in ("template_id", "template_version"):
            if key in field_lines:
                try:
                    storage.editable_scalar(rec, rec_header, key)
                except ValueError as error:
                    raise storage.ConflictError("invalid_scope") from error
        try:
            tpl_id = checked_id(rec.get("template_id"))
            tpl_ver = version_number(rec.get("template_version"))
            template = resolve_report_template_target(vault_root, tpl_id, tpl_ver)
        except (ValueError, FileNotFoundError) as error:
            raise storage.ConflictError("invalid_scope") from error
        if template is None:
            raise storage.ConflictError("invalid_scope")
    state_store.apply_revision(vault_root, rec)
    return {
        "kind": kind,
        "id": identifier,
        "revision": rec["revision"],
        "series_id": rec.get("series_id"),
        "plan_id": rec.get("plan_id"),
    }

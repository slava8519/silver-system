"""Publish and approve a report and its evidence under one vault lock."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any
import uuid

from ..core import state_store, storage
from ..core.types import Record
from . import report_sources
from .report_catalog import get_issue, issue_path, source_href
from .report_content import (
    FOOTER, TEMPLATE_LINK, approval_hash, approval_hash_v2, approval_state, check_final_text,
    edited_issue_body, edited_sources, editorial_status, issue_content, issue_parts, render_issue,
    require_filled_template, validate_issue_prose, review_evidence, evidence_marker,
)
from .report_formats import (
    ISSUE_FIELDS, Result, Row, Sources, boundary, checked_id,
    checked_text, content_hash, day, freeze_builtin, period_index, record_bytes, request_identity,
    series_folder, series_record, series_schedule, template_record, version_number,
)
from .weekly_report import issue_catalog


def _draft_write_intact(record: Row, data: bytes) -> bool:
    line = record["field_lines"].get("draft_write_hash")
    if not line or record.get("editorial_status") != "draft" or record.get("publication_status"):
        return False
    lines = data.splitlines(keepends=True)
    del lines[line - 1]
    return bool(record["draft_write_hash"] == sha256(b"".join(lines)).hexdigest())


def _publish_issue(root: Path, identifier: str, path: Path, before: bytes | None, after: bytes,
                   expected_state: bytes | None, sources: Sources | None = None) -> str:
    """Compare the reviewed state before publishing any file. Return the committed pair's revision."""
    state = state_store.read_bytes(root, "report_issue", identifier)
    if state != expected_state:
        raise storage.ConflictError("Основания выпуска изменились. Перечитайте выпуск.")
    if sources is not None and (sources or state is not None):
        target, original, new_state = state_store.prepare_domains(root, "report_issue", identifier, {"sources": sources})
        if original != expected_state:
            raise storage.ConflictError("Основания выпуска изменились. Перечитайте выпуск.")
        if original != new_state:
            storage.publish_transaction(root, [(path, before, after), (target, original, new_state, path)])
            state = new_state
        else:
            storage.replace_bytes(path, before, after)
    else:
        storage.replace_bytes(path, before, after)
    return state_store.effective_revision(root, "report_issue", identifier, sha256(after).hexdigest(), state_bytes=state)


def _review_before_write(root: Path, record: Record) -> bytes | None:
    if record["type"] != "report_issue":
        return None
    reviewed = review_evidence(root, record)
    reviewed.require_consistent()
    state_store.apply_revision(root, record, state_bytes=reviewed.raw_state)
    return reviewed.raw_state


def issue_request(root: Path | str, request_id: str) -> Result:
    """Resolve a one-off issue submission even when its response was lost."""
    identifier = request_identity("report-issue", checked_text(request_id, "Идентификатор запроса", 128, line=True))
    root = Path(root).resolve()
    with storage.vault_lock(root, write=False):
        try:
            path = issue_path(root, identifier)
        except FileNotFoundError:
            return {"found": False}
        data = storage.read_version(path, storage.previous_versions(root))
        record, _ = storage.parse_record(path, data, kinds=("report_issue",), optional_scalars=ISSUE_FIELDS)
        reviewed = review_evidence(root, record)
        state_store.apply_revision(root, record, state_bytes=reviewed.raw_state)
        return {"found": True, "id": identifier, "revision": record["revision"],
                "attempt": record.get("draft_attempt"), "canRevise": not reviewed.warning and _draft_write_intact(record, data)
                and path.parent == root / "Reports"}


def save_issue(root: Path | str, *, title: str, body: str, template_id: str, template_version: int | str,
               sources: Sources | None = None, series_id: str | None = None, start: str | None = None,
               end: str | None = None, request_id: str | None = None, template_revision: str | None = None,
               as_of: str | None = None, draft: bool = False, draft_attempt: str | None = None,
               retry_revision: str | None = None, language: str | None = None) -> Result:
    root = Path(root).resolve()
    if type(draft) is not bool:
        raise ValueError("Для поля draft укажите true или false.")
    title = checked_text(title, "Название", 180, line=True)
    body = checked_text(body, "Текст выпуска", 120000)
    validate_issue_prose(body)
    if start is not None or end is not None or series_id is not None:
        first, last = day(start), day(end)
        if first > last:
            raise ValueError("Конец периода должен быть не раньше начала.")
    version = version_number(template_version)
    if series_id is None:
        identifier = request_identity("report-issue", request_id)
    else:
        if request_id is not None:
            checked_text(request_id, "Идентификатор запроса", 128, line=True)
        identifier = str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/report-period/{checked_id(series_id)}/{start}"))
    if draft_attempt is not None:
        checked_id(draft_attempt)
        if not request_id or series_id is not None:
            raise ValueError("Для повтора разового выпуска нужен идентификатор запроса.")
    if retry_revision is not None and (not draft_attempt or not isinstance(retry_revision, str)
                                       or not re.fullmatch(r"[0-9a-f]{64}", retry_revision)):
        raise ValueError("Для повтора нужна прочитанная ревизия разового выпуска.")
    fingerprint = [title, body, checked_id(template_id), version, sources or [], series_id, start, end]
    if as_of is not None:
        as_of = day(as_of).isoformat()
        fingerprint.append(as_of)
    if draft:
        fingerprint.append({"draft": True})
    key = content_hash(fingerprint)
    with storage.write_lock(root):
        folder = storage.inside_vault(root, "Reports")
        if not folder.is_dir():
            raise ValueError("В выбранном хранилище нужна папка Reports.")
        _, claimed = issue_catalog(root)
        previous = None
        expected_state = None
        if claimed.get(identifier):
            path = issue_path(root, identifier)
            try:
                data = path.read_bytes()
                old, _ = storage.parse_record(path, data, kinds=("report_issue",), optional_scalars=ISSUE_FIELDS)
            except storage.UnmanagedMarkdown:
                raise storage.ConflictError(f"Этот ID уже записан в {path.relative_to(root)}.")
            expected_state = _review_before_write(root, old)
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
            series, records = series_record(root, series_id)
            if series is None:
                raise FileNotFoundError("Серия не найдена.")
            anchor, cadence = series_schedule(series)
            if series["template_id"] != template_id:
                raise ValueError("Выберите шаблон этой серии.")
            index = period_index(anchor, cadence, first)
            if last != boundary(anchor, cadence, index + 1) - timedelta(days=1):
                raise ValueError("Конец периода должен совпадать с календарём серии.")
            folder = series_folder(root, series, records)
        selected = template_record(root, template_id, version, language, template_revision)[0]
        if template_revision is not None and template_revision != selected["revision"]:
            raise storage.ConflictError("Файл выбранной версии шаблона изменился. Проверьте текст перед сохранением.")
        require_filled_template(body, selected)
        evidence = report_sources.verify(root, sources)
        freeze_builtin(root, selected)
        template = template_record(root, template_id, version)[0]
        if template["revision"] != selected["revision"]:
            raise storage.ConflictError("Версия шаблона на диске изменилась во время подготовки выпуска.")
        now = datetime.now(timezone.utc).isoformat()
        fields: Result = {"type": "report_issue", "evidence_hash": evidence_marker(evidence), "schema_version": 1, "id": identifier, "title": title,
                  "template_id": template_id, "template_version": version, "template_revision": template["revision"],
                  "created_at": now, "creation_hash": key, "editorial_status": "draft" if draft else "final",
                  **({} if draft else {"finalized_at": now}),
                  **({"as_of": as_of} if as_of is not None else {}),
                  **({"series_id": series_id} if series_id else {}),
                  **({"period_start": start, "period_end": end} if start is not None else {})}
        rendered = render_issue(root, body, template, evidence, language or storage.vault_language(root), folder=folder)
        if not draft:
            fields["finalized_hash"] = approval_hash_v2(fields, rendered, evidence)
        if previous is not None:
            fields["created_at"] = old.get("created_at", now)
        if draft_attempt is not None and draft:
            fields["draft_attempt"] = draft_attempt
            fields["draft_write_hash"] = sha256(record_bytes(fields, rendered)).hexdigest()
        if previous is None:
            folder.mkdir(parents=True, exist_ok=True)
            path, after_bytes = storage.prepare_record_bytes(
                root, fields, rendered, kinds={"report_issue": folder.relative_to(root).as_posix()})
        else:
            after_bytes = record_bytes(fields, rendered)
        _publish_issue(root, identifier, path, previous, after_bytes, expected_state, evidence)
        return {**get_issue(root, identifier), "replayed": False}


def _approval_history(header: bytes, record: Row, *, root: Path | None = None) -> bytes:
    if not record.get("finalized_at"):
        return header
    previous = {"finalizedAt": record["finalized_at"]}
    if record.get("finalized_hash"):
        previous["contentHash"] = record["finalized_hash"]
        if approval_state(record, root=root) == "verified":
            previous["revision"] = record["revision"]
    else:
        previous["approvalState"] = "unknown"
    if record.get("finalized_unavailable"):
        previous["finalizedUnavailable"] = record.get("finalized_unavailable")
    newline = storage.header_newline(header)
    lines = header.splitlines(keepends=True)
    _, appendix, _, _ = issue_parts(record, root=root)
    label = "# Previous approval: " if any(line.startswith(TEMPLATE_LINK["en"] + "[")
                                          for line in appendix.splitlines()) else "# Предыдущее утверждение: "
    lines.insert(-1, (label + json.dumps(previous, ensure_ascii=False) + newline).encode())
    return b"".join(lines)


def edit_issue(root: Path | str, id: str, *, revision: str, body: str, sources: Sources | None = None) -> Result:
    """Update the reviewed prose and, when supplied, the ordered evidence list."""
    root = Path(root).resolve()
    if not isinstance(revision, str) or not revision:
        raise ValueError("Для сохранения нужна прочитанная версия выпуска.")
    body = checked_text(body, "Текст выпуска", 3 * 1024 * 1024).replace("\r\n", "\n").replace("\r", "\n")
    with storage.write_lock(root):
        path = issue_path(root, id)
        data = path.read_bytes()
        record, header = storage.parse_record(path, data, kinds=("report_issue", "weekly_review"), optional_scalars=ISSUE_FIELDS)
        state_before = _review_before_write(root, record)
        if record["id"] != id or record["revision"] != revision:
            raise storage.ConflictError("Выпуск изменился. Перечитайте его перед сохранением.")
        if (record["type"] == "report_issue" and editorial_status(record, root=root) in ("final", "posted")
                and record.get("template_id") and record.get("template_version")):
            check_final_text(root, record, body)
        newline = storage.markdown_newline(record["body"], header)
        body = edited_issue_body(record, body, newline, root=root)
        new_sources = None
        if sources is not None:
            if record["type"] != "report_issue" or editorial_status(record, root=root) == "posted":
                raise ValueError("Список оснований можно изменить в выпуске по шаблону до публикации.")
            body, new_sources = edited_sources(root, {**record, "body": body}, sources, newline)
        changes: dict[str, str | None] = {}
        if new_sources is not None:
            changes["evidence_hash"] = evidence_marker(new_sources)
        if (record["type"] == "report_issue" and record.get("editorial_status") == "final"
                and record.get("publication_status") != "posted" and (body != record["body"] or new_sources is not None)):
            changes.update(editorial_status="draft", finalized_at=None, finalized_unavailable=None, finalized_hash=None)
        header = storage.patch_header(header, record, changes)
        if changes.get("editorial_status") == "draft":
            header = _approval_history(header, record, root=root)
        if not header.endswith((b"\n", b"\r")):
            header += newline.encode()
        updated = header + body.encode()
        if record["type"] == "report_issue":
            committed = _publish_issue(root, id, path, data, updated, state_before, new_sources)
        else:
            storage.replace_bytes(path, data, updated)
            committed = sha256(updated).hexdigest()
        return {"id": id, "path": path.relative_to(root).as_posix(), "revision": committed}


def finalize_issue(root: Path | str, id: str, *, revision: str, reviewed_unavailable: list[int] | None = None) -> Result:
    """Approve the draft revision the owner read, preserving the issue and its source appendix."""
    root = Path(root).resolve()
    with storage.write_lock(root):
        path = issue_path(root, id)
        data = path.read_bytes()
        try:
            record, header = storage.parse_record(path, data, kinds=("report_issue",), optional_scalars=ISSUE_FIELDS)
        except storage.UnmanagedMarkdown:
            raise ValueError("Финализировать можно только черновик выпуска по шаблону.")
        state_before = _review_before_write(root, record)
        if record["id"] != id or record["revision"] != revision:
            raise storage.ConflictError("Выпуск изменился. Перечитайте текст перед финализацией.")
        receipt = {"id": id, "path": path.relative_to(root).as_posix(), "revision": revision}
        status = editorial_status(record, root=root)
        approval = approval_state(record, root=root)
        if approval == "verified":
            return {**receipt, "editorialStatus": status, "finalizedAt": record.get("finalized_at")}
        if status != "draft" and approval != "legacy":
            raise ValueError("Финализировать можно выпуск со статусом «Черновик».")
        if reviewed_unavailable is None:
            reviewed_unavailable = []
        if not isinstance(reviewed_unavailable, list) or any(type(i) is not int or i < 1 for i in reviewed_unavailable):
            raise ValueError("Укажите порядковые номера недоступных источников выпуска, начиная с 1.")
        originals: dict[Path, Any] = {}
        prose, saved = issue_content(record, root=root)
        check_final_text(root, record, prose)
        unavailable = [i + 1 for i, source in enumerate(saved)
                       if not report_sources.resolve(root, source, source_href(id, i), originals=originals)["available"]]
        if unavailable != sorted(reviewed_unavailable):
            raise storage.ConflictError("Доступность источников изменилась. Перечитайте выпуск и сверьте основания.")
        storage.editable_scalar(record, header, "editorial_status")
        if storage.editable_scalar(record, header, "finalized_at") and approval not in ("changed", "legacy"):
            raise ValueError("В черновике уже задано время финализации. Сверьте свойства выпуска.")
        now = datetime.now(timezone.utc).isoformat()
        is_legacy_md = issue_parts(record, root=root)[1].startswith(FOOTER)
        seal = approval_hash(record, record["body"]) if is_legacy_md else approval_hash_v2(record, record["body"], saved)
        fields = {"editorial_status": "final", "finalized_at": now, "finalized_hash": seal,
                  "finalized_unavailable": ", ".join(map(str, unavailable)) if unavailable else None}
        updated_header = storage.patch_header(header, record, fields)
        if approval in ("changed", "legacy"):
            updated_header = _approval_history(updated_header, record, root=root)
        updated = updated_header + data[len(header):]
        committed = _publish_issue(root, id, path, data, updated, state_before)
        return {**receipt, "editorialStatus": "final", "finalizedAt": now, "revision": committed}

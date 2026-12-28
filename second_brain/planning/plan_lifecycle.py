"""Plan activation and rename lifecycle operations with PreparedTx staging."""

from __future__ import annotations

from datetime import date
import hashlib
from pathlib import Path
from typing import Any, Mapping

from ..core import state_store, storage
from ..core.types import PLAN_PERIOD_FIELD, PLAN_SCALARS, PLAN_STATUS_FIELD
from ..okr.api import KeyResults
from ..work.api import FileChange, closed_metadata, validate_period
from .planning import Planning
from .schedule import payload_hash


UNSET = state_store.UNSET


def _validate_request_id(request_id: str | None) -> str | None:
    if request_id is None:
        return None
    if (
        not isinstance(request_id, str)
        or not request_id.strip()
        or len(request_id) > 128
        or request_id.splitlines() != [request_id]
        or "\0" in request_id
    ):
        raise ValueError("Некорректный идентификатор запроса request_id.")
    return request_id


def _validate_revision(revision: object, *, required: bool) -> str | None:
    if revision is None:
        if required:
            raise ValueError("Укажите прочитанную ревизию плана.")
        return None
    if (
        not isinstance(revision, str)
        or not revision.strip()
        or revision.splitlines() != [revision]
        or "\0" in revision
    ):
        raise ValueError("Укажите корректную ревизию плана.")
    return revision


def _validate_title(title: object) -> str:
    if (
        not isinstance(title, str)
        or not title.strip()
        or title.splitlines() != [title]
        or "\0" in title
    ):
        raise ValueError("Укажите непустое название плана в одну строку.")
    return title.strip()


def _tx_entry(
    root: Path,
    op: FileChange,
    *,
    record_kind: str,
    record_id: str,
) -> dict[str, Any]:
    path, before, after = op[0], op[1], op[2]
    paired = op[3] if len(op) == 4 else None
    action = "create" if before is None else ("delete" if after is None else "update")
    return {
        "relPath": path.relative_to(root).as_posix(),
        "recordKind": record_kind,
        "recordId": record_id,
        "action": action,
        "beforeBytes": before,
        "afterBytes": after,
        "pairedPath": paired.relative_to(root).as_posix() if paired is not None else None,
    }


def _file_guards(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    guards: list[dict[str, Any]] = []
    for entry in entries:
        after = entry["afterBytes"]
        if after is None:
            guards.append({
                "guard_type": "file_absent",
                "target_kind": entry["recordKind"],
                "target_id": entry["recordId"],
                "rel_path": entry["relPath"],
                "expected": {"absent": True},
            })
        else:
            guards.append({
                "guard_type": "file_sha256",
                "target_kind": entry["recordKind"],
                "target_id": entry["recordId"],
                "rel_path": entry["relPath"],
                "expected": {
                    "sha256": hashlib.sha256(after).hexdigest(),
                    "byteLen": len(after),
                },
            })
    return guards


def prepare_activate_plan(
    root: Path | str,
    identifier: str,
    *,
    revision: str,
    request_id: str | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Stage plan activation (draft -> active) and baselineComposition under caller's write_lock."""
    vault_root = Path(root).expanduser().resolve()
    req_id = _validate_request_id(request_id)
    rev = _validate_revision(revision, required=True)
    if as_of is not None and storage.iso_date(as_of) is None:
        raise ValueError("Укажите дату активации в формате ГГГГ-ММ-ДД.")
    activated_at = as_of if as_of is not None else date.today().isoformat()

    planning = Planning(vault_root)
    path, original, plan, header = planning.find("plan", identifier)
    plan_id = plan["id"]
    closed = closed_metadata(plan)
    summary = planning.plan_summary(path, plan, closed)
    req_fp = payload_hash(["plan.activate", plan_id, rev, as_of])

    if closed is not None or summary["status"] == "closed":
        raise storage.ConflictError("Закрытый план нельзя активировать.")
    if summary["status"] == "active":
        present, existing = state_store.get_domain(vault_root, "plan", plan_id, "baselineComposition")
        if req_id is not None and present and isinstance(existing, Mapping) and existing.get("requestId") == req_id:
            if existing.get("requestHash") != req_fp:
                raise storage.ConflictError("Идентификатор запроса уже использован с другими данными.")
            public_baseline = {
                "activatedAt": existing.get("activatedAt"),
                "objectives": existing.get("objectives", {}),
            }
            return {
                "tx_ops": [],
                "entries": [],
                "guards": [],
                "target_kind": "plan",
                "target_id": plan_id,
                "summary": {
                    "action": "plan.activate",
                    "targetKind": "plan",
                    "targetId": plan_id,
                    "title": plan["title"],
                    "activatedAt": public_baseline["activatedAt"],
                },
                "result": {
                    **summary,
                    "baselineComposition": public_baseline,
                    "activatedAt": public_baseline["activatedAt"],
                    "replayed": True,
                },
                "request_fingerprint": req_fp,
            }
        raise storage.ConflictError("План уже активен.")

    if plan["revision"] != rev:
        raise storage.ConflictError("План изменился. Перечитайте карточку перед активацией.")

    _, structure = KeyResults(vault_root).active_board(path, plan)
    objectives_map = {
        goal["id"]: [r["id"] for r in goal["results"] if not r.get("exclusion")]
        for goal in structure["objectives"]
    }
    public_baseline = {"activatedAt": activated_at, "objectives": objectives_map}
    stored_baseline = dict(public_baseline)
    if req_id is not None:
        stored_baseline["requestId"] = req_id
        stored_baseline["requestHash"] = req_fp

    new_header = storage.patch_header(header, plan, {PLAN_STATUS_FIELD: "active"})
    raw_body = original[len(header):]
    if raw_body and not new_header.endswith((b"\r", b"\n")):
        new_header += storage.header_newline(new_header).encode("ascii")
    updated = new_header + raw_body
    saved_record, _ = storage.parse_record(path, updated, kinds=("plan",), optional_scalars=PLAN_SCALARS)
    s_path, s_before, s_after = state_store.prepare_domains(
        vault_root, "plan", plan_id, {"baselineComposition": stored_baseline}
    )
    state_store.apply_revision(vault_root, saved_record, state_bytes=s_after)

    tx_ops: list[FileChange] = [(path, original, updated)]
    if s_after != s_before:
        tx_ops.append((s_path, s_before, s_after, path))
    entries = [_tx_entry(vault_root, op, record_kind="plan", record_id=plan_id) for op in tx_ops]
    guards = _file_guards(entries)
    saved_summary = planning.plan_summary(path, saved_record, None)
    return {
        "tx_ops": tx_ops,
        "entries": entries,
        "guards": guards,
        "target_kind": "plan",
        "target_id": plan_id,
        "summary": {
            "action": "plan.activate",
            "targetKind": "plan",
            "targetId": plan_id,
            "title": saved_summary["title"],
            "activatedAt": activated_at,
        },
        "result": {
            **saved_summary,
            "baselineComposition": public_baseline,
            "activatedAt": activated_at,
            "replayed": False,
        },
        "request_fingerprint": req_fp,
    }


def activate_plan(
    root: Path | str,
    identifier: str,
    *,
    revision: str,
    request_id: str | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Activate a draft plan and record its baselineComposition."""
    vault_root = Path(root).expanduser().resolve()
    with storage.write_lock(vault_root):
        prepared = prepare_activate_plan(
            vault_root, identifier, revision=revision, request_id=request_id, as_of=as_of,
        )
        if prepared["tx_ops"]:
            storage.publish_transaction(vault_root, prepared["tx_ops"])
        return dict(prepared["result"])


def prepare_rename_plan(
    root: Path | str,
    identifier: str,
    *,
    title: str,
    period: object = UNSET,
    preview: bool = False,
    token: str | None = None,
    revision: str | None = None,
) -> dict[str, Any]:
    """Validate and stage plan title/period update under caller's lock."""
    if type(preview) is not bool or (preview and token is not None):
        raise ValueError("Передайте preview=true для проверки или token для записи.")
    vault_root = Path(root).expanduser().resolve()
    clean_title = _validate_title(title)
    has_period = period is not UNSET and period is not None
    clean_period = validate_period(period) if has_period else None
    rev = _validate_revision(revision, required=False)

    planning = Planning(vault_root)
    path, original, plan, header = planning.find("plan", identifier)
    plan_id = plan["id"]
    closed = closed_metadata(plan)
    summary = planning.plan_summary(path, plan, closed)
    if closed is not None or summary["status"] == "closed":
        raise storage.ConflictError("Закрытый план нельзя переименовать.")
    if rev is not None and plan["revision"] != rev:
        raise storage.ConflictError("План изменился. Перечитайте карточку перед переименованием.")

    old_title = plan["title"]
    old_period = summary.get(PLAN_PERIOD_FIELD)
    new_period = clean_period if has_period else old_period
    header_changes: dict[str, Any] = {}
    if clean_title != old_title:
        header_changes["title"] = clean_title
    if has_period and clean_period != old_period:
        header_changes[PLAN_PERIOD_FIELD] = clean_period

    if header_changes or clean_title != old_title:
        newline = storage.markdown_newline(plan["body"], header)
        lines = plan["body"].splitlines(keepends=True)
        if clean_title != old_title:
            first = next((i for i, line in enumerate(lines) if line.strip()), None)
            if first is not None and lines[first].rstrip("\r\n") in (
                "# " + old_title,
                "# " + storage.markdown_label(old_title),
            ):
                ending = lines[first][len(lines[first].rstrip("\r\n")):]
                lines[first] = "# " + storage.markdown_label(clean_title) + (ending or newline)
        new_header = storage.patch_header(header, plan, header_changes)
        new_body = "".join(lines).encode("utf-8")
        if new_body and not new_header.endswith((b"\r", b"\n")):
            new_header += storage.header_newline(new_header).encode("ascii")
        updated = new_header + new_body
    else:
        updated = original
    changed = updated != original

    preview_token = payload_hash(["plan.rename", plan_id, plan["revision"], clean_title, new_period])
    if preview:
        return {
            "action": "rename",
            "preview": True,
            "dryRun": True,
            "changed": changed,
            "id": plan_id,
            "path": summary["path"],
            "revision": plan["revision"],
            "status": summary["status"],
            "oldTitle": old_title,
            "title": clean_title,
            "oldPeriod": old_period,
            "period": new_period,
            "token": preview_token,
        }
    if token is not None and token != preview_token:
        raise storage.ConflictError("Изменились условия или состав правки. Повторите предпросмотр.")

    if changed:
        saved_record, _ = storage.parse_record(path, updated, kinds=("plan",), optional_scalars=PLAN_SCALARS)
        state_store.apply_revision(vault_root, saved_record)
        tx_ops: list[FileChange] = [(path, original, updated)]
    else:
        saved_record = plan
        tx_ops = []

    entries = [_tx_entry(vault_root, op, record_kind="plan", record_id=plan_id) for op in tx_ops]
    guards = _file_guards(entries)
    saved_summary = planning.plan_summary(path, saved_record, None)
    return {
        "tx_ops": tx_ops,
        "entries": entries,
        "guards": guards,
        "target_kind": "plan",
        "target_id": plan_id,
        "summary": {
            "action": "plan.rename",
            "targetKind": "plan",
            "targetId": plan_id,
            "oldTitle": old_title,
            "title": clean_title,
            "oldPeriod": old_period,
            "period": new_period,
        },
        "result": {
            **saved_summary,
            "action": "rename",
            "preview": False,
            "dryRun": False,
            "changed": changed,
            "oldTitle": old_title,
            "oldPeriod": old_period,
        },
        "request_fingerprint": payload_hash(["plan.rename", plan_id, clean_title, new_period, rev]),
    }


def rename_plan(
    root: Path | str,
    identifier: str,
    *,
    title: str,
    period: object = UNSET,
    preview: bool = False,
    token: str | None = None,
    revision: str | None = None,
) -> dict[str, Any]:
    """Rename a draft or active plan (title and optional period) with optional preview/token."""
    vault_root = Path(root).expanduser().resolve()
    lock = storage.vault_lock(vault_root, write=False) if preview else storage.write_lock(vault_root)
    with lock:
        prepared = prepare_rename_plan(
            vault_root,
            identifier,
            title=title,
            period=period,
            preview=preview,
            token=token,
            revision=revision,
        )
        if preview:
            return prepared
        if prepared["tx_ops"]:
            storage.publish_transaction(vault_root, prepared["tx_ops"])
        return dict(prepared["result"])

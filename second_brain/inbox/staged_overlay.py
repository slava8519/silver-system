"""Isolated multi-window staged overlay and guard checks for Inbox batch drafts (Stage 1A.4)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import shutil
from tempfile import TemporaryDirectory
import time
from typing import Any, Mapping, Sequence

from . import (
    batch,
    batch_apply,
    batch_models,
    inbox,
    inbox_archive,
    inbox_chunk_budget,
    inbox_chunk_plan,
    inbox_chunk_session,
    inbox_core,
    receipts_api,
)
from .receipt_visibility import private_receipt_lines
from ..core import storage
from ..people.visibility_api import private_fact_lines, staged_visibility


_SAFE_DRAFT_ID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$")
_MIRROR_DIRS = (
    "Inbox", "Sources/Originals", "Sources/Processed", "Sources/Arrivals", "Archive/Inbox",
    "Directions", "Projects", "Plans", "Objectives", "KeyResults", "Settings/Intake",
    "Settings/State/directions", "Settings/State/projects", "Settings/State/plans",
    "Settings/State/objectives", "Settings/State/key_results", "Settings/State/receipts",
    "Settings/State/history_links", "Settings/State/card_questions",
)


def _validate_draft_id(draft_id: str) -> str:
    if not isinstance(draft_id, str) or not _SAFE_DRAFT_ID.fullmatch(draft_id):
        raise ValueError("Некорректный идентификатор черновика draft_id.")
    return draft_id


def _validate_generation(generation: int) -> int:
    if type(generation) is not int or generation < 0:
        raise ValueError("Параметр generation должен быть целым числом >= 0.")
    return generation


def draft_work_root(vault_root: Path | str, draft_id: str) -> Path:
    root = Path(vault_root).expanduser().resolve()
    return storage.inside_vault(root, f".second-brain/draft_work/{_validate_draft_id(draft_id)}")


def generation_dir(vault_root: Path | str, draft_id: str, generation: int) -> Path:
    return draft_work_root(vault_root, draft_id) / f"g{_validate_generation(generation)}"


def sessions_dir_for_generation(vault_root: Path | str, draft_id: str, generation: int) -> Path:
    return generation_dir(vault_root, draft_id, generation) / "sessions"


def cleanup_draft_work(vault_root: Path | str, draft_id: str | None = None) -> dict[str, Any]:
    root = Path(vault_root).expanduser().resolve()
    base = storage.inside_vault(root, ".second-brain/draft_work")
    removed: list[str] = []
    if draft_id is not None:
        target = draft_work_root(root, draft_id)
        if target.exists() and not target.is_symlink():
            shutil.rmtree(target)
            removed.append(draft_id)
        return {"cleaned": True, "removed": removed}
    if base.is_dir() and not base.is_symlink():
        for child in sorted(base.iterdir()):
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
                removed.append(child.name)
    return {"cleaned": True, "removed": removed}


def _atomic_write_json(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
    with storage.staged_write(path, raw) as staged:
        try:
            os.chmod(staged, 0o600)
        except OSError:
            pass
        os.replace(staged, path)


def _empty_overlay(draft_id: str, generation: int, vault_binding: str) -> dict[str, Any]:
    return {
        "schemaVersion": 1, "draftId": draft_id, "generation": generation, "vaultBinding": vault_binding,
        "sourcePath": None, "sourceDigest": None, "windows": [], "projectEventCount": 0,
        "baseVersions": {}, "files": {}, "deleted": [], "reasons": {}, "pairedPaths": {},
        "recordMeta": {}, "guards": [], "claimedIds": [], "sourceRefs": [], "reviewItems": [],
        "summary": "", "targetKey": None, "scope": {},
    }


def load_overlay_state(
    vault_root: Path, draft_id: str, generation: int, *, vault_binding: str = "",
    prior_manifest: Sequence[Mapping[str, Any]] | None = None,
    prior_base_versions: Mapping[str, Any] | None = None,
    prior_blobs: Mapping[str, bytes] | None = None,
    prior_scope: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    gen_path = generation_dir(vault_root, draft_id, generation) / "overlay.json"
    if gen_path.is_file() and not gen_path.is_symlink():
        data = json.loads(gen_path.read_text(encoding="utf-8"))
        if data.get("draftId") != draft_id or data.get("generation") != generation:
            raise storage.ConflictError("Метаданные чернового поколения не совпадают.")
        if vault_binding and data.get("vaultBinding") and data["vaultBinding"] != vault_binding:
            raise storage.ConflictError("Привязка чернового оверлея не совпадает с экземпляром.")
        return dict(data)
    if generation == 0:
        return _empty_overlay(draft_id, 0, vault_binding)
    if prior_manifest is not None:
        state = _empty_overlay(draft_id, generation, vault_binding)
        work_root = draft_work_root(vault_root, draft_id)
        for item in prior_manifest:
            rel = str(item["rel_path"])
            if item["action"] == "delete":
                state["deleted"].append(rel)
            elif prior_blobs and rel in prior_blobs:
                state["files"][rel] = batch_apply.store_draft_blob(work_root, prior_blobs[rel])
            elif item.get("after_sha") and (work_root / "blobs" / str(item["after_sha"])).is_file():
                state["files"][rel] = str(item["after_sha"])
        state["baseVersions"] = dict(prior_base_versions or {})
        if prior_scope:
            state["scope"] = dict(prior_scope)
            state["sourcePath"] = prior_scope.get("path")
            state["sourceDigest"] = prior_scope.get("revision")
            state["windows"] = list(prior_scope.get("windows") or ())
            state["projectEventCount"] = int(prior_scope.get("projectEventCount") or 0)
        return state
    raise FileNotFoundError(f"Отсутствует состояние поколения g{generation} для черновика {draft_id}.")


class StagedVaultView:
    """Scoped, non-monkey-patched staged workspace materializing live + generation N overlay."""

    def __init__(
        self, live_root: Path | str, draft_id: str, generation: int, *, vault_binding: str = "",
        overlay: Mapping[str, Any] | None = None, inline_blobs: Mapping[str, bytes] | None = None,
    ) -> None:
        self.live_root = Path(live_root).expanduser().resolve()
        self.draft_id = _validate_draft_id(draft_id)
        self.generation = _validate_generation(generation)
        self.work_root = draft_work_root(self.live_root, self.draft_id)
        self.overlay = dict(overlay) if overlay is not None else load_overlay_state(
            self.live_root, self.draft_id, self.generation, vault_binding=vault_binding,
        )
        self.inline_blobs = dict(inline_blobs or {})
        self._tmp: TemporaryDirectory[str] | None = None
        self.stage: Path | None = None

    def __enter__(self) -> StagedVaultView:
        self._tmp = TemporaryDirectory(prefix="sb-inbox-stage-")
        self.stage = Path(self._tmp.name).resolve()
        self._materialize()
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._tmp is not None:
            self._tmp.cleanup()
            self._tmp = None
        self.stage = None

    def _materialize(self) -> None:
        assert self.stage is not None
        for rel_dir in _MIRROR_DIRS:
            (self.stage / rel_dir).mkdir(parents=True, exist_ok=True)
        inbox_cfg = storage.inside_vault(self.live_root, "Settings/Inbox.md")
        if inbox_cfg.is_file() and not inbox_cfg.is_symlink():
            dest = self.stage / "Settings/Inbox.md"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(inbox_cfg.read_bytes())
        for rel_dir in _MIRROR_DIRS:
            src_dir = storage.inside_vault(self.live_root, rel_dir)
            if not src_dir.is_dir() or src_dir.is_symlink():
                continue
            for item in src_dir.rglob("*"):
                if item.is_symlink() or not item.is_file():
                    continue
                rel = item.relative_to(self.live_root)
                if any(part.startswith(".") for part in rel.parts) or (rel_dir == "Sources/Originals" and len(rel.parts) > 3):
                    continue
                dest = self.stage / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(item.read_bytes())
        for rel_path in self.overlay.get("deleted") or ():
            target = storage.inside_vault(self.stage, str(rel_path))
            if target.exists():
                target.unlink()
        overlay_files = dict(self.overlay.get("files") or {})
        for rel_path in set(overlay_files) | set(self.inline_blobs):
            raw = self.inline_blobs[rel_path] if rel_path in self.inline_blobs else batch_apply.read_draft_blob(
                self.work_root, str(overlay_files[rel_path]),
            )
            target = storage.inside_vault(self.stage, str(rel_path))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)

    def snapshot_hashes(self) -> dict[str, str]:
        assert self.stage is not None
        hashes: dict[str, str] = {}
        for path in sorted(self.stage.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            rel = path.relative_to(self.stage)
            if not any(part.startswith(".") for part in rel.parts):
                hashes[rel.as_posix()] = batch_models.sha256_hex(path.read_bytes())
        return hashes


def _validate_source_file(rel_path: str, overlay: Mapping[str, Any]) -> None:
    rel = Path(rel_path)
    if (rel.is_absolute() or len(rel.parts) < 2 or rel.parts[0] != "Inbox"
            or rel.parts[:2] == ("Inbox", "Transcripts") or rel.suffix.lower() != ".md"):
        raise ValueError("Сценарий 1А.4 поддерживает только один текстовый файл Inbox/*.md.")
    if overlay.get("sourcePath") and overlay["sourcePath"] != rel_path:
        raise storage.ConflictError("Черновик уже привязан к другому входящему файлу.")


def _collect_draft_catalog(
    stage: Path, live_root: Path, *, direction: str | None, include_krs: bool,
) -> dict[str, Any]:
    directions_data, raw_projects = inbox_chunk_session.collect_directions_and_projects(stage, direction)
    dir_code_by_id, session_dirs, prompt_dirs = inbox_chunk_plan.build_direction_maps(directions_data)
    enriched_projects = inbox_chunk_session.enrich_selected_projects(
        stage, inbox_chunk_plan.rank_projects(raw_projects, limit=30),
    )
    proj_code_by_id, session_projects, prompt_projects = inbox_chunk_plan.build_project_maps(enriched_projects, dir_code_by_id)
    people_records, owner_id, team_member_ids, owner_ctx, unit_by_person = inbox_chunk_session.collect_people_context(live_root)
    session_people, prompt_people, compact_owner = inbox_chunk_plan.build_people_maps(
        people_records, owner_id, team_member_ids, owner_ctx, unit_by_person=unit_by_person, limit=30,
    )
    session_krs: dict[str, dict[str, Any]] = {}
    prompt_krs: list[dict[str, Any]] | None = None
    if include_krs:
        kr_items = inbox_chunk_session.collect_active_krs(stage, direction, raw_projects)
        session_krs, prompt_krs = inbox_chunk_plan.build_kr_maps(kr_items, dir_code_by_id, proj_code_by_id, limit=25)
    return {
        "session_dirs": session_dirs, "prompt_dirs": prompt_dirs,
        "session_projects": session_projects, "prompt_projects": prompt_projects,
        "session_people": session_people, "prompt_people": prompt_people,
        "compact_owner": compact_owner, "session_krs": session_krs, "prompt_krs": prompt_krs,
    }


def prepare_draft_chunk(
    root: Path | str, *, draft_id: str, generation: int, vault_binding: str = "",
    path: str | None = None, start_line: int | None = None, window_size: int = 40,
    overlap: int = 5, direction: str | None = None, include_krs: bool = True,
    include_catalog: str | bool = "auto", max_chars: int | None = None,
    prior_manifest: Sequence[Mapping[str, Any]] | None = None,
    prior_base_versions: Mapping[str, Any] | None = None,
    prior_blobs: Mapping[str, bytes] | None = None,
    prior_scope: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Prepare one chunk window against generation N's staged overlay without incrementing N."""
    if type(window_size) is not int or window_size < 1:
        raise ValueError("Параметр window_size должен быть положительным целым числом.")
    if type(overlap) is not int or not 0 <= overlap <= 10:
        raise ValueError("Параметр overlap должен быть целым числом от 0 до 10.")
    if start_line is not None and (type(start_line) is not int or start_line < 1):
        raise ValueError("Параметр start_line должен быть положительным целым числом.")
    if type(include_krs) is not bool:
        raise ValueError("Параметр include_krs должен быть логическим значением.")
    if max_chars is not None and (type(max_chars) is not int or not 1000 <= max_chars <= 1024 * 1024):
        raise ValueError("Параметр max_chars должен быть целым числом от 1000 до 1048576.")
    catalog_mode = ("full" if include_catalog is True or include_catalog == "full" else
                    "none" if include_catalog is False or include_catalog == "none" else
                    "auto" if include_catalog == "auto" else None)
    if catalog_mode is None:
        raise ValueError("Параметр include_catalog должен быть 'auto', true или false.")

    live_root = Path(inbox_core.ensure_inbox_folders(root))
    draft_id, generation = _validate_draft_id(draft_id), _validate_generation(generation)
    overlay = load_overlay_state(
        live_root, draft_id, generation, vault_binding=vault_binding,
        prior_manifest=prior_manifest, prior_base_versions=prior_base_versions,
        prior_blobs=prior_blobs, prior_scope=prior_scope,
    )
    if path is not None:
        _validate_source_file(path, overlay)
    sessions_root = sessions_dir_for_generation(live_root, draft_id, generation)
    with StagedVaultView(live_root, draft_id, generation, vault_binding=vault_binding, overlay=overlay, inline_blobs=prior_blobs) as view:
        assert view.stage is not None
        target = inbox_chunk_session.select_target(view.stage, path, people_root=live_root)
        if target["status"] == "attachment":
            raise ValueError("Вложения не поддерживаются в сценарии 1А.4. Разрешён только один текстовый файл Inbox/*.md.")
        if target["status"] != "ok":
            return {**target, "draftId": draft_id, "generation": generation}
        _validate_source_file(str(target["path"]), overlay)
        if overlay.get("sourceDigest") and overlay["sourceDigest"] != str(target["revision"]):
            raise storage.ConflictError("Ревизия входящего не совпадает с первым окном черновика.")
        lines, remaining_lines = target["lines"], target["remaining_lines"]
        if not remaining_lines:
            return {
                "status": "complete", "path": target["path"], "revision": target["revision"],
                "totalLines": len(lines), "remainingLines": 0, "openQuestions": target["open_questions"],
                "draftId": draft_id, "generation": generation,
            }
        window_data = inbox_chunk_plan.compute_window(
            lines, remaining_lines, start_line=start_line, window_size=window_size, overlap=overlap, max_bytes=max_chars,
        )
        win_range = [window_data["win_start"], window_data["win_end"]]
        scope_check = {"vaultBinding": vault_binding, "draftId": draft_id, "generation": generation, "range": win_range}
        reused = inbox_chunk_session.find_reusable_session(
            view.stage, str(target["path"]), str(target["revision"]),
            direction=direction, include_krs=include_krs, sessions_root=sessions_root, expected_scope=scope_check,
        )
        if reused and reused.get("response"):
            return dict(reused["response"])

        cat = _collect_draft_catalog(view.stage, live_root, direction=direction, include_krs=include_krs)
        chunk_id = "chk_" + secrets.token_hex(6)
        remaining_after, win_end = window_data["remaining_after"], int(window_data["win_end"])
        next_after = next((n for n in remaining_after if n > win_end), None)
        omit_cat = catalog_mode == "none"
        session_projects, session_people = cat["session_projects"], cat["session_people"]
        response: dict[str, Any] = {
            "status": "ready", "chunkId": chunk_id, "draftId": draft_id, "generation": generation,
            "file": {
                "path": target["path"], "totalLines": len(lines),
                "window": {"start": window_data["win_start"], "end": win_end},
                "reviewLines": window_data["window_review"],
                "remainingBefore": len(remaining_lines), "remainingAfter": len(remaining_after),
                "nextStart": next_after if next_after is not None else (remaining_after[0] if remaining_after else None),
            },
            **({"catalogReused": True} if omit_cat else {
                **({"owner": cat["compact_owner"]} if cat["compact_owner"] else {}),
                "directions": cat["prompt_dirs"], "projects": cat["prompt_projects"],
                "people": cat["prompt_people"], **({"keyResults": cat["prompt_krs"]} if cat["prompt_krs"] is not None else {}),
            }),
            "contextBefore": window_data["context_before"], "lines": window_data["window_lines"],
        }
        if max_chars is not None:
            if not omit_cat:
                inbox_chunk_budget.shrink_catalog_for_budget(response, max_chars=max_chars)
                emitted_p = {p["code"] for p in response.get("projects") or ()}
                emitted_u = {u["code"] for u in response.get("people") or ()}
                session_projects = {c: v for c, v in session_projects.items() if c in emitted_p}
                session_people = {c: v for c, v in session_people.items() if c in emitted_u}
            inbox_chunk_budget.fit_window_to_budget(response, window_data, remaining_lines, max_chars=max_chars)
        session = {
            "chunkId": chunk_id, "createdAt": time.time(),
            "vaultBinding": vault_binding, "draftId": draft_id, "generation": generation, "range": win_range,
            "path": target["path"], "revision": target["revision"], "directionFilter": direction,
            "includeKrs": include_krs, "window": win_range,
            "partialLine": next((row["n"] for row in response["lines"] if row.get("nextColumn")), None),
            "totalLines": len(lines), "markdown": target["is_markdown"],
            "directions": cat["session_dirs"], "projects": session_projects,
            "people": session_people, "keyResults": cat["session_krs"], "response": response,
        }
        inbox_chunk_session.save_session(view.stage, session, sessions_root=sessions_root)
        return response


def _review_item(t: Mapping[str, Any], *, is_private: bool, digest: str) -> dict[str, Any]:
    is_technical = t.get("triageKind") == "technical" if "triageKind" in t else t.get("reasonCode") is not None
    code = t.get("reasonCode")
    masked = is_private or bool(t.get("redacted")) or code in ("source_restricted", "storage_error")
    if is_technical:
        title = (
            "Техническая проверка в разборе входящего"
            if masked
            else f"Техническая проверка: {t.get('reason') or code}"
        )
        item_kind = "technical"
    else:
        title = (
            "Вопрос владельцу в разборе входящего"
            if masked
            else str(t.get("reason") or "Вопрос владельцу")
        )
        item_kind = "warning"
    details: dict[str, Any] = {
        "blocking": False,
        "triageId": t.get("id"),
        "line": t.get("line"),
        "sourceId": digest,
        "triageKind": "technical" if is_technical else "owner_question",
    }
    if code is not None:
        details["reasonCode"] = code
    if "retryable" in t:
        details["retryable"] = bool(t["retryable"])
    if t.get("retryStopped"):
        details["retryStopped"] = True
    return {"item_kind": item_kind, "status": "open", "title": title, "details": details}


def apply_draft_chunk(
    root: Path | str, *, draft_id: str, generation: int, chunk_id: str,
    actions: list[dict[str, Any]], default_context: bool = False,
    suggestions: list[dict[str, Any]] | None = None, vault_binding: str = "",
    prior_manifest: Sequence[Mapping[str, Any]] | None = None,
    prior_base_versions: Mapping[str, Any] | None = None,
    prior_blobs: Mapping[str, bytes] | None = None,
    prior_scope: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Apply one chunk window onto generation N's staged overlay and emit cumulative generation N+1."""
    if not isinstance(actions, list) or type(default_context) is not bool or (suggestions is not None and not isinstance(suggestions, list)):
        raise ValueError("Передайте корректные actions, default_context и suggestions.")
    live_root = Path(inbox_core.ensure_inbox_folders(root))
    draft_id, generation = _validate_draft_id(draft_id), _validate_generation(generation)
    prev_overlay = load_overlay_state(
        live_root, draft_id, generation, vault_binding=vault_binding,
        prior_manifest=prior_manifest, prior_base_versions=prior_base_versions,
        prior_blobs=prior_blobs, prior_scope=prior_scope,
    )
    if len(prev_overlay.get("windows") or ()) >= 2:
        raise ValueError("В сценарии 1А.4 допускается не более двух окон разбора одного входящего.")
    session = inbox_chunk_session.load_session(
        live_root, chunk_id, sessions_root=sessions_dir_for_generation(live_root, draft_id, generation),
        expected_scope={"vaultBinding": vault_binding, "draftId": draft_id, "generation": generation},
    )
    source_path, digest = str(session["path"]), str(session["revision"])
    _validate_source_file(source_path, prev_overlay)
    if prev_overlay.get("sourceDigest") and prev_overlay["sourceDigest"] != digest:
        raise storage.ConflictError("Ревизия входящего не совпадает с предыдущим окном черновика.")
    win_start, win_end = session["window"]
    with StagedVaultView(live_root, draft_id, generation, vault_binding=vault_binding, overlay=prev_overlay, inline_blobs=prior_blobs) as view:
        assert view.stage is not None
        before_hashes = view.snapshot_hashes()
        lines = inbox_chunk_session.read_verified_lines(
            inbox.Inbox(view.stage), source_path, digest,
            changed_incoming_msg="Входящий файл изменился после prepare_chunk. Вызовите prepare_chunk заново.",
        )
        expanded = inbox_chunk_plan.expand_chunk_plan(session, lines, actions, suggestions)
        batch_models.enforce_draft_whitelist(actions, suggestions, expanded, prev_overlay)
        partial = session.get("partialLine", win_end)
        if partial is not None and not any(a.get("line") == partial for a in expanded["expanded_actions"]):
            raise ValueError(f"Строка {partial} показана не полностью. Задайте явное действие для строки.")
        with staged_visibility(live_root, view.stage):
            batch_result = batch.Batch(view.stage, people_root=live_root).apply({
                "path": source_path, "revision": digest, "window": [win_start, win_end],
                "default_context": default_context, "actions": expanded["expanded_actions"],
            }, live_incoming=storage.inside_vault(live_root, source_path))
        requested_events = {a["line"] for a in expanded["expanded_actions"] if a["kind"] == "project_event"}
        for trow in batch_result.get("triage") or ():
            if trow.get("line") in requested_events:
                raise storage.ConflictError(str(trow.get("reason") or "Не удалось применить событие проекта."))
        if (batch_result.get("check") or {}).get("status") != "ok":
            raise storage.ConflictError("Проверка разбора в изолированном оверлее не пройдена.")
        after_hashes = view.snapshot_hashes()
        touched = (
            set(prev_overlay.get("files") or ()) | set(prev_overlay.get("deleted") or ())
            | {p for p, h in after_hashes.items() if before_hashes.get(p) != h}
            | {p for p in before_hashes if p not in after_hashes}
        )
        base_versions: dict[str, str | None] = dict(prev_overlay.get("baseVersions") or {})
        archive_copy = inbox_archive.archive_copy_enabled(view.stage)
        file_complete = bool(batch_result.get("fileComplete", False))
        guards, extra_meta, extra_refs = batch_apply.collect_draft_guards_and_meta(
            live_root, view.stage, digest, source_path, expanded["expanded_actions"],
            archive_copy, file_complete, prev_overlay.get("guards") or (),
        )
        record_meta = {**dict(prev_overlay.get("recordMeta") or {}), **extra_meta}
        try:
            protected: set[int] | None = private_receipt_lines(view.stage, digest) | private_fact_lines(live_root, digest)
        except (ValueError, OSError):
            protected = None
        is_private = protected is None or bool(protected)
        manifest_entries, write_set, delete_set, new_files, new_deleted, reasons = batch_apply.build_cumulative_manifest(
            live_root, view.stage, view.work_root, touched, base_versions,
            prev_overlay.get("reasons") or {}, record_meta, source_path, digest, archive_copy, is_private,
        )
        windows = [*list(prev_overlay.get("windows") or ()), [win_start, win_end]]
        proj_events = int(prev_overlay.get("projectEventCount") or 0) + len(requested_events)
        claimed_ids = sorted({*(prev_overlay.get("claimedIds") or ()), digest, source_path})
        source_refs = [*list(prev_overlay.get("sourceRefs") or ()), *extra_refs]
        review_items = [
            *list(prev_overlay.get("reviewItems") or ()),
            *[_review_item(t, is_private=is_private, digest=digest) for t in (batch_result.get("triage") or ())],
        ]
        new_gen = generation + 1
        staged_rel = f".second-brain/draft_work/{draft_id}/g{new_gen}"
        scope = {"path": source_path, "revision": digest, "windows": windows,
                 "projectEventCount": proj_events, "archiveCopy": archive_copy, "fileComplete": file_complete}
        next_overlay = {
            "schemaVersion": 1, "draftId": draft_id, "generation": new_gen, "vaultBinding": vault_binding,
            "sourcePath": source_path, "sourceDigest": digest, "windows": windows, "projectEventCount": proj_events,
            "baseVersions": base_versions, "files": new_files, "deleted": new_deleted, "reasons": reasons,
            "pairedPaths": {e["rel_path"]: e["paired_path"] for e in manifest_entries if e["paired_path"]},
            "recordMeta": record_meta, "guards": guards, "claimedIds": claimed_ids, "sourceRefs": source_refs,
            "reviewItems": review_items, "summary": f"Пакет Inbox: {Path(source_path).name} (окно {len(windows)})",
            "targetKey": digest, "scope": scope,
        }
        _atomic_write_json(generation_dir(live_root, draft_id, new_gen) / "overlay.json", next_overlay)
    response = {
        "chunkId": chunk_id, "draftId": draft_id, "generation": new_gen, "staged": True, "saved": False,
        "path": batch_result["path"], "source": batch_result["source"], "processedPath": batch_result["processedPath"],
        "window": [win_start, win_end], "appliedCount": len(batch_result["applied"]),
        **({"sync": batch_result["sync"]} if "sync" in batch_result else {}),
        "triageCount": len(batch_result["triage"]), "contextCount": batch_result["context"],
        "applied": batch_result["applied"], "triage": batch_result["triage"],
        "remainingLines": batch_result.get("remainingLines", 0), "nextStart": batch_result.get("nextStart"),
        "fileComplete": file_complete, "check": {"status": (batch_result.get("check") or {}).get("status")},
    }
    return {
        "response": response, "draftId": draft_id, "generation": new_gen, "stagedDirRel": staged_rel,
        "entries": manifest_entries, "writeSet": write_set, "deleteSet": delete_set, "guards": guards,
        "baseVersions": base_versions, "claimedIds": claimed_ids, "sourceRefs": source_refs,
        "reviewItems": review_items, "summary": next_overlay["summary"], "targetKey": digest,
        "scope": scope, "private": is_private,
    }


def check_inbox_batch_guards(
    root: Path | str, manifest: Sequence[Mapping[str, Any]], guards: Sequence[Mapping[str, Any]],
    *, staged_blobs: Mapping[str, bytes] | None = None,
) -> list[dict[str, Any]]:
    """Read-only guard and staged check_after_intake verifier for inbox_batch drafts."""
    live_root = Path(root).expanduser().resolve()
    conflicts: list[dict[str, Any]] = []
    write_paths: set[str] = set()
    delete_paths: set[str] = set()
    for item in manifest:
        rel, act = str(item["rel_path"]), str(item["action"])
        if not batch_models.is_permitted_draft_output_path(rel, act):
            conflicts.append({"code": "disallowed_path", "relPath": rel, "message": f"Путь запрещён в пакете 1А.4: {rel}"})
        (delete_paths if act == "delete" else write_paths).add(rel)
    if not write_paths.isdisjoint(delete_paths):
        conflicts.append({"code": "overlapping_sets", "relPath": None, "message": "Множества записи и удаления пересекаются."})
    source_id: str | None = None
    orig_rel: str | None = None
    archive_copy = True
    for guard in guards:
        gtype, exp, rel = guard.get("guard_type"), guard.get("expected") or {}, str(guard.get("rel_path") or "")
        if gtype == "original_verified":
            source_id, orig_rel = str(exp.get("sha256") or ""), rel
            if exp.get("existedOnLive"):
                try:
                    op = storage.inside_vault(live_root, rel)
                    if op.is_symlink() or not op.is_file() or batch_models.sha256_hex(op.read_bytes()) != source_id:
                        conflicts.append({"code": "original_changed", "relPath": rel, "message": f"Оригинал изменился или удалён: {rel}"})
                except (OSError, ValueError):
                    conflicts.append({"code": "original_changed", "relPath": rel, "message": f"Не удалось проверить оригинал: {rel}"})
        elif gtype == "archive_copy_setting":
            archive_copy = bool(exp.get("archiveCopy", True))
            if inbox_archive.archive_copy_enabled(live_root) != archive_copy:
                conflicts.append({"code": "archive_setting_changed", "relPath": rel, "message": "Изменилась настройка archive_copy в Settings/Inbox.md."})
        elif gtype in ("rule_revision", "source_revision"):
            try:
                sp = storage.inside_vault(live_root, rel)
                if sp.is_symlink() or not sp.is_file() or batch_models.sha256_hex(sp.read_bytes()) != exp.get("sha256"):
                    conflicts.append({"code": gtype + "_changed", "relPath": rel, "message": f"Связанный файл изменился: {rel}"})
            except (OSError, ValueError):
                conflicts.append({"code": gtype + "_changed", "relPath": rel, "message": f"Не удалось проверить файл: {rel}"})
        elif gtype == "inbox_batch_check":
            source_id = str(exp.get("sourceId") or source_id or "")
    if any(p.startswith("Inbox/") for p in delete_paths) and source_id:
        if not archive_copy and orig_rel and orig_rel not in write_paths:
            op = storage.inside_vault(live_root, orig_rel)
            if op.is_symlink() or not op.is_file() or batch_models.sha256_hex(op.read_bytes()) != source_id:
                conflicts.append({"code": "original_missing", "relPath": orig_rel, "message": "Нет проверенного оригинала для удаления копии Inbox."})
    if source_id and staged_blobs is not None:
        overlay = {"deleted": sorted(delete_paths), "files": {r: batch_models.sha256_hex(b) for r, b in staged_blobs.items()}}
        with StagedVaultView(live_root, "validate", 0, overlay=overlay, inline_blobs=staged_blobs) as view:
            assert view.stage is not None
            checked = receipts_api.check_after_intake(view.stage, source_id)
            if checked.get("status") != "ok":
                raw_issues = checked.get("issues")
                raw_items = raw_issues.get("items") if isinstance(raw_issues, Mapping) else None
                items = raw_items if isinstance(raw_items, list) else []
                msg = str(items[0]["message"]) if items else "Проверка квитанции после разбора не пройдена."
                conflicts.append({"code": "intake_check_failed", "relPath": f"Sources/Processed/{source_id}.md", "message": msg})
    return conflicts


def verify_inbox_undo_guards(root: Path | str, op: Mapping[str, Any]) -> dict[str, Any]:
    return batch_models.verify_inbox_undo_guards(root, op)

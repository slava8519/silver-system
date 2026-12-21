"""Session cache, verified file reading, and vault-context collectors for Inbox chunks."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import time
from typing import Any, Mapping, Sequence

from . import batch, inbox, inbox_core, routing
from .receipt_visibility import private_excerpts
from ..people.visibility_api import private_fact_lines
from ..core import project_layout, state_store, storage
from ..planning import api as planning
from ..planning.api import closed_metadata
from ..project_records.api import is_closed_project_status, visible_originals
from ..okr import api as okr_api
from ..people import api as people_api


CHUNK_ID_RE = re.compile(r"^chk_[0-9a-f]{12}$")
SESSION_TTL_SECONDS = 24 * 3600


def sessions_dir(root: Path, *, sessions_root: Path | None = None) -> Path:
    folder = sessions_root if sessions_root is not None else storage.inside_vault(root, ".second-brain/chunk_sessions")
    folder.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(folder, 0o700)
    except OSError:
        pass
    return folder


def prune_old_sessions(folder: Path) -> None:
    cutoff = time.time() - SESSION_TTL_SECONDS
    for entry in folder.glob("chk_*.json"):
        try:
            if entry.stat().st_mtime < cutoff:
                entry.unlink(missing_ok=True)
        except OSError:
            continue


def save_session(root: Path, session: Mapping[str, Any], *, sessions_root: Path | None = None) -> Path:
    folder = sessions_dir(root, sessions_root=sessions_root)
    prune_old_sessions(folder)
    path = folder / f"{session['chunkId']}.json"
    raw = json.dumps(session, ensure_ascii=False, indent=2).encode("utf-8")
    with storage.staged_write(path, raw) as staged:
        try:
            os.chmod(staged, 0o600)
        except OSError:
            pass
        os.replace(staged, path)
    return path


def load_session(
    root: Path,
    chunk_id: str,
    *,
    sessions_root: Path | None = None,
    expected_scope: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(chunk_id, str) or not CHUNK_ID_RE.fullmatch(chunk_id):
        raise ValueError("Укажите корректный chunk_id вида chk_XXXXXXXXXXXX из prepare_chunk.")
    folder = sessions_root if sessions_root is not None else storage.inside_vault(root, ".second-brain/chunk_sessions")
    path = folder / f"{chunk_id}.json"
    if not path.is_file() or path.is_symlink() or path.stat().st_mtime < time.time() - SESSION_TTL_SECONDS:
        raise FileNotFoundError("Сессия разбора чанка не найдена или устарела. Вызовите prepare_chunk заново.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError("Файл сессии чанка повреждён. Вызовите prepare_chunk заново.") from error
    if not isinstance(data, dict) or data.get("chunkId") != chunk_id:
        raise ValueError("Некорректные данные сессии чанка.")
    if expected_scope is not None:
        for key in ("vaultBinding", "draftId", "generation"):
            if key in expected_scope and data.get(key) != expected_scope[key]:
                raise storage.ConflictError("Сессия чанка не относится к этому черновику или поколению.")
    elif "draftId" in data:
        raise ValueError("Черновая сессия чанка не может использоваться вне черновика.")
    return {str(k): v for k, v in data.items()}


def find_reusable_session(
    root: Path,
    rel_path: str,
    digest: str,
    *,
    direction: str | None,
    include_krs: bool,
    sessions_root: Path | None = None,
    expected_scope: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Return the most recent non-expired chunk session for the same (path, revision, scope)."""
    folder = sessions_root if sessions_root is not None else storage.inside_vault(root, ".second-brain/chunk_sessions")
    if not folder.is_dir():
        return None
    cutoff = time.time() - SESSION_TTL_SECONDS
    candidates: list[tuple[float, Path]] = []
    for entry in folder.glob("chk_*.json"):
        try:
            st = entry.stat()
        except OSError:
            continue
        if st.st_mtime >= cutoff and not entry.is_symlink() and entry.is_file():
            candidates.append((st.st_mtime, entry))
    candidates.sort(key=lambda item: item[0], reverse=True)
    for _, entry in candidates[:20]:
        try:
            data = json.loads(entry.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if expected_scope is not None:
            if any(data.get(k) != v for k, v in expected_scope.items()):
                continue
        elif "draftId" in data:
            continue
        if (
            data.get("path") == rel_path
            and data.get("revision") == digest
            and data.get("directionFilter") == direction
            and bool(data.get("includeKrs", True)) == include_krs
            and isinstance(data.get("directions"), dict)
            and data.get("directions")
        ):
            return {str(k): v for k, v in data.items()}
    return None


def read_verified_lines(
    inbox_svc: inbox.Inbox,
    rel_path: str,
    digest: str,
    *,
    changed_incoming_msg: str,
) -> list[str]:
    ext = Path(rel_path).suffix.lower()
    original = inbox_svc.original_path(digest, ext)
    if original.exists():
        raw = original.read_bytes()
        if inbox_core.bytes_digest(raw) != digest:
            raise storage.ConflictError("Архивный оригинал изменился.")
    else:
        incoming = inbox_svc.incoming(rel_path)
        raw = incoming.read_bytes()
        if inbox_core.bytes_digest(raw) != digest:
            raise storage.ConflictError(changed_incoming_msg)
    return list(inbox_core.decode_lines(raw))


def select_target(root: Path, path: str | None, *, people_root: Path | None = None) -> dict[str, Any]:
    """Locate target text file and its current lines/digest/remaining lines."""
    batch_svc = batch.Batch(root, people_root=people_root)
    inbox_svc = batch_svc.inbox
    pending = batch_svc.pending(include_cards=False)

    selected_item = None
    if path is None:
        for item in pending:
            if item["status"] in ("new", "remaining"):
                selected_item = item
                break
        if selected_item is None:
            if not pending:
                return {"status": "empty", "pendingTotal": 0, "message": "Во входящих нет неразобранных материалов."}
            first = pending[0]
            return {
                "status": first["status"],
                "pendingTotal": len(pending),
                "nextItem": first,
                "message": "В очереди нет текстового файла для пооконного разбора; проверьте вложения или уточнения.",
            }
        rel_path = str(selected_item["path"])
        digest = str(selected_item["revision"])
    else:
        matched = next((item for item in pending if item["path"] == path), None)
        if matched is not None:
            if matched["status"] in ("attachment", "unreadable", "damaged"):
                return {"status": matched["status"], "nextItem": matched, "message": "Этот файл нельзя разбирать окнами как текст."}
            rel_path = str(matched["path"])
            digest = str(matched["revision"])
        else:
            incoming = inbox_svc.incoming(path)
            raw = incoming.read_bytes()
            rel_path = incoming.relative_to(root).as_posix()
            digest = str(inbox_core.bytes_digest(raw))

    receipt_path = inbox_svc.receipt(digest)
    previous = inbox_svc.receipt_bytes(receipt_path, digest)
    jobs, questions = inbox_core.read_journal(previous, digest, root=root)
    remainder = inbox_core.manual_remainder(previous, root=root, digest=digest)
    if inbox_core.unfinished_window(jobs):
        return {"status": "resume", "path": rel_path, "revision": digest, "openQuestions": len(questions)}
    if inbox_core.INITIAL_JOB in jobs:
        return {
            "status": "complete" if jobs[inbox_core.INITIAL_JOB]["done"] and not questions else "resume",
            "path": rel_path,
            "revision": digest,
            "openQuestions": len(questions),
        }

    lines = read_verified_lines(
        inbox_svc,
        rel_path,
        digest,
        changed_incoming_msg="Входящий файл изменился. Перечитайте очередь.",
    )
    is_markdown = Path(rel_path).suffix.lower() == ".md"
    # Keep line coordinates intact without replaying personal selections in
    # contextBefore, in gaps of a manual queue or in the alias ranking.
    protected = set(private_excerpts(previous, jobs)) | private_fact_lines(people_root or root, digest)
    for number in protected:
        if 1 <= number <= len(lines):
            lines[number - 1] = ""
    win_rem = inbox_core.window_remaining(jobs)
    if win_rem is not None:
        remaining_lines = list(win_rem)
    elif remainder is not None:
        remaining_lines = list(remainder["lines"])
    else:
        remaining_lines = sorted(inbox_core.review_lines(lines, markdown=is_markdown))

    return {
        "status": "ok",
        "path": rel_path,
        "revision": digest,
        "lines": lines,
        "is_markdown": is_markdown,
        "remaining_lines": remaining_lines,
        "open_questions": len(questions),
    }


def _brief_and_desk_count(
    root: Path, record: Mapping[str, Any], records: dict[Path, Any],
) -> tuple[str | None, int]:
    try:
        _, entries, _ = project_layout.parse_layout(record, root=root)
    except ValueError:
        return None, 0
    summary: str | None = None
    desk_count = 0
    for entry, _, _ in entries:
        if entry["field"] == "brief" and entry.get("text") and summary is None:
            if visible_originals(root, entry["sources"], records):
                summary = str(entry["text"])
        elif entry["field"] == "desk" and entry.get("text") and visible_originals(root, entry["sources"], records):
            desk_count += 1
    return summary, desk_count


def collect_directions_and_projects(
    root: Path,
    direction: str | None,
) -> tuple[list[dict[str, Any]], list[tuple[Path, Mapping[str, Any]]]]:
    scope = (direction,) if direction else None
    raw_directions: list[tuple[Path, Mapping[str, Any]]] = []
    raw_projects: list[tuple[Path, Mapping[str, Any]]] = []
    for rec_path, rec in storage.iter_records(root, direction_ids=scope):
        if rec["type"] == "direction":
            raw_directions.append((rec_path, rec))
        elif rec["type"] == "project":
            if not is_closed_project_status(rec.get("status")):
                raw_projects.append((rec_path, rec))
    if direction and not raw_directions:
        raise ValueError("Указанное направление не найдено.")

    raw_directions.sort(key=lambda pair: (str(pair[1]["title"]).casefold(), str(pair[1]["id"])))
    rules_by_dir = {r["direction"]: r for r in routing.Routing(root).rules()}
    directions_data: list[dict[str, Any]] = []
    records: dict[Path, Any] = {}
    for _, dir_rec in raw_directions:
        did = str(dir_rec["id"])
        eff_rev = state_store.effective_revision(root, "direction", did, dir_rec["revision"])
        summary, desk_count = _brief_and_desk_count(root, dir_rec, records)
        directions_data.append({
            "record": dir_rec,
            "revision": eff_rev,
            "rule": rules_by_dir.get(did),
            "summary": summary,
            "desk_count": desk_count,
        })
    return directions_data, raw_projects


def enrich_selected_projects(
    root: Path,
    selected: Sequence[tuple[Path, Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    enriched: list[dict[str, Any]] = []
    records: dict[Path, Any] = {}
    for _, p_rec in selected:
        pid = str(p_rec["id"])
        eff_rev = state_store.effective_revision(root, "project", pid, p_rec["revision"])
        summary, _ = _brief_and_desk_count(root, p_rec, records)
        enriched.append({
            "record": p_rec,
            "revision": eff_rev,
            "summary": summary,
        })
    return enriched


def collect_people_context(
    root: Path,
) -> tuple[list[Mapping[str, Any]], str | None, set[str], dict[str, Any] | None, dict[str, str]]:
    owner_ctx: dict[str, Any] | None = None
    team_member_ids: set[str] = set()
    owner_id: str | None = None
    try:
        ctx = people_api.Teams(root).context(limit=20)
        if ctx.get("owner"):
            owner_id = str(ctx["owner"]["id"])
            team_member_ids.add(owner_id)
        if ctx.get("team") and ctx["team"].get("members"):
            for m in ctx["team"]["members"]:
                team_member_ids.add(str(m["id"]))
        owner_ctx = dict(ctx)
    except (OSError, ValueError):
        pass

    unit_by_person: dict[str, str] = {}
    try:
        listing = people_api.list_people(root, status="all", limit=100)
        for row in listing.get("items") or ():
            units = row.get("units") or ()
            if units:
                unit_by_person[str(row["id"])] = str(units[0]["name"])
    except (OSError, ValueError):
        pass

    people_svc = people_api.People(root)
    people_records: list[Mapping[str, Any]] = [p_rec for _, _, p_rec in people_svc.cards()]
    return people_records, owner_id, team_member_ids, owner_ctx, unit_by_person


def collect_active_krs(
    root: Path,
    direction: str | None,
    raw_projects: Sequence[tuple[Path, Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    plan_svc = planning.Planning(root)
    kr_svc = okr_api.KeyResults(root)
    active_plans: dict[str, str] = {}
    for _, _, p_rec, _ in plan_svc.entries("plan"):
        if closed_metadata(p_rec) is None:
            active_plans[str(p_rec["id"])] = str(p_rec["title"])
    objectives = {
        g["id"]: g
        for g in kr_svc.iter_objectives()
        if g["planId"] in active_plans and (not direction or g.get("direction") == direction)
    }
    project_cache = {
        p_rec["id"]: {"id": p_rec["id"], "title": p_rec["title"], "path": p_path.relative_to(root).as_posix()}
        for p_path, p_rec in raw_projects
    }
    kr_items: list[dict[str, Any]] = []
    for _, _, kr_rec, _ in kr_svc.entries():
        objective_id = kr_rec.get("objective_id")
        goal = objectives.get(objective_id) if objective_id else None
        if not goal:
            continue
        ctx_ids = [str(c["id"]) for c in okr_api.context_projects(root, kr_rec, project_cache)]
        kr_items.append({
            "kr": kr_rec,
            "goal": goal,
            "plan_title": active_plans[goal["planId"]],
            "context_project_ids": ctx_ids,
        })
    return kr_items

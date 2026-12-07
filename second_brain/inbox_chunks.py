"""Local-LLM friendly windowed Inbox triage: prepare_chunk -> apply_chunk."""

from __future__ import annotations

from collections import defaultdict
import json
import os
from pathlib import Path
import re
import secrets
import time
from typing import Any, Mapping
import unicodedata

from . import (batch, brief, cycles, direction_overview, inbox, inbox_core, okr, okr_links,
               people, planning, project_layout, routing, state_store, storage, teams)

_CHUNK_ID_RE = re.compile(r"^chk_[0-9a-f]{12}$")
_SESSION_TTL_SECONDS = 24 * 3600
_NON_WORD_RE = re.compile(r"[^\w]+", re.UNICODE)


def _soft_norm(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text or "").casefold().replace("ё", "е")
    return _NON_WORD_RE.sub(" ", folded).strip()


def _anchor_matches_line(anchor: str, line_text: str) -> bool:
    norm_a = _soft_norm(anchor)
    if not norm_a:
        return True
    norm_l = _soft_norm(line_text)
    if not norm_l:
        return False
    if norm_a in norm_l:
        return True
    tokens = [tok for tok in norm_a.split() if len(tok) >= 2] or norm_a.split()
    if not tokens:
        return True
    line_words = set(norm_l.split())
    return all(tok in line_words or tok in norm_l for tok in tokens)


def _sessions_dir(root: Path) -> Path:
    folder = storage.inside_vault(root, ".second-brain/chunk_sessions")
    folder.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(folder, 0o700)
    except OSError:
        pass
    return folder


def _prune_old_sessions(folder: Path) -> None:
    cutoff = time.time() - _SESSION_TTL_SECONDS
    for entry in folder.glob("chk_*.json"):
        try:
            if entry.stat().st_mtime < cutoff:
                entry.unlink(missing_ok=True)
        except OSError:
            continue


def _save_session(root: Path, session: dict) -> Path:
    folder = _sessions_dir(root)
    _prune_old_sessions(folder)
    path = storage.inside_vault(root, f".second-brain/chunk_sessions/{session['chunkId']}.json")
    raw = json.dumps(session, ensure_ascii=False, indent=2).encode("utf-8")
    with storage.staged_write(path, raw) as staged:
        try:
            os.chmod(staged, 0o600)
        except OSError:
            pass
        os.replace(staged, path)
    return path


def _load_session(root: Path, chunk_id: str) -> dict:
    if not isinstance(chunk_id, str) or not _CHUNK_ID_RE.fullmatch(chunk_id):
        raise ValueError("Укажите корректный chunk_id вида chk_XXXXXXXXXXXX из prepare_chunk.")
    path = storage.inside_vault(root, f".second-brain/chunk_sessions/{chunk_id}.json")
    if not path.is_file() or path.is_symlink():
        raise FileNotFoundError("Сессия разбора чанка не найдена или устарела. Вызовите prepare_chunk заново.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError("Файл сессии чанка повреждён. Вызовите prepare_chunk заново.") from error
    if not isinstance(data, dict) or data.get("chunkId") != chunk_id:
        raise ValueError("Некорректные данные сессии чанка.")
    return data


def _brief_and_desk_count(root: Path, record: Mapping[str, Any]) -> tuple[str | None, int]:
    try:
        _, entries, _ = project_layout.parse_layout(record, root=root)
    except ValueError:
        return None, 0
    summary = None
    desk_count = 0
    for entry, _, _ in entries:
        if entry["field"] == "brief" and entry.get("text") and summary is None:
            summary = entry["text"]
        elif entry["field"] == "desk" and entry.get("text"):
            desk_count += 1
    return summary, desk_count


def _clip(text: str | None, limit: int) -> str | None:
    if not text:
        return None
    clean = " ".join(text.split())
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip(" ,;:-") + "…"


def _text_mentions(haystack_norm: str, names: list[str]) -> bool:
    for raw in names:
        needle = _soft_norm(raw)
        if len(needle) >= 3 and needle in haystack_norm:
            return True
    return False


def _select_target(root: Path, path: str | None):
    """Locate target text file and its current lines/digest/remaining lines."""
    batch_svc = batch.Batch(root)
    inbox_svc = batch_svc.inbox
    pending = batch_svc.pending()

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
        rel_path = selected_item["path"]
        digest = selected_item["revision"]
    else:
        matched = next((item for item in pending if item["path"] == path), None)
        if matched is not None:
            if matched["status"] in ("attachment", "unreadable", "damaged"):
                return {"status": matched["status"], "nextItem": matched, "message": "Этот файл нельзя разбирать окнами как текст."}
            rel_path = matched["path"]
            digest = matched["revision"]
        else:
            incoming = inbox_svc.incoming(path)
            raw = incoming.read_bytes()
            rel_path = incoming.relative_to(root).as_posix()
            digest = inbox_core.bytes_digest(raw)

    receipt_path = inbox_svc.receipt(digest)
    previous = inbox_svc.receipt_bytes(receipt_path, digest)
    jobs, questions = inbox_core.read_journal(previous, digest, root=root)
    remainder = inbox_core.manual_remainder(previous, root=root, digest=digest)
    if inbox_core.INITIAL_JOB in jobs:
        return {
            "status": "complete" if jobs[inbox_core.INITIAL_JOB]["done"] and not questions else "resume",
            "path": rel_path,
            "revision": digest,
            "openQuestions": len(questions),
        }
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
            raise storage.ConflictError("Входящий файл изменился. Перечитайте очередь.")
    lines = inbox_core.decode_lines(raw)
    is_markdown = Path(rel_path).suffix.lower() == ".md"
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


def prepare_chunk(
    root: Path | str,
    *,
    path: str | None = None,
    start_line: int | None = None,
    window_size: int = 40,
    overlap: int = 5,
    direction: str | None = None,
    include_krs: bool = True,
) -> dict:
    """Build a compact Local-LLM friendly prompt packet with short aliases (D/P/U/K) for one Inbox window."""
    if type(window_size) is not int or not 10 <= window_size <= 60:
        raise ValueError("Параметр window_size должен быть целым числом от 10 до 60.")
    if type(overlap) is not int or not 0 <= overlap <= 10:
        raise ValueError("Параметр overlap должен быть целым числом от 0 до 10.")
    if start_line is not None and (type(start_line) is not int or start_line < 1):
        raise ValueError("Параметр start_line должен быть положительным целым числом.")
    if type(include_krs) is not bool:
        raise ValueError("Параметр include_krs должен быть логическим значением.")

    root = Path(inbox_core.ensure_inbox_folders(root))
    with storage.vault_lock(root, write=False):
        target = _select_target(root, path)
        if target["status"] != "ok":
            return target

        lines = target["lines"]
        total_lines = len(lines)
        remaining_lines = target["remaining_lines"]
        if not remaining_lines:
            return {
                "status": "complete",
                "path": target["path"],
                "revision": target["revision"],
                "totalLines": total_lines,
                "remainingLines": 0,
                "openQuestions": target["open_questions"],
            }

        win_start = start_line if start_line is not None else remaining_lines[0]
        if win_start > total_lines:
            raise ValueError(f"В файле только {total_lines} строк, запрошена строка {win_start}.")
        win_end = min(total_lines, win_start + window_size - 1)
        window_review = [n for n in remaining_lines if win_start <= n <= win_end]
        if start_line is None and not window_review:
            win_start = remaining_lines[0]
            win_end = min(total_lines, win_start + window_size - 1)
            window_review = [n for n in remaining_lines if win_start <= n <= win_end]

        context_before = [
            {"n": n, "text": lines[n - 1]}
            for n in range(max(1, win_start - overlap), win_start)
            if lines[n - 1].strip()
        ]
        window_lines = [
            {"n": n, "text": lines[n - 1]}
            for n in range(win_start, win_end + 1)
            if lines[n - 1].strip()
        ]
        chunk_norm = _soft_norm(" ".join(row["text"] for row in (*context_before, *window_lines)))

        # Gather directions, active projects, and routing rules
        scope = (direction,) if direction else None
        raw_directions = []
        raw_projects = []
        for rec_path, rec in storage.iter_records(root, direction_ids=scope):
            if rec["type"] == "direction":
                raw_directions.append((rec_path, rec))
            elif rec["type"] == "project":
                if not direction_overview.is_closed_project_status(rec.get("status")):
                    raw_projects.append((rec_path, rec))
        if direction and not raw_directions:
            raise ValueError("Указанное направление не найдено.")

        raw_directions.sort(key=lambda pair: (pair[1]["title"].casefold(), pair[1]["id"]))
        rules_by_dir = {r["direction"]: r for r in routing.Routing(root).rules()}

        dir_code_by_id = {}
        session_dirs = {}
        prompt_dirs = []
        for idx, (_, rec) in enumerate(raw_directions, 1):
            code = f"D{idx}"
            did = rec["id"]
            dir_code_by_id[did] = code
            rule = rules_by_dir.get(did)
            eff_rev = state_store.effective_revision(root, "direction", did, rec["revision"])
            summary, desk_count = _brief_and_desk_count(root, rec)
            dir_fields = list(rule["direction_fields"]) if rule else ["event", "summary", "desk"]
            proj_fields = list(rule["project_fields"]) if rule else ["event", "summary"]
            person_vis = list(rule["person_visibilities"]) if rule else []
            session_dirs[code] = {
                "id": did,
                "title": rec["title"],
                "revision": eff_rev,
                "rule_revision": rule["revision"] if rule else None,
                "direction_fields": dir_fields,
                "project_fields": proj_fields,
                "person_visibilities": person_vis,
            }
            prompt_entry = {
                "code": code,
                "title": rec["title"],
                "deskCount": desk_count,
                "allowedDirectionFields": dir_fields,
                "allowedProjectFields": proj_fields,
                "allowedPersonVisibilities": person_vis,
            }
            if summary:
                prompt_entry["brief"] = _clip(summary, 180)
            if rule and rule.get("instructions"):
                prompt_entry["ruleSummary"] = _clip(rule["instructions"], 240)
            prompt_dirs.append(prompt_entry)

        # Rank active projects: mentioned in current chunk first, then alphabetical, capped at 30
        ranked_projects = []
        for p_path, p_rec in raw_projects:
            names = [p_rec["title"], *(p_rec.get("aliases") or ())]
            mentioned = _text_mentions(chunk_norm, names)
            ranked_projects.append((not mentioned, p_rec["title"].casefold(), p_rec["id"], p_path, p_rec))
        ranked_projects.sort(key=lambda item: (item[0], item[1], item[2]))

        proj_code_by_id = {}
        session_projects = {}
        prompt_projects = []
        for idx, (_, _, pid, _, p_rec) in enumerate(ranked_projects[:30], 1):
            code = f"P{idx}"
            proj_code_by_id[pid] = code
            d_id = p_rec.get("direction")
            d_code = dir_code_by_id.get(d_id) if d_id else None
            eff_rev = state_store.effective_revision(root, "project", pid, p_rec["revision"])
            summary, _ = _brief_and_desk_count(root, p_rec)
            session_projects[code] = {
                "id": pid,
                "title": p_rec["title"],
                "direction": d_id,
                "direction_code": d_code,
                "revision": eff_rev,
            }
            p_out = {"code": code, "dir": d_code, "title": p_rec["title"]}
            if p_rec.get("status"):
                p_out["status"] = p_rec["status"]
            if p_rec.get("due"):
                p_out["due"] = p_rec["due"]
            if summary:
                p_out["brief"] = _clip(summary, 120)
            prompt_projects.append(p_out)

        # Gather owner context + people (owner & team + mentioned in chunk first, capped at 30)
        owner_ctx = None
        team_member_ids = set()
        owner_id = None
        try:
            ctx = teams.Teams(root).context(limit=20)
            if ctx.get("owner"):
                owner_id = ctx["owner"]["id"]
                team_member_ids.add(owner_id)
            if ctx.get("team") and ctx["team"].get("members"):
                for m in ctx["team"]["members"]:
                    team_member_ids.add(m["id"])
            owner_ctx = ctx
        except (OSError, ValueError):
            pass

        people_svc = people.People(root)
        ranked_people = []
        for p_path, _, p_rec in people_svc.cards():
            pid = p_rec["id"]
            names = [p_rec["title"], *(p_rec.get("aliases") or ())]
            mentioned = _text_mentions(chunk_norm, names)
            in_team = pid in team_member_ids
            ranked_people.append((not mentioned, not in_team, p_rec["title"].casefold(), pid, p_rec))
        ranked_people.sort(key=lambda item: (item[0], item[1], item[2], item[3]))

        person_code_by_id = {}
        session_people = {}
        prompt_people = []
        for idx, (_, _, _, pid, p_rec) in enumerate(ranked_people[:30], 1):
            code = f"U{idx}"
            person_code_by_id[pid] = code
            session_people[code] = {
                "id": pid,
                "name": p_rec["title"],
                "aliases": list(p_rec.get("aliases") or ()),
            }
            u_out = {"code": code, "name": p_rec["title"]}
            if p_rec.get("aliases"):
                u_out["aliases"] = list(p_rec["aliases"])
            if pid == owner_id:
                u_out["isOwner"] = True
            elif pid in team_member_ids:
                u_out["inOwnerTeam"] = True
            prompt_people.append(u_out)

        compact_owner = None
        if owner_ctx and owner_ctx.get("owner"):
            compact_owner = {
                "ownerCode": person_code_by_id.get(owner_id),
                "ownerName": owner_ctx["owner"]["name"],
                "teamName": (owner_ctx.get("team") or {}).get("name"),
                "teamCodes": [
                    person_code_by_id[m["id"]]
                    for m in ((owner_ctx.get("team") or {}).get("members") or ())
                    if m["id"] in person_code_by_id
                ],
            }

        # Gather active Key Results (K1..Kk) for Stage 3.5 / 4 proactive KR initiative detection
        session_krs = {}
        prompt_krs = []
        if include_krs:
            plan_svc = planning.Planning(root)
            kr_svc = okr.KeyResults(root)
            active_plans = {}
            for _, _, p_rec, _ in plan_svc.entries("plan"):
                if cycles.closed_metadata(p_rec) is None:
                    active_plans[p_rec["id"]] = p_rec["title"]
            objectives = {
                g["id"]: g for g in kr_svc.iter_objectives()
                if g["planId"] in active_plans and (not direction or g.get("direction") == direction)
            }
            project_cache = {
                p_rec["id"]: {"id": p_rec["id"], "title": p_rec["title"], "path": p_path.relative_to(root).as_posix()}
                for p_path, p_rec in raw_projects
            }
            kr_rows = []
            for _, _, kr_rec, _ in kr_svc.entries():
                goal = objectives.get(kr_rec.get("objective_id"))
                if not goal:
                    continue
                ctx_codes = [
                    proj_code_by_id[c["id"]]
                    for c in okr_links.context_projects(root, kr_rec, project_cache)
                    if c["id"] in proj_code_by_id
                ]
                kr_rows.append((goal["title"].casefold(), kr_rec["title"].casefold(), kr_rec["id"], kr_rec, goal, ctx_codes))
            kr_rows.sort(key=lambda item: (item[0], item[1], item[2]))
            for idx, (_, _, kr_id, kr_rec, goal, ctx_codes) in enumerate(kr_rows[:25], 1):
                code = f"K{idx}"
                d_code = dir_code_by_id.get(goal.get("direction"))
                session_krs[code] = {
                    "id": kr_id,
                    "title": kr_rec["title"],
                    "objectiveId": goal["id"],
                    "objectiveTitle": goal["title"],
                    "planId": goal["planId"],
                    "planTitle": active_plans[goal["planId"]],
                    "direction": goal.get("direction"),
                    "direction_code": d_code,
                    "revision": kr_rec["revision"],
                }
                k_out = {
                    "code": code,
                    "dir": d_code,
                    "plan": active_plans[goal["planId"]],
                    "title": _clip(kr_rec["title"], 140),
                }
                if ctx_codes:
                    k_out["projects"] = ctx_codes
                prompt_krs.append(k_out)

        chunk_id = "chk_" + secrets.token_hex(6)
        remaining_after = [n for n in remaining_lines if not win_start <= n <= win_end]
        session = {
            "chunkId": chunk_id,
            "createdAt": time.time(),
            "path": target["path"],
            "revision": target["revision"],
            "window": [win_start, win_end],
            "totalLines": total_lines,
            "markdown": target["is_markdown"],
            "directions": session_dirs,
            "projects": session_projects,
            "people": session_people,
            "keyResults": session_krs,
        }
        _save_session(root, session)

        return {
            "status": "ready",
            "chunkId": chunk_id,
            "file": {
                "path": target["path"],
                "totalLines": total_lines,
                "window": {"start": win_start, "end": win_end},
                "reviewLines": window_review,
                "remainingBefore": len(remaining_lines),
                "remainingAfter": len(remaining_after),
                "nextStart": remaining_after[0] if remaining_after else None,
            },
            **({"owner": compact_owner} if compact_owner else {}),
            "directions": prompt_dirs,
            "projects": prompt_projects,
            "people": prompt_people,
            **({"keyResults": prompt_krs} if include_krs else {}),
            "contextBefore": context_before,
            "lines": window_lines,
            "protocolHint": (
                "Вызови inbox_manage(action='apply_chunk', chunk_id=chunkId, actions=[...]). "
                "Используй коды D1../P1../U1../K1.., line (или line_start+line_end) и короткий anchor (2–4 слова из строки). "
                "Для новой проектной инициативы (вне OKR по умолчанию) добавь kind='suggest_project', "
                "для дополнительной задачи к существующему КР — kind='suggest_okr_task'."
            ),
        }


def _resolve_code(value, mapping: dict, *, kind_label: str):
    """Resolve short alias (D1/P1/U1/K1) or accept an existing real ID directly."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Укажите код {kind_label}.")
    token = value.strip()
    upper = token.upper()
    if upper in mapping:
        return upper, mapping[upper]
    for code, item in mapping.items():
        if item.get("id") == token:
            return code, item
    raise ValueError(f"Неизвестный код {kind_label}: {token}.")


def _resolve_line_and_quote(action: dict, lines: list[str], win_start: int, win_end: int):
    """Resolve line/line_start..line_end + soft anchor to exact (line_num, verbatim_quote, adjusted, mismatch)."""
    anchor = action.get("anchor")
    legacy_quote = action.get("quote")
    probe = anchor if isinstance(anchor, str) and anchor.strip() else (legacy_quote if isinstance(legacy_quote, str) and legacy_quote.strip() else None)

    has_range = "line_start" in action or "line_end" in action
    if has_range:
        ls, le = action.get("line_start"), action.get("line_end")
        if type(ls) is not int or type(le) is not int or ls > le or le - ls > 10:
            raise ValueError("Укажите корректный диапазон line_start..line_end (не более 10 строк).")
        if ls < win_start or le > win_end:
            raise ValueError(f"Диапазон {ls}–{le} выходит за пределы окна [{win_start}, {win_end}].")
        if probe:
            matches = [n for n in range(ls, le + 1) if _anchor_matches_line(probe, lines[n - 1])]
            if matches:
                # Prefer exact normalized substring match first, otherwise first match in range
                norm_p = _soft_norm(probe)
                exact = [n for n in matches if norm_p in _soft_norm(lines[n - 1])]
                chosen = exact[0] if exact else matches[0]
                return chosen, _pick_quote(lines[chosen - 1], legacy_quote), False, None
            return ls, lines[ls - 1].strip() or lines[ls - 1], False, f"Якорь «{probe}» не подтверждён в строках {ls}–{le}."
        non_empty = [n for n in range(ls, le + 1) if lines[n - 1].strip()]
        chosen = non_empty[0] if non_empty else ls
        return chosen, _pick_quote(lines[chosen - 1], legacy_quote), False, None

    line_num = action.get("line")
    if type(line_num) is not int or not win_start <= line_num <= win_end:
        raise ValueError(f"Номер строки {line_num!r} должен входить в окно [{win_start}, {win_end}].")
    if not probe:
        return line_num, _pick_quote(lines[line_num - 1], legacy_quote), False, None
    if _anchor_matches_line(probe, lines[line_num - 1]):
        return line_num, _pick_quote(lines[line_num - 1], legacy_quote), False, None
    # Soft ±2 line tolerance inside the same window when anchor uniquely matches one neighbor
    lo, hi = max(win_start, line_num - 2), min(win_end, line_num + 2)
    nearby = [n for n in range(lo, hi + 1) if n != line_num and _anchor_matches_line(probe, lines[n - 1])]
    if len(nearby) == 1:
        chosen = nearby[0]
        return chosen, _pick_quote(lines[chosen - 1], legacy_quote), True, None
    return line_num, lines[line_num - 1].strip() or lines[line_num - 1], False, f"Якорь «{probe}» не подтверждён текстом строки {line_num}."


def _pick_quote(full_line: str, legacy_quote: str | None) -> str:
    if isinstance(legacy_quote, str) and legacy_quote.strip() and legacy_quote in full_line:
        return legacy_quote
    return full_line.strip() or full_line


def apply_chunk(
    root: Path | str,
    *,
    chunk_id: str,
    actions: list[dict],
    default_context: bool = False,
    suggestions: list[dict] | None = None,
) -> dict:
    """Resolve short aliases and coordinate+anchor links from a chunk session and apply via Batch."""
    if not isinstance(actions, list):
        raise ValueError("Параметр actions должен быть списком действий.")
    if type(default_context) is not bool:
        raise ValueError("Параметр default_context должен быть логическим значением.")
    if suggestions is not None and not isinstance(suggestions, list):
        raise ValueError("Параметр suggestions должен быть списком предложений.")

    root = Path(inbox_core.ensure_inbox_folders(root))
    session = _load_session(root, chunk_id)
    win_start, win_end = session["window"]
    digest = session["revision"]

    # Read verified original or incoming bytes for exact quote extraction
    inbox_svc = inbox.Inbox(root)
    ext = Path(session["path"]).suffix.lower()
    original = inbox_svc.original_path(digest, ext)
    if original.exists():
        raw = original.read_bytes()
        if inbox_core.bytes_digest(raw) != digest:
            raise storage.ConflictError("Архивный оригинал изменился.")
    else:
        incoming = inbox_svc.incoming(session["path"])
        raw = incoming.read_bytes()
        if inbox_core.bytes_digest(raw) != digest:
            raise storage.ConflictError("Входящий файл изменился после prepare_chunk. Вызовите prepare_chunk заново.")
    lines = inbox_core.decode_lines(raw)

    dir_map = session["directions"]
    proj_map = session["projects"]
    people_map = session["people"]
    kr_map = session.get("keyResults") or {}

    expanded_actions: list[dict] = []
    resolved_suggestions: list[dict] = []
    anchor_adjustments: list[dict] = []
    anchor_mismatches: list[dict] = []

    def _record_suggestion(item: dict):
        kind = item.get("kind")
        line_num, quote, adjusted, mismatch = _resolve_line_and_quote(item, lines, win_start, win_end)
        if adjusted:
            anchor_adjustments.append({"requested": item.get("line") or item.get("line_start"), "resolved": line_num, "kind": kind})
        if mismatch:
            anchor_mismatches.append({"line": line_num, "kind": kind, "reason": mismatch})
            return
        if kind == "suggest_project":
            raw_dir = item.get("direction") or item.get("target")
            d_code, d_info = _resolve_code(raw_dir, dir_map, kind_label="направления (D)")
            title = (item.get("title") or "").strip()
            if not title:
                raise ValueError("Для suggest_project укажите название проекта (title).")
            resolved_suggestions.append({
                "kind": "suggest_project",
                "defaultScope": "offplan",
                "directionCode": d_code,
                "directionId": d_info["id"],
                "directionTitle": d_info["title"],
                "title": title,
                "reason": item.get("reason") or "Предложено оформить в проект вне OKR по умолчанию.",
                "line": line_num,
                "quote": quote,
            })
        elif kind == "suggest_okr_task":
            raw_kr = item.get("kr") or item.get("target")
            k_code, k_info = _resolve_code(raw_kr, kr_map, kind_label="КР (K)")
            title = (item.get("title") or "").strip()
            if not title:
                raise ValueError("Для suggest_okr_task укажите название задачи/инициативы (title).")
            resolved_suggestions.append({
                "kind": "suggest_okr_task",
                "krCode": k_code,
                "krId": k_info["id"],
                "krTitle": k_info["title"],
                "planId": k_info["planId"],
                "planTitle": k_info["planTitle"],
                "title": title,
                "reason": item.get("reason") or "Предложено добавить как дополнительную задачу в существующий КР.",
                "line": line_num,
                "quote": quote,
            })
        else:
            raise ValueError(f"Неподдерживаемый тип предложения: {kind}.")

    for raw_action in actions:
        if not isinstance(raw_action, dict):
            raise ValueError("Каждый элемент actions должен быть объектом.")
        kind = raw_action.get("kind")
        if kind in ("suggest_project", "suggest_okr_task"):
            _record_suggestion(raw_action)
            continue

        # Shorthand context over multiple lines: {"kind": "context", "lines": [1, 2, 3]}
        if kind == "context" and "lines" in raw_action:
            batch_lines = raw_action["lines"]
            if not isinstance(batch_lines, list) or not all(type(n) is int for n in batch_lines):
                raise ValueError("Для context.lines передайте список целых номеров строк.")
            for n in batch_lines:
                if not win_start <= n <= win_end:
                    raise ValueError(f"Строка {n} в context.lines выходит за пределы окна [{win_start}, {win_end}].")
                if not lines[n - 1].strip():
                    continue
                expanded_actions.append({"kind": "context", "line": n, "quote": lines[n - 1].strip()})
            continue

        line_num, quote, adjusted, mismatch = _resolve_line_and_quote(raw_action, lines, win_start, win_end)
        if adjusted:
            anchor_adjustments.append({
                "requested": raw_action.get("line") or raw_action.get("line_start"),
                "resolved": line_num,
                "kind": kind,
            })
        if mismatch is not None and kind not in ("context", "triage"):
            anchor_mismatches.append({"line": line_num, "kind": kind, "reason": mismatch})
            expanded_actions.append({
                "kind": "triage",
                "line": line_num,
                "quote": quote,
                "reason": f"{mismatch} Требуется проверка владельца.",
            })
            continue

        if kind == "context":
            if not lines[line_num - 1].strip():
                continue
            expanded_actions.append({"kind": "context", "line": line_num, "quote": quote})
            continue

        if kind == "triage":
            reason = raw_action.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError("Для triage укажите причину (reason).")
            expanded_actions.append({"kind": "triage", "line": line_num, "quote": quote, "reason": reason.strip()})
            continue

        # Allow project_event targeting D-code or project=None to route cleanly to direction_event
        if kind == "project_event":
            raw_target = raw_action.get("target") or raw_action.get("project")
            if raw_target is None or (isinstance(raw_target, str) and raw_target.strip().upper() in dir_map):
                kind = "direction_event"

        if kind in ("direction_event", "direction_desk", "direction"):
            raw_dir = raw_action.get("target") or raw_action.get("direction")
            _, d_info = _resolve_code(raw_dir, dir_map, kind_label="направления (D)")
            act = {
                "kind": kind,
                "direction": d_info["id"],
                "rule_revision": d_info["rule_revision"],
                "expected_revision": d_info["revision"],
                "line": line_num,
                "quote": quote,
            }
            if kind == "direction":
                act["field"] = raw_action.get("field") or "next_step"
                act["value"] = raw_action.get("value")
            else:
                for opt in ("text", "date", "summary"):
                    if raw_action.get(opt) is not None:
                        act[opt] = raw_action[opt]
            expanded_actions.append(act)
            continue

        if kind in ("project_event", "project"):
            raw_proj = raw_action.get("target") or raw_action.get("project")
            _, p_info = _resolve_code(raw_proj, proj_map, kind_label="проекта (P)")
            d_code = p_info.get("direction_code")
            if d_code and d_code in dir_map:
                d_info = dir_map[d_code]
            elif raw_action.get("direction"):
                _, d_info = _resolve_code(raw_action["direction"], dir_map, kind_label="направления (D)")
            else:
                raise ValueError(f"У проекта «{p_info['title']}» не указано направление.")
            act = {
                "kind": kind,
                "direction": d_info["id"],
                "rule_revision": d_info["rule_revision"],
                "project": p_info["id"],
                "expected_revision": p_info["revision"],
                "line": line_num,
                "quote": quote,
            }
            if kind == "project":
                act["field"] = raw_action.get("field")
                act["value"] = raw_action.get("value")
            else:
                for opt in ("text", "date", "summary"):
                    if raw_action.get(opt) is not None:
                        act[opt] = raw_action[opt]
            expanded_actions.append(act)
            continue

        if kind == "person":
            raw_dir = raw_action.get("direction")
            _, d_info = _resolve_code(raw_dir, dir_map, kind_label="направления (D)")
            raw_person = raw_action.get("target") if "target" in raw_action else raw_action.get("person")
            if isinstance(raw_person, str):
                _, u_info = _resolve_code(raw_person, people_map, kind_label="человека (U)")
                person_choice = {"id": u_info["id"]}
            elif isinstance(raw_person, dict):
                person_choice = dict(raw_person)
            else:
                raise ValueError("Для person укажите код U1.. или объект {'new': true, 'name': '...'}.")
            expanded_actions.append({
                "kind": "person",
                "direction": d_info["id"],
                "rule_revision": d_info["rule_revision"],
                "person": person_choice,
                "fact_kind": raw_action.get("fact_kind") or "fact",
                "visibility": raw_action.get("visibility") or "shared",
                "line": line_num,
                "quote": quote,
            })
            continue

        raise ValueError(
            "Укажите вид действия: direction_event, direction_desk, direction, "
            "project_event, project, person, triage, context, suggest_project или suggest_okr_task."
        )

    for extra in (suggestions or []):
        if not isinstance(extra, dict):
            raise ValueError("Каждый элемент suggestions должен быть объектом.")
        _record_suggestion(extra)

    batch_result = batch.Batch(root).apply({
        "path": session["path"],
        "revision": digest,
        "window": [win_start, win_end],
        "default_context": default_context,
        "actions": expanded_actions,
    })

    return {
        "chunkId": chunk_id,
        "path": batch_result["path"],
        "processedPath": batch_result["processedPath"],
        "window": [win_start, win_end],
        "appliedCount": len(batch_result["applied"]),
        "triageCount": len(batch_result["triage"]),
        "contextCount": batch_result["context"],
        "applied": batch_result["applied"],
        "triage": batch_result["triage"],
        "remainingLines": batch_result.get("remainingLines", 0),
        "nextStart": batch_result.get("nextStart"),
        "fileComplete": batch_result.get("fileComplete", False),
        "check": {"status": (batch_result.get("check") or {}).get("status")},
        **({"anchorAdjustments": anchor_adjustments} if anchor_adjustments else {}),
        **({"anchorMismatches": anchor_mismatches} if anchor_mismatches else {}),
        **({"suggestions": resolved_suggestions} if resolved_suggestions else {}),
        **({"archiveIssue": batch_result["archiveIssue"]} if batch_result.get("archiveIssue") else {}),
    }

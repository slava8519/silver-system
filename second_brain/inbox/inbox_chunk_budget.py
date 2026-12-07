"""Catalog reuse and UTF-8 byte-budget fitting for Inbox prepare_chunk."""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from . import inbox_chunk_plan


def json_bytes(payload: Any) -> int:
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _next_code_num(mapping: Mapping[str, Any], prefix: str) -> int:
    highest = 0
    for code in mapping:
        if isinstance(code, str) and code.startswith(prefix) and code[len(prefix) :].isdigit():
            highest = max(highest, int(code[len(prefix) :]))
    return highest + 1


def reuse_catalog(
    prev_session: Mapping[str, Any],
    *,
    fresh_dirs: Mapping[str, Mapping[str, Any]],
    fresh_projects: Mapping[str, Mapping[str, Any]],
    fresh_people: Mapping[str, Mapping[str, Any]],
    fresh_krs: Mapping[str, Mapping[str, Any]],
    prompt_projects_by_id: Mapping[str, Mapping[str, Any]],
    prompt_people_by_id: Mapping[str, Mapping[str, Any]],
    mentioned_project_ids: set[str],
    mentioned_person_ids: set[str],
) -> tuple[
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
    dict[str, list[dict[str, Any]]],
]:
    """Preserve prior D/P/U/K codes while refreshing live revisions and appending newly mentioned deltas."""
    fresh_dir_by_id = {str(v["id"]): v for v in fresh_dirs.values()}
    fresh_proj_by_id = {str(v["id"]): v for v in fresh_projects.values()}
    fresh_person_by_id = {str(v["id"]): v for v in fresh_people.values()}
    fresh_kr_by_id = {str(v["id"]): v for v in fresh_krs.values()}

    session_dirs: dict[str, dict[str, Any]] = {}
    dir_code_by_id: dict[str, str] = {}
    for code, old in (prev_session.get("directions") or {}).items():
        did = str(old["id"])
        live = fresh_dir_by_id.get(did)
        session_dirs[code] = dict(live) if live is not None else dict(old)
        dir_code_by_id[did] = code

    session_projects: dict[str, dict[str, Any]] = {}
    seen_proj_ids: set[str] = set()
    for code, old in (prev_session.get("projects") or {}).items():
        pid = str(old["id"])
        live = fresh_proj_by_id.get(pid)
        merged = dict(live) if live is not None else dict(old)
        d_id = merged.get("direction")
        merged["direction_code"] = dir_code_by_id.get(str(d_id)) if d_id else merged.get("direction_code")
        session_projects[code] = merged
        seen_proj_ids.add(pid)

    delta_projects: list[dict[str, Any]] = []
    next_p = _next_code_num(session_projects, "P")
    for pid in sorted(mentioned_project_ids - seen_proj_ids):
        live = fresh_proj_by_id.get(pid)
        if live is None:
            continue
        code = f"P{next_p}"
        next_p += 1
        d_id = live.get("direction")
        d_code = dir_code_by_id.get(str(d_id)) if d_id else None
        session_projects[code] = {**live, "direction_code": d_code}
        p_prompt = dict(prompt_projects_by_id.get(pid) or {"title": live["title"]})
        p_prompt["code"] = code
        p_prompt["dir"] = d_code
        delta_projects.append(p_prompt)

    session_people: dict[str, dict[str, Any]] = {}
    seen_person_ids: set[str] = set()
    for code, old in (prev_session.get("people") or {}).items():
        uid = str(old["id"])
        live = fresh_person_by_id.get(uid)
        session_people[code] = dict(live) if live is not None else dict(old)
        seen_person_ids.add(uid)

    delta_people: list[dict[str, Any]] = []
    next_u = _next_code_num(session_people, "U")
    for uid in sorted(mentioned_person_ids - seen_person_ids):
        live = fresh_person_by_id.get(uid)
        if live is None:
            continue
        code = f"U{next_u}"
        next_u += 1
        session_people[code] = dict(live)
        u_prompt = dict(prompt_people_by_id.get(uid) or {"name": live["name"]})
        u_prompt["code"] = code
        delta_people.append(u_prompt)

    session_krs: dict[str, dict[str, Any]] = {}
    for code, old in (prev_session.get("keyResults") or {}).items():
        kid = str(old["id"])
        live = fresh_kr_by_id.get(kid)
        merged = dict(live) if live is not None else dict(old)
        d_id = merged.get("direction")
        merged["direction_code"] = dir_code_by_id.get(str(d_id)) if d_id else merged.get("direction_code")
        session_krs[code] = merged

    delta: dict[str, list[dict[str, Any]]] = {}
    if delta_projects:
        delta["projects"] = delta_projects
    if delta_people:
        delta["people"] = delta_people
    return session_dirs, session_projects, session_people, session_krs, delta


def shrink_catalog_for_budget(
    response: dict[str, Any],
    *,
    max_chars: int,
    mentioned_proj_codes: set[str],
    mentioned_person_codes: set[str],
) -> None:
    """Trim verbose catalog fields in-place when full Window-1 catalog exceeds 55% of max_chars."""
    target = int(max_chars * 0.55)
    cat_keys = ("owner", "directions", "projects", "people", "keyResults")

    def cat_size() -> int:
        return sum(json_bytes(response[k]) for k in cat_keys if k in response)

    if cat_size() <= target:
        return

    # Pass 1: tighten verbose summaries/briefs and aliases
    for d in response.get("directions") or ():
        if "brief" in d:
            d["brief"] = inbox_chunk_plan.clip(d["brief"], 75)
        if "ruleSummary" in d:
            d["ruleSummary"] = inbox_chunk_plan.clip(d["ruleSummary"], 80)
    for p in response.get("projects") or ():
        if "brief" in p:
            p["brief"] = inbox_chunk_plan.clip(p["brief"], 55)
    for u in response.get("people") or ():
        if "aliases" in u and len(u["aliases"]) > 2:
            u["aliases"] = u["aliases"][:2]
    for k in response.get("keyResults") or ():
        if "title" in k:
            k["title"] = inbox_chunk_plan.clip(k["title"], 70)
    if cat_size() <= target:
        return

    # Pass 2: drop non-essential prose briefs and keep mentioned/team people + bounded KRs
    for d in response.get("directions") or ():
        d.pop("brief", None)
        if "ruleSummary" in d:
            d["ruleSummary"] = inbox_chunk_plan.clip(d["ruleSummary"], 55)
    for p in response.get("projects") or ():
        p.pop("brief", None)
    if "people" in response and len(response["people"]) > 12:
        kept_u = [
            u for u in response["people"]
            if u["code"] in mentioned_person_codes or u.get("isOwner") or u.get("inOwnerTeam")
        ]
        if len(kept_u) < 12:
            seen_c = {u["code"] for u in kept_u}
            for u in response["people"]:
                if u["code"] not in seen_c:
                    kept_u.append(u)
                    seen_c.add(u["code"])
                    if len(kept_u) >= 12:
                        break
        if len(kept_u) < len(response["people"]):
            response["peopleTotal"] = len(response["people"])
            response["people"] = kept_u
    if "projects" in response and len(response["projects"]) > 12:
        kept_p = [p for p in response["projects"] if p["code"] in mentioned_proj_codes]
        seen_p = {p["code"] for p in kept_p}
        for p in response["projects"]:
            if len(kept_p) >= 12:
                break
            if p["code"] not in seen_p:
                kept_p.append(p)
                seen_p.add(p["code"])
        if len(kept_p) < len(response["projects"]):
            response["projectsTotal"] = len(response["projects"])
            response["projects"] = kept_p
    if "keyResults" in response and len(response["keyResults"]) > 10:
        response["keyResultsTotal"] = len(response["keyResults"])
        response["keyResults"] = response["keyResults"][:10]
    if cat_size() <= target:
        return

    # Pass 3: keep catalog lean (<= ~55% of max_chars) so Window 1 always delivers substantial transcript lines
    for d in response.get("directions") or ():
        d.pop("ruleSummary", None)
    for u in response.get("people") or ():
        u.pop("aliases", None)
        if "role" in u:
            u["role"] = inbox_chunk_plan.clip(u["role"], 34)
        if "unit" in u:
            u["unit"] = inbox_chunk_plan.clip(u["unit"], 28)
    for k in response.get("keyResults") or ():
        k.pop("plan", None)
        if "title" in k:
            k["title"] = inbox_chunk_plan.clip(k["title"], 55)
    if "people" in response and len(response["people"]) > 10:
        response.setdefault("peopleTotal", len(response["people"]))
        response["people"] = response["people"][:10]
    if "projects" in response and len(response["projects"]) > 9:
        response.setdefault("projectsTotal", len(response["projects"]))
        response["projects"] = response["projects"][:9]
    if "keyResults" in response and len(response["keyResults"]) > 8:
        response.setdefault("keyResultsTotal", len(response["keyResults"]))
        response["keyResults"] = response["keyResults"][:8]


def fit_window_to_budget(
    response: dict[str, Any],
    window_data: dict[str, Any],
    remaining_lines: Sequence[int],
    *,
    max_chars: int,
) -> bool:
    """Trim trailing window lines in-place so the entire prepare_chunk payload stays <= max_chars."""
    if json_bytes(response) <= max_chars:
        return False

    # First trim contextBefore if it is huge (keep last 2 lines)
    ctx = list(response.get("contextBefore") or ())
    if len(ctx) > 2:
        response["contextBefore"] = ctx[-2:]
        if json_bytes(response) <= max_chars:
            return False

    w_lines = list(response.get("lines") or ())
    if not w_lines:
        return False

    file_meta = response["file"]
    win_start = int(file_meta["window"]["start"])

    # Binary search / greedy shrink on how many lines fit (always keep >= 1 line)
    kept: list[dict[str, Any]] = []
    # Measure empty-lines shell
    response["lines"] = []
    file_meta["budgetTruncated"] = True
    base = json_bytes(response)
    used = base
    for idx, row in enumerate(w_lines):
        row_b = json_bytes(row) + (1 if idx > 0 else 0)
        if kept and used + row_b > max_chars:
            break
        kept.append(row)
        used += row_b

    # If even 1 single line exceeds max_chars, clip its displayed text cleanly
    if len(kept) == 1 and used > max_chars:
        row = dict(kept[0])
        avail = max(80, max_chars - base - 40)
        raw_text = str(row.get("text") or "")
        # Shrink UTF-8 bytes conservatively
        clipped = raw_text
        while len(clipped.encode("utf-8")) > avail and len(clipped) > 40:
            clipped = clipped[: max(40, int(len(clipped) * 0.75))]
        if clipped != raw_text:
            row["text"] = clipped.rstrip() + "…"
            row["lineTruncated"] = True
        kept = [row]

    new_win_end = int(kept[-1]["n"])
    new_review = [n for n in remaining_lines if win_start <= n <= new_win_end]
    new_remaining_after = [n for n in remaining_lines if not win_start <= n <= new_win_end]
    next_after = next((n for n in new_remaining_after if n > new_win_end), None)

    response["lines"] = kept
    file_meta["window"] = {"start": win_start, "end": new_win_end}
    file_meta["reviewLines"] = new_review
    file_meta["remainingAfter"] = len(new_remaining_after)
    file_meta["nextStart"] = next_after if next_after is not None else (new_remaining_after[0] if new_remaining_after else None)
    file_meta["budgetTruncated"] = True

    window_data["win_end"] = new_win_end
    window_data["window_review"] = new_review
    window_data["remaining_after"] = new_remaining_after
    window_data["window_lines"] = kept
    return True

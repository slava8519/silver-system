"""Catalog reuse and UTF-8 byte-budget fitting for Inbox prepare_chunk."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
import json
from typing import Any, Callable, Mapping, Sequence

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


def _largest_prefix(limit: int, fits: Callable[[int], bool]) -> int:
    low, high = 0, limit
    while low < high:
        mid = (low + high + 1) // 2
        if fits(mid):
            low = mid
        else:
            high = mid - 1
    return low


def _fit_context(context: list[dict[str, Any]], room: int) -> list[dict[str, Any]]:
    """Keep the closest complete lines. The empty array is already in the budget."""
    start = len(context)
    while start:
        cost = json_bytes(context[start - 1]) + int(start < len(context))
        if cost > room:
            break
        room -= cost
        start -= 1
    return context[start:]


def fit_window_to_budget(
    response: dict[str, Any],
    window_data: dict[str, Any],
    remaining_lines: Sequence[int],
    *,
    max_chars: int,
) -> bool:
    """Maximize complete review rows, then overlap. Persist the exact displayed bounds."""
    context = response["contextBefore"]
    page = {**response, "contextBefore": []}
    room = max_chars - json_bytes(page)
    if room >= 0:
        response["contextBefore"] = window_data["context_before"] = _fit_context(context, room)
        return False

    error = "Увеличьте max_chars для метаданных окна и первой строки с курсором. Сессия разбора не создана."
    rows = response["lines"]
    if not rows:
        raise ValueError(error)
    file_meta = response["file"]
    start = int(file_meta["window"]["start"])
    first = bisect_left(remaining_lines, start)

    def prefix(count: int) -> dict[str, Any]:
        # reviewLines, cursor and counts must describe this prefix even with blank
        # rows, already reviewed gaps, or an explicitly selected later window.
        end = rows[count - 1]["n"]
        after = bisect_right(remaining_lines, end, lo=first)
        next_start = remaining_lines[after] if after < len(remaining_lines) else (remaining_lines[0] if first else None)
        meta = {
            **file_meta, "window": {"start": start, "end": end}, "budgetTruncated": True,
            "reviewLines": list(remaining_lines[first:after]),
            "remainingAfter": len(remaining_lines) - (after - first), "nextStart": next_start,
        }
        return {**page, "file": meta, "lines": rows[:count]}

    count = _largest_prefix(len(rows) - 1, lambda n: json_bytes(prefix(n)) <= max_chars)
    fitted = prefix(count or 1)
    if not count:
        # Keep a literal prefix so inbox_read(read, start=n, column=nextColumn,
        # limit=1) can resume at the next Unicode character without guessing.
        row = rows[0]
        text = row["text"]

        def fragment(length: int) -> dict[str, Any]:
            return {**row, "text": text[:length], "lineTruncated": True, "nextColumn": length + 1}

        space = max_chars - json_bytes({**fitted, "lines": []})
        length = _largest_prefix(min(len(text) - 1, space), lambda n: json_bytes(fragment(n)) <= space)
        if not length:
            raise ValueError(error)
        fitted["lines"] = [fragment(length)]

    fitted["contextBefore"] = _fit_context(context, max_chars - json_bytes(fitted))
    response.update(fitted)
    meta = fitted["file"]
    after = first + len(meta["reviewLines"])
    window_data.update(
        win_end=meta["window"]["end"], window_review=meta["reviewLines"],
        remaining_after=[*remaining_lines[:first], *remaining_lines[after:]],
        window_lines=fitted["lines"], context_before=fitted["contextBefore"],
    )
    return True

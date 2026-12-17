"""Pure windowing, alias-ranking, anchor resolution, and Batch action expansion for Inbox chunks."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Mapping, Sequence
import unicodedata


NON_WORD_RE = re.compile(r"[^\w]+", re.UNICODE)


def soft_norm(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text or "").casefold().replace("ё", "е")
    return NON_WORD_RE.sub(" ", folded).strip()


def anchor_matches_line(anchor: str, line_text: str) -> bool:
    norm_a = soft_norm(anchor)
    if not norm_a:
        return True
    norm_l = soft_norm(line_text)
    if not norm_l:
        return False
    if norm_a in norm_l:
        return True
    tokens = [tok for tok in norm_a.split() if len(tok) >= 2] or norm_a.split()
    if not tokens:
        return True
    line_words = set(norm_l.split())
    return all(tok in line_words or tok in norm_l for tok in tokens)


def clip(text: str | None, limit: int) -> str | None:
    if not text:
        return None
    clean = " ".join(text.split())
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip(" ,;:-") + "…"


def text_mentions(haystack_norm: str, names: Sequence[str]) -> bool:
    for raw in names:
        needle = soft_norm(raw)
        if len(needle) >= 3 and needle in haystack_norm:
            return True
    return False


def pick_quote(full_line: str, legacy_quote: str | None) -> str:
    if isinstance(legacy_quote, str) and legacy_quote.strip() and legacy_quote in full_line:
        return legacy_quote
    return full_line.strip() or full_line


def compute_window(
    lines: Sequence[str],
    remaining_lines: Sequence[int],
    *,
    start_line: int | None,
    window_size: int,
    overlap: int,
    max_bytes: int | None = None,
) -> dict[str, Any]:
    total_lines = len(lines)
    win_start = start_line if start_line is not None else remaining_lines[0]
    if win_start > total_lines:
        raise ValueError(f"В файле только {total_lines} строк, запрошена строка {win_start}.")
    win_end = min(total_lines, win_start + window_size - 1)
    context_before = [
        {"n": n, "text": lines[n - 1]}
        for n in range(max(1, win_start - overlap), win_start)
        if lines[n - 1].strip()
    ]
    window_lines = []
    lower_bound = 0
    for n in range(win_start, win_end + 1):
        text = lines[n - 1]
        if not text.strip():
            continue
        window_lines.append({"n": n, "text": text})
        # Stop collecting candidates once even the unescaped rows must overflow.
        # The exact fit, including the catalog and cursor, follows separately.
        lower_bound += len('{"n":1,"text":""}') + len(text)
        if max_bytes is not None and lower_bound > max_bytes:
            win_end = n
            break
    window_review = [n for n in remaining_lines if win_start <= n <= win_end]
    chunk_norm = soft_norm(" ".join(str(row["text"]) for row in (*context_before, *window_lines)))
    remaining_after = [n for n in remaining_lines if not win_start <= n <= win_end]
    return {
        "win_start": win_start,
        "win_end": win_end,
        "window_review": window_review,
        "context_before": context_before,
        "window_lines": window_lines,
        "chunk_norm": chunk_norm,
        "remaining_after": remaining_after,
    }


def build_direction_maps(
    directions_data: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, str], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    dir_code_by_id: dict[str, str] = {}
    session_dirs: dict[str, dict[str, Any]] = {}
    prompt_dirs: list[dict[str, Any]] = []
    for idx, entry in enumerate(directions_data, 1):
        rec = entry["record"]
        rule = entry["rule"]
        summary = entry["summary"]
        desk_count = entry["desk_count"]
        code = f"D{idx}"
        did = str(rec["id"])
        dir_code_by_id[did] = code
        dir_fields = list(rule["direction_fields"]) if rule else ["event", "summary", "desk"]
        proj_fields = list(rule["project_fields"]) if rule else ["event", "summary"]
        person_vis = list(rule["person_visibilities"]) if rule else []
        session_dirs[code] = {
            "id": did,
            "title": rec["title"],
            "revision": entry["revision"],
            "rule_revision": rule["revision"] if rule else None,
            "direction_fields": dir_fields,
            "project_fields": proj_fields,
            "person_visibilities": person_vis,
        }
        prompt_entry: dict[str, Any] = {
            "code": code,
            "title": rec["title"],
            "deskCount": desk_count,
            "allowedDirectionFields": dir_fields,
            "allowedProjectFields": proj_fields,
            "allowedPersonVisibilities": person_vis,
        }
        if summary:
            prompt_entry["brief"] = clip(summary, 180)
        if rule and rule.get("instructions"):
            prompt_entry["ruleSummary"] = clip(rule["instructions"], 240)
        prompt_dirs.append(prompt_entry)
    return dir_code_by_id, session_dirs, prompt_dirs


def rank_projects(
    raw_projects: Sequence[tuple[Path, Mapping[str, Any]]],
    chunk_norm: str,
    *,
    limit: int = 30,
) -> list[tuple[Path, Mapping[str, Any]]]:
    ranked: list[tuple[bool, str, str, Path, Mapping[str, Any]]] = []
    for p_path, p_rec in raw_projects:
        names = [str(p_rec["title"]), *(p_rec.get("aliases") or ())]
        mentioned = text_mentions(chunk_norm, names)
        ranked.append((not mentioned, str(p_rec["title"]).casefold(), str(p_rec["id"]), p_path, p_rec))
    ranked.sort(key=lambda item: (item[0], item[1], item[2]))
    return [(item[3], item[4]) for item in ranked[:limit]]


def build_project_maps(
    enriched_projects: Sequence[Mapping[str, Any]],
    dir_code_by_id: Mapping[str, str],
) -> tuple[dict[str, str], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    proj_code_by_id: dict[str, str] = {}
    session_projects: dict[str, dict[str, Any]] = {}
    prompt_projects: list[dict[str, Any]] = []
    for idx, entry in enumerate(enriched_projects, 1):
        p_rec = entry["record"]
        summary = entry["summary"]
        pid = str(p_rec["id"])
        code = f"P{idx}"
        proj_code_by_id[pid] = code
        d_id = p_rec.get("direction")
        d_code = dir_code_by_id.get(d_id) if d_id else None
        session_projects[code] = {
            "id": pid,
            "title": p_rec["title"],
            "direction": d_id,
            "direction_code": d_code,
            "revision": entry["revision"],
        }
        p_out: dict[str, Any] = {"code": code, "dir": d_code, "title": p_rec["title"]}
        if p_rec.get("status"):
            p_out["status"] = p_rec["status"]
        if p_rec.get("due"):
            p_out["due"] = p_rec["due"]
        if summary:
            p_out["brief"] = clip(summary, 120)
        prompt_projects.append(p_out)
    return proj_code_by_id, session_projects, prompt_projects


def build_people_maps(
    people_records: Sequence[Mapping[str, Any]],
    chunk_norm: str,
    owner_id: str | None,
    team_member_ids: set[str],
    owner_ctx: Mapping[str, Any] | None,
    *,
    unit_by_person: Mapping[str, str] | None = None,
    limit: int = 30,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None]:
    ranked_people: list[tuple[bool, bool, str, str, Mapping[str, Any]]] = []
    for p_rec in people_records:
        pid = str(p_rec["id"])
        names = [str(p_rec["title"]), *(p_rec.get("aliases") or ())]
        mentioned = text_mentions(chunk_norm, names)
        in_team = pid in team_member_ids
        ranked_people.append((not mentioned, not in_team, str(p_rec["title"]).casefold(), pid, p_rec))
    ranked_people.sort(key=lambda item: (item[0], item[1], item[2], item[3]))

    person_code_by_id: dict[str, str] = {}
    session_people: dict[str, dict[str, Any]] = {}
    prompt_people: list[dict[str, Any]] = []
    units_map = unit_by_person or {}
    for idx, (_, _, _, pid, p_rec) in enumerate(ranked_people[:limit], 1):
        code = f"U{idx}"
        person_code_by_id[pid] = code
        session_people[code] = {
            "id": pid,
            "name": p_rec["title"],
            "aliases": list(p_rec.get("aliases") or ()),
        }
        u_out: dict[str, Any] = {"code": code, "name": p_rec["title"]}
        if p_rec.get("aliases"):
            u_out["aliases"] = list(p_rec["aliases"])[:4]
        role = clip(p_rec.get("role"), 48)
        if role:
            u_out["role"] = role
        unit_name = clip(units_map.get(pid), 36)
        if unit_name:
            u_out["unit"] = unit_name
        if p_rec.get("status") == "inactive":
            u_out["inactive"] = True
        if pid == owner_id:
            u_out["isOwner"] = True
        elif pid in team_member_ids:
            u_out["inOwnerTeam"] = True
        prompt_people.append(u_out)

    compact_owner: dict[str, Any] | None = None
    if owner_ctx and owner_ctx.get("owner"):
        team_info = owner_ctx.get("team") or {}
        compact_owner = {
            "ownerCode": person_code_by_id.get(owner_id) if owner_id else None,
            "ownerName": owner_ctx["owner"]["name"],
            "teamName": team_info.get("name"),
            "teamCodes": [
                person_code_by_id[m["id"]]
                for m in (team_info.get("members") or ())
                if m["id"] in person_code_by_id
            ],
        }
    return session_people, prompt_people, compact_owner


def build_kr_maps(
    kr_items: Sequence[Mapping[str, Any]],
    dir_code_by_id: Mapping[str, str],
    proj_code_by_id: Mapping[str, str],
    *,
    limit: int = 25,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    kr_rows: list[tuple[str, str, str, Mapping[str, Any], Mapping[str, Any], str, list[str]]] = []
    for item in kr_items:
        kr_rec = item["kr"]
        goal = item["goal"]
        ctx_codes = [proj_code_by_id[pid] for pid in item["context_project_ids"] if pid in proj_code_by_id]
        kr_rows.append((
            str(goal["title"]).casefold(),
            str(kr_rec["title"]).casefold(),
            str(kr_rec["id"]),
            kr_rec,
            goal,
            str(item["plan_title"]),
            ctx_codes,
        ))
    kr_rows.sort(key=lambda row: (row[0], row[1], row[2]))

    session_krs: dict[str, dict[str, Any]] = {}
    prompt_krs: list[dict[str, Any]] = []
    for idx, (_, _, kr_id, kr_rec, goal, plan_title, ctx_codes) in enumerate(kr_rows[:limit], 1):
        code = f"K{idx}"
        dir_id = goal.get("direction")
        d_code = dir_code_by_id.get(str(dir_id)) if dir_id else None
        session_krs[code] = {
            "id": kr_id,
            "title": kr_rec["title"],
            "objectiveId": goal["id"],
            "objectiveTitle": goal["title"],
            "planId": goal["planId"],
            "planTitle": plan_title,
            "direction": goal.get("direction"),
            "direction_code": d_code,
            "revision": kr_rec["revision"],
        }
        k_out: dict[str, Any] = {
            "code": code,
            "dir": d_code,
            "plan": plan_title,
            "title": clip(kr_rec["title"], 140),
        }
        if ctx_codes:
            k_out["projects"] = ctx_codes
        prompt_krs.append(k_out)
    return session_krs, prompt_krs


def resolve_code(
    value: Any,
    mapping: Mapping[str, Mapping[str, Any]],
    *,
    kind_label: str,
) -> tuple[str, Mapping[str, Any]]:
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


def resolve_line_and_quote(
    action: Mapping[str, Any],
    lines: Sequence[str],
    win_start: int,
    win_end: int,
) -> tuple[int, str, bool, str | None]:
    """Resolve line/line_start..line_end + soft anchor to exact (line_num, verbatim_quote, adjusted, mismatch)."""
    anchor = action.get("anchor")
    legacy_quote = action.get("quote")
    probe = (
        anchor
        if isinstance(anchor, str) and anchor.strip()
        else (legacy_quote if isinstance(legacy_quote, str) and legacy_quote.strip() else None)
    )
    if "line_start" in action or "line_end" in action:
        ls, le = action.get("line_start"), action.get("line_end")
        if type(ls) is not int or type(le) is not int or ls > le or le - ls > 10:
            raise ValueError("Укажите корректный диапазон line_start..line_end (не более 10 строк).")
        if ls < win_start or le > win_end:
            raise ValueError(f"Диапазон {ls}–{le} выходит за пределы окна [{win_start}, {win_end}].")
        if probe:
            matches = [n for n in range(ls, le + 1) if anchor_matches_line(probe, lines[n - 1])]
            if matches:
                norm_p = soft_norm(probe)
                exact = [n for n in matches if norm_p in soft_norm(lines[n - 1])]
                chosen = exact[0] if exact else matches[0]
                return chosen, pick_quote(lines[chosen - 1], legacy_quote), False, None
            return ls, lines[ls - 1].strip() or lines[ls - 1], False, f"Якорь «{probe}» не подтверждён в строках {ls}–{le}."
        non_empty = [n for n in range(ls, le + 1) if lines[n - 1].strip()]
        chosen = non_empty[0] if non_empty else ls
        return chosen, pick_quote(lines[chosen - 1], legacy_quote), False, None

    line_num = action.get("line")
    if type(line_num) is not int or not win_start <= line_num <= win_end:
        raise ValueError(f"Номер строки {line_num!r} должен входить в окно [{win_start}, {win_end}].")
    if not probe or anchor_matches_line(probe, lines[line_num - 1]):
        return line_num, pick_quote(lines[line_num - 1], legacy_quote), False, None
    lo, hi = max(win_start, line_num - 2), min(win_end, line_num + 2)
    nearby = [n for n in range(lo, hi + 1) if n != line_num and anchor_matches_line(probe, lines[n - 1])]
    if len(nearby) == 1:
        chosen = nearby[0]
        return chosen, pick_quote(lines[chosen - 1], legacy_quote), True, None
    return line_num, lines[line_num - 1].strip() or lines[line_num - 1], False, f"Якорь «{probe}» не подтверждён текстом строки {line_num}."


def _record_suggestion(
    item: Mapping[str, Any],
    lines: Sequence[str],
    win_start: int,
    win_end: int,
    dir_map: Mapping[str, Mapping[str, Any]],
    kr_map: Mapping[str, Mapping[str, Any]],
    resolved_suggestions: list[dict[str, Any]],
    anchor_adjustments: list[dict[str, Any]],
    anchor_mismatches: list[dict[str, Any]],
) -> None:
    kind = item.get("kind")
    line_num, quote, adjusted, mismatch = resolve_line_and_quote(item, lines, win_start, win_end)
    if adjusted:
        anchor_adjustments.append({"requested": item.get("line") or item.get("line_start"), "resolved": line_num, "kind": kind})
    if mismatch:
        anchor_mismatches.append({"line": line_num, "kind": kind, "reason": mismatch})
        return
    if kind == "suggest_project":
        raw_dir = item.get("direction") or item.get("target")
        d_code, d_info = resolve_code(raw_dir, dir_map, kind_label="направления (D)")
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
        k_code, k_info = resolve_code(raw_kr, kr_map, kind_label="КР (K)")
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


def _expand_context_lines(
    raw_action: Mapping[str, Any],
    lines: Sequence[str],
    win_start: int,
    win_end: int,
) -> list[dict[str, Any]]:
    batch_lines = raw_action["lines"]
    if not isinstance(batch_lines, list) or not all(type(n) is int for n in batch_lines):
        raise ValueError("Для context.lines передайте список целых номеров строк.")
    out: list[dict[str, Any]] = []
    for n in batch_lines:
        if not win_start <= n <= win_end:
            raise ValueError(f"Строка {n} в context.lines выходит за пределы окна [{win_start}, {win_end}].")
        if lines[n - 1].strip():
            out.append({"kind": "context", "line": n, "quote": lines[n - 1].strip(),
                        **{k: raw_action[k] for k in ("skip", "personal", "visibility") if k in raw_action}})
    return out


def _expand_single_action(
    raw_action: Mapping[str, Any],
    lines: Sequence[str],
    win_start: int,
    win_end: int,
    dir_map: Mapping[str, Mapping[str, Any]],
    proj_map: Mapping[str, Mapping[str, Any]],
    people_map: Mapping[str, Mapping[str, Any]],
    anchor_adjustments: list[dict[str, Any]],
    anchor_mismatches: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    kind = raw_action.get("kind")
    if "same_as" in raw_action and kind != "context":
        raise ValueError("Для подтверждения same_as укажите отдельное действие context.")
    if (kind not in ("direction_event", "direction_desk", "project_event")
            and (raw_action.get("reported_on") is not None or raw_action.get("reported_basis") is not None)):
        raise ValueError("Укажите дату сообщения для отдельного события или пункта «На столе» без same_as.")
    if kind == "context" and "lines" in raw_action and "same_as" in raw_action:
        raise ValueError("Для подтверждения решения нужна отдельная строка.")
    if kind == "context" and "lines" in raw_action:
        return _expand_context_lines(raw_action, lines, win_start, win_end)

    line_num, quote, adjusted, mismatch = resolve_line_and_quote(raw_action, lines, win_start, win_end)
    if adjusted:
        anchor_adjustments.append({"requested": raw_action.get("line") or raw_action.get("line_start"), "resolved": line_num, "kind": kind})
    if mismatch is not None and kind not in ("context", "triage"):
        anchor_mismatches.append({"line": line_num, "kind": kind, "reason": mismatch})
        return [{"kind": "triage", "line": line_num, "quote": quote, "reason": f"{mismatch} Требуется проверка владельца.",
                 **{k: raw_action[k] for k in ("personal", "visibility") if k in raw_action}}]

    if kind == "context" and "same_as" in raw_action:
        if mismatch or raw_action.get("visibility", "shared") != "shared":
            raise ValueError("Нужна проверенная общая цитата второго оригинала.")
        _, direction = resolve_code(raw_action.get("direction"), dir_map, kind_label="направления (D)")
        return [{**raw_action, "line": line_num, "quote": quote, "direction": direction["id"],
                 "rule_revision": direction["rule_revision"]}]
    if kind == "context":
        return [{"kind": "context", "line": line_num, "quote": quote,
                 **{k: raw_action[k] for k in ("skip", "personal", "visibility") if k in raw_action}}] if lines[line_num - 1].strip() else []
    if kind == "triage":
        reason = raw_action.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("Для triage укажите причину (reason).")
        return [{"kind": "triage", "line": line_num, "quote": quote, "reason": reason.strip(),
                 **{k: raw_action[k] for k in ("personal", "visibility") if k in raw_action}}]

    if kind == "project_event":
        raw_target = raw_action.get("target") or raw_action.get("project")
        if raw_target is None or (isinstance(raw_target, str) and raw_target.strip().upper() in dir_map):
            kind = "direction_event"

    if kind in ("direction_event", "direction_desk", "direction"):
        _, d_info = resolve_code(raw_action.get("target") or raw_action.get("direction"), dir_map, kind_label="направления (D)")
        act: dict[str, Any] = {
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
            act.update({k: raw_action[k] for k in ("personal", "visibility") if k in raw_action})
        else:
            for opt in ("text", "date", "date_basis", "reported_on", "reported_basis", "summary", "sources",
                        "fact_key", "targets", "personal", "visibility"):
                if raw_action.get(opt) is not None:
                    act[opt] = raw_action[opt]
        return [act]

    if kind in ("project_event", "project"):
        _, p_info = resolve_code(raw_action.get("target") or raw_action.get("project"), proj_map, kind_label="проекта (P)")
        d_code = p_info.get("direction_code")
        if d_code and d_code in dir_map:
            d_info = dir_map[d_code]
        elif raw_action.get("direction"):
            _, d_info = resolve_code(raw_action["direction"], dir_map, kind_label="направления (D)")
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
            act.update({k: raw_action[k] for k in ("personal", "visibility") if k in raw_action})
        else:
            for opt in ("text", "date", "date_basis", "reported_on", "reported_basis", "summary", "sources",
                        "fact_key", "targets", "personal", "visibility"):
                if raw_action.get(opt) is not None:
                    act[opt] = raw_action[opt]
        return [act]

    if kind == "person":
        _, d_info = resolve_code(raw_action.get("direction"), dir_map, kind_label="направления (D)")
        raw_person = raw_action.get("target") if "target" in raw_action else raw_action.get("person")
        if isinstance(raw_person, str):
            _, u_info = resolve_code(raw_person, people_map, kind_label="человека (U)")
            person_choice: dict[str, Any] = {"id": u_info["id"]}
        elif isinstance(raw_person, dict):
            person_choice = dict(raw_person)
        else:
            raise ValueError("Для person укажите код U1.. или объект {'new': true, 'name': '...'}.")
        return [{
            "kind": "person",
            "direction": d_info["id"],
            "rule_revision": d_info["rule_revision"],
            "person": person_choice,
            "fact_kind": raw_action.get("fact_kind") or "fact",
            "visibility": "personal" if raw_action.get("personal") else raw_action.get("visibility", "shared"),
            "line": line_num,
            "quote": quote,
        }]

    raise ValueError(
        "Укажите вид действия: direction_event, direction_desk, direction, "
        "project_event, project, person, triage, context, suggest_project или suggest_okr_task."
    )


def expand_chunk_plan(
    session: Mapping[str, Any],
    lines: Sequence[str],
    actions: Sequence[Any],
    suggestions: Sequence[Any] | None,
) -> dict[str, Any]:
    win_start, win_end = session["window"]
    dir_map: Mapping[str, Mapping[str, Any]] = session["directions"]
    proj_map: Mapping[str, Mapping[str, Any]] = session["projects"]
    people_map: Mapping[str, Mapping[str, Any]] = session["people"]
    kr_map: Mapping[str, Mapping[str, Any]] = session.get("keyResults") or {}

    expanded_actions: list[dict[str, Any]] = []
    resolved_suggestions: list[dict[str, Any]] = []
    anchor_adjustments: list[dict[str, Any]] = []
    anchor_mismatches: list[dict[str, Any]] = []

    for raw_action in actions:
        if not isinstance(raw_action, dict):
            raise ValueError("Каждый элемент actions должен быть объектом.")
        kind = raw_action.get("kind")
        if kind in ("suggest_project", "suggest_okr_task"):
            _record_suggestion(
                raw_action, lines, win_start, win_end, dir_map, kr_map,
                resolved_suggestions, anchor_adjustments, anchor_mismatches,
            )
            continue
        expanded_actions.extend(_expand_single_action(
            raw_action, lines, win_start, win_end, dir_map, proj_map, people_map,
            anchor_adjustments, anchor_mismatches,
        ))

    for extra in (suggestions or []):
        if not isinstance(extra, dict):
            raise ValueError("Каждый элемент suggestions должен быть объектом.")
        _record_suggestion(
            extra, lines, win_start, win_end, dir_map, kr_map,
            resolved_suggestions, anchor_adjustments, anchor_mismatches,
        )

    return {
        "expanded_actions": expanded_actions,
        "resolved_suggestions": resolved_suggestions,
        "anchor_adjustments": anchor_adjustments,
        "anchor_mismatches": anchor_mismatches,
    }

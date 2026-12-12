"""Read and validate canonical team, roster and owner links in Markdown and JSON."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Mapping
from urllib.parse import unquote

from ..core import link_sections, state_store, storage
from ..core.link_sections import marker_bounds as marker_bounds
from . import people


Links = dict[str, tuple[str, int]]
Window = tuple[int, int, int]
Bounds = tuple[int, int]
TEAM_KINDS = {"team": "People/Groups"}
OWNER_PROFILE_PATH = "Settings/Owner.md"
ROSTER_MARKERS = ("<!-- team-members -->", "<!-- /team-members -->")
CONTEXT_MARKERS = ("<!-- owner-context -->", "<!-- /owner-context -->")
SUMMARY_HEADING = "## О подразделении"
PARENT_HEADING = "## Подчинение"
LEADS_HEADING = "## Руководитель"
ROSTER_HEADING = "## Участники"
CONTEXT_HEADING = "## Контекст для ИИ"
TEAM_HEADER_SHARED_KEYS = ("title", "aliases", "group_kind", "status")


def validate_summary(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or "\0" in value:
        raise ValueError("Описание подразделения должно быть текстом.")
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    if not lines:
        return None
    if len(lines) > 3:
        raise ValueError("Описание подразделения «## О подразделении» должно занимать до 3 строк.")
    joined = "\n".join(lines)
    if len(joined) > 600:
        raise ValueError("Описание подразделения не должно превышать 600 символов.")
    return joined


def read_group_summary(root: Path | None, record: Mapping[str, Any]) -> tuple[str | None, Window | None]:
    """Read optional `## О подразделении` summary (1-3 lines) or fallback to Settings/State/teams/."""
    lines = record["body"].splitlines()
    window = link_sections.section_window(lines, SUMMARY_HEADING)
    if window is not None:
        _, body_start, end = window
        code, _ = people.fenced_lines([line.rstrip("\r\n") for line in lines], comments=False)
        prose = [lines[i].strip() for i in range(body_start, end) if i not in code and lines[i].strip()]
        return ("\n".join(prose) if prose else None), window
    if root is not None and record.get("id"):
        present, raw = state_store.get_domain(root, "team", record["id"], "summary")
        if present and isinstance(raw, str) and raw.strip():
            return raw.strip(), None
    return None, None


def read_group_parent(
    root: Path | None, path: Path | None, record: Mapping[str, Any]
) -> tuple[str | None, int | None, str | None, Window | None]:
    """Read optional single parent unit from `## Подчинение` + Settings/State/teams/<id>.json."""
    lines = record["body"].splitlines()
    state_items = None
    if root is not None and record.get("id"):
        present, raw = state_store.get_domain(root, "team", record["id"], "parent")
        if present and isinstance(raw, dict) and raw.get("id"):
            state_items = [raw]
    if root is not None and path is not None:
        rows, window = link_sections.read_clean_bullet_links(
            Path(root),
            Path(path),
            lines,
            PARENT_HEADING,
            allowed_kinds=("team",),
            target_prefixes=("People/",),
            state_items=state_items,
            location=f'подразделении «{record["title"]}»',
            allow_plain=True,
        )
        if window is not None:
            if len(rows) > 1:
                raise storage.ConflictError("У подразделения можно указать только одно родительское подразделение в разделе «## Подчинение».")
            if rows:
                pid, (idx, norm_rel) = next(iter(rows.items()))
                return pid, idx, norm_rel, window
            return None, None, None, window
    if state_items:
        entry = state_items[0]
        return entry["id"], -1, entry.get("path"), None
    return None, None, None, None


def read_group_leads(
    root: Path | None, path: Path | None, record: Mapping[str, Any]
) -> tuple[Links, Window | None]:
    """Read optional unit leads (1+) from `## Руководитель` + Settings/State/teams/<id>.json."""
    lines = record["body"].splitlines()
    state_items = None
    if root is not None and record.get("id"):
        present, raw = state_store.get_domain(root, "team", record["id"], "leads")
        if present:
            state_items = raw
    if root is not None and path is not None:
        rows, window = link_sections.read_clean_bullet_links(
            Path(root),
            Path(path),
            lines,
            LEADS_HEADING,
            allowed_kinds=("person",),
            target_prefixes=("People/",),
            state_items=state_items,
            location=f'подразделении «{record["title"]}»',
            allow_plain=True,
        )
        if window is not None:
            return {pid: (pid, idx) for pid, (idx, _) in rows.items()}, window
    if isinstance(state_items, list) and state_items:
        return {
            item["id"]: (item["id"], -1)
            for item in state_items
            if isinstance(item, dict) and item.get("id")
        }, None
    return {}, None


def check_parent_cycle(parent_map: Mapping[str, str | None], group_id: str, new_parent_id: str | None) -> None:
    """Ensure setting group_id -> new_parent_id does not form a cycle."""
    if new_parent_id is None:
        return
    if new_parent_id == group_id:
        raise ValueError("Нельзя создать цикл в подчинении подразделений.")
    seen = {group_id}
    cur: str | None = new_parent_id
    while cur is not None:
        if cur in seen:
            raise ValueError("Нельзя создать цикл в подчинении подразделений.")
        seen.add(cur)
        cur = parent_map.get(cur)


def require_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not people.is_single_line(value):
        raise ValueError(f"Укажите {label} одной непустой строкой.")
    return value


def validate_page(limit: int, offset: int) -> None:
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы от 1 до 100 и неотрицательное смещение.")


def link_marker(line: str, kind: str) -> re.Match[str] | None:
    prefix = f"<!-- {kind}-id:"
    if prefix not in line:
        return None
    match = re.search(r"(?<= )" + re.escape(prefix) + r" ([A-Za-z0-9._~%\-]+) -->", line)
    if match is None or line.count(prefix) != 1:
        raise storage.ConflictError("Проверьте ссылку и ID в разделе связей.")
    return match


def remove_marked_link(lines: list[str], index: int, kind: str) -> None:
    line = lines[index]
    marker = link_marker(line, kind)
    if marker is None:
        raise storage.ConflictError("Проверьте ссылку и ID в разделе связей.")
    before, after = line[:marker.start()].rstrip(), line[marker.end():]
    prefix = {"owner": "Моя карточка — ", "team": "Моя команда — ", "person": "- "}[kind]
    # A plain generated link can be removed. Preserve any hand-edited prose
    # and links around the marker; they are no longer a current association.
    plain = re.fullmatch(r"\[(?:\\.|[^\]\\])*\]\([^)]+\)", before.removeprefix(prefix))
    if plain and not after.strip():
        del lines[index]
    elif plain:
        lines[index] = after.lstrip(" \t")
    else:
        lines[index] = before + after


def _links(lines: list[str], markers: tuple[str, str], kinds: tuple[str, ...]) -> tuple[Links, Bounds | None]:
    """Read only the marked links; preserve arbitrary owner prose around them."""
    bounds = marker_bounds(lines, markers)
    links = {}
    if bounds:
        for i in range(bounds[0] + 1, bounds[1]):
            found = [(kind, marker) for kind in kinds if (marker := link_marker(lines[i], kind))]
            if not found:
                continue
            if len(found) > 1:
                raise storage.ConflictError("Для каждой связи в Markdown нужна отдельная строка.")
            kind, marker = found[0]
            identifier = require_text(unquote(marker[1], errors="strict"), "ID")
            key = identifier if markers == ROSTER_MARKERS else kind
            if key in links:
                raise storage.ConflictError("Одна связь дважды указана в Markdown.")
            links[key] = (identifier, i)
    return links, bounds


def ensure_section(lines: list[str], bounds: Bounds | None, heading: str, markers: tuple[str, str], newline: str) -> int:
    if bounds:
        return bounds[1]
    if lines and not lines[-1].endswith(("\r", "\n")):
        lines[-1] += newline
    lines.extend(line + newline for line in ("", heading, "", *markers))
    return len(lines) - 1


def strip_legacy_team_markers(lines: list[str]) -> None:
    out = []
    for line in lines:
        stripped = line.rstrip("\r\n")
        if stripped in ROSTER_MARKERS:
            continue
        ending = line[len(stripped):]
        cleaned = re.sub(r"\s+<!-- person-id: [A-Za-z0-9._~%\-]+ -->\s*$", "", stripped)
        out.append(cleaned + ending)
    lines[:] = out


def strip_legacy_owner_markers(lines: list[str]) -> None:
    out = []
    for line in lines:
        stripped = line.rstrip("\r\n")
        if stripped in CONTEXT_MARKERS:
            continue
        ending = line[len(stripped):]
        cleaned = re.sub(r"\s+<!-- (?:owner|team)-id: [A-Za-z0-9._~%\-]+ -->\s*$", "", stripped)
        out.append(cleaned + ending)
    lines[:] = out


def read_group_links(
    root: Path | None, path: Path | None, record: Mapping[str, Any]
) -> tuple[Links, Window | Bounds | None]:
    """Read group members from legacy markers OR clean CommonMark + Settings/State/teams/."""
    body = record["body"]
    lines = body.splitlines()
    if ROSTER_MARKERS[0] in body or ROSTER_MARKERS[1] in body or "<!-- person-id:" in body:
        return _links(lines, ROSTER_MARKERS, ("person",))
    state_items = None
    if root is not None and record.get("id"):
        present, raw = state_store.get_domain(root, "team", record["id"], "members")
        if present:
            state_items = raw
    if root is not None and path is not None:
        rows, window = link_sections.read_clean_bullet_links(
            Path(root),
            Path(path),
            lines,
            ROSTER_HEADING,
            allowed_kinds=("person",),
            target_prefixes=("People/",),
            state_items=state_items,
            location=f'группе «{record["title"]}»',
        )
        if window is not None:
            return {pid: (pid, idx) for pid, (idx, _) in rows.items()}, window
    if isinstance(state_items, list) and state_items:
        return {
            item["id"]: (item["id"], -1)
            for item in state_items
            if isinstance(item, dict) and item.get("id")
        }, None
    return {}, None


def read_owner_links(root: Path | None, path: Path | None, lines: list[str]) -> tuple[Links, Window | Bounds | None]:
    """Read owner/team links from Settings/Owner.md (legacy markers OR pure CommonMark + Settings/State/owner/)."""
    joined = "".join(lines) if lines and lines[0].endswith(("\n", "\r")) else "\n".join(lines)
    if CONTEXT_MARKERS[0] in joined or CONTEXT_MARKERS[1] in joined or "<!-- owner-id:" in joined or "<!-- team-id:" in joined:
        return _links(lines, CONTEXT_MARKERS, ("owner", "team"))
    owner_state: Mapping[str, Any] | None = state_store.read_state(Path(root), "owner", "profile") if root is not None else None
    window = link_sections.section_window(lines, CONTEXT_HEADING)
    refs = {}
    if window is not None and root is not None and path is not None:
        _, body_start, end = window
        owner_fallback = {}
        team_fallback = {}
        if isinstance(owner_state, dict):
            if isinstance(owner_state.get("owner"), dict) and owner_state["owner"].get("path") and owner_state["owner"].get("id"):
                owner_fallback[owner_state["owner"]["path"]] = owner_state["owner"]["id"]
            if isinstance(owner_state.get("team"), dict) and owner_state["team"].get("path") and owner_state["team"].get("id"):
                team_fallback[owner_state["team"]["path"]] = owner_state["team"]["id"]
        for i in range(body_start, end):
            raw = lines[i].rstrip("\r\n")
            for prefix, key, kinds, fb in (
                ("Моя карточка — ", "owner", ("person",), owner_fallback),
                ("Моя команда — ", "team", ("team",), team_fallback),
            ):
                if prefix not in raw:
                    continue
                links_found = [
                    norm for _, _, norm in link_sections.extract_line_links(Path(root), Path(path).parent, raw)
                    if norm.startswith("People/")
                ]
                if not links_found:
                    continue
                norm = links_found[0]
                cid = link_sections.read_card_id(Path(root), norm, kinds) or fb.get(norm)
                if cid:
                    if key in refs:
                        raise storage.ConflictError("Одна связь дважды указана в Markdown.")
                    refs[key] = (cid, i)
        return refs, window
    if isinstance(owner_state, dict):
        for key in ("owner", "team"):
            entry = owner_state.get(key)
            if isinstance(entry, dict) and entry.get("id"):
                refs[key] = (entry["id"], -1)
    return refs, window


def identity_link(link: str, identifier: str) -> str:
    return link + " (" + storage.markdown_label(identifier) + ")"


def require_revision(revision: object) -> None:
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision):
        raise ValueError("Укажите прочитанную ревизию записи.")


def check_revision(revision: str, expected: str) -> None:
    if revision != expected:
        raise storage.ConflictError("Запись изменилась. Перечитайте её перед сохранением.")

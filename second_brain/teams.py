"""Explicit group memberships and the owner's chosen people context."""

from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
from urllib.parse import unquote
import uuid

from . import brief, link_sections, people, plan_transaction, state_store, storage


_GROUPS = {"team": "People/Groups"}
_PROFILE = "Settings/Owner.md"
_HISTORY = ("<!-- people-history -->", "<!-- /people-history -->")
_ROSTER = ("<!-- team-members -->", "<!-- /team-members -->")
_CONTEXT = ("<!-- owner-context -->", "<!-- /owner-context -->")
_SUMMARY_HEADING = "## О подразделении"
_PARENT_HEADING = "## Подчинение"
_LEADS_HEADING = "## Руководитель"
_ROSTER_HEADING = "## Участники"
_CONTEXT_HEADING = "## Контекст для ИИ"
_TEAM_HEADER_SHARED_KEYS = ("title", "aliases", "group_kind", "status")


def _validate_summary(value):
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


def read_group_summary(root, record):
    """Read optional `## О подразделении` summary (1-3 lines) or fallback to Settings/State/teams/."""
    lines = record["body"].splitlines()
    window = link_sections.section_window(lines, _SUMMARY_HEADING)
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


def read_group_parent(root, path, record):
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
            _PARENT_HEADING,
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


def read_group_leads(root, path, record):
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
            _LEADS_HEADING,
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


def check_parent_cycle(parent_map, group_id, new_parent_id):
    """Ensure setting group_id -> new_parent_id does not form a cycle."""
    if new_parent_id is None:
        return
    if new_parent_id == group_id:
        raise ValueError("Нельзя создать цикл в подчинении подразделений.")
    seen = {group_id}
    cur = new_parent_id
    while cur is not None:
        if cur in seen:
            raise ValueError("Нельзя создать цикл в подчинении подразделений.")
        seen.add(cur)
        cur = parent_map.get(cur)


def _short_focus(value, max_len=80):
    if not isinstance(value, str) or not value.strip():
        return None
    text = " ".join(value.split())
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rstrip(" ,;:-") + "…"


def _lead_brief(lead_id, people_map):
    person = people_map.get(lead_id)
    if person is None:
        return _missing(lead_id)
    row = {"id": person["id"], "name": person["name"], "path": person["path"]}
    if person.get("role"):
        row["role"] = person["role"]
    if person.get("status"):
        row["status"] = person["status"]
    return row


def resolve_manager(person_id, people_map, teams_map, *, primary_team_id=None):
    """Resolve direct manager: explicit ## Руководитель > group lead > ancestor unit lead."""
    person = people_map.get(person_id)
    if person is None:
        return None
    explicit_id = person.get("managerId")
    if explicit_id and explicit_id != person_id:
        target = people_map.get(explicit_id)
        if target is None:
            return {**_missing(explicit_id), "via": "explicit"}
        return {
            "id": target["id"],
            "name": target["name"],
            **({"role": target["role"]} if target.get("role") else {}),
            "path": target["path"],
            "via": "explicit",
        }

    def _pick_lead(unit_id):
        unit = teams_map.get(unit_id)
        if not unit:
            return None
        leads = [lid for lid in unit.get("leadIds", ()) if lid != person_id]
        if not leads:
            return None
        active = [lid for lid in leads if (people_map.get(lid) or {}).get("status", "active") == "active"]
        chosen_id = active[0] if active else leads[0]
        target = people_map.get(chosen_id)
        if target is None:
            return _missing(chosen_id)
        return {
            "id": target["id"],
            "name": target["name"],
            **({"role": target["role"]} if target.get("role") else {}),
            "path": target["path"],
        }

    candidate_teams = []
    if primary_team_id and primary_team_id in teams_map:
        unit = teams_map[primary_team_id]
        if person_id in unit.get("memberIds", ()) or person_id in unit.get("leadIds", ()):
            candidate_teams.append(primary_team_id)
    active_member = []
    active_lead = []
    archived_other = []
    for tid, unit in sorted(teams_map.items(), key=lambda kv: (kv[1]["name"].casefold(), kv[0])):
        if tid in candidate_teams:
            continue
        is_mem = person_id in unit.get("memberIds", ())
        is_lead = person_id in unit.get("leadIds", ())
        if not is_mem and not is_lead:
            continue
        if unit.get("status", "active") == "archived":
            archived_other.append(tid)
        elif is_mem:
            active_member.append(tid)
        else:
            active_lead.append(tid)
    candidate_teams.extend([*active_member, *active_lead, *archived_other])

    for tid in candidate_teams:
        unit = teams_map[tid]
        is_lead = person_id in unit.get("leadIds", ())
        if not is_lead:
            lead = _pick_lead(tid)
            if lead is not None:
                return {**lead, "via": "group_lead", "viaTeamId": tid, "viaTeamName": unit["name"]}
        # Walk parent units to find the nearest ancestor lead != person_id.
        seen = {tid}
        cur = unit.get("parentId")
        while cur and cur not in seen and cur in teams_map:
            seen.add(cur)
            anc = teams_map[cur]
            lead = _pick_lead(cur)
            if lead is not None:
                return {**lead, "via": "parent_lead", "viaTeamId": cur, "viaTeamName": anc["name"]}
            cur = anc.get("parentId")
    return None


def build_org_path(team_id, teams_map, people_map):
    """Return chain of org units from root down to team_id, each with its leads."""
    if not team_id or team_id not in teams_map:
        return []
    chain = []
    seen = set()
    cur = team_id
    while cur and cur not in seen and cur in teams_map:
        seen.add(cur)
        unit = teams_map[cur]
        chain.append({
            "id": unit["id"],
            "name": unit["name"],
            "path": unit["path"],
            **({"groupKind": unit["groupKind"]} if unit.get("groupKind") else {}),
            "leads": [_lead_brief(lid, people_map) for lid in unit.get("leadIds", ())],
        })
        cur = unit.get("parentId")
    chain.reverse()
    return chain


def build_sub_teams(owner_id, primary_team_id, teams_map, people_map):
    """Return direct active child units for any active unit led by owner_id."""
    if not owner_id:
        return []
    led_ids = {
        tid for tid, unit in teams_map.items()
        if unit.get("status", "active") != "archived" and owner_id in unit.get("leadIds", ())
    }
    if not led_ids:
        return []
    children = []
    for tid, unit in sorted(teams_map.items(), key=lambda kv: (kv[1]["name"].casefold(), kv[0])):
        if unit.get("status", "active") == "archived":
            continue
        if unit.get("parentId") in led_ids and tid not in led_ids:
            children.append({
                "id": unit["id"],
                "name": unit["name"],
                "path": unit["path"],
                **({"groupKind": unit["groupKind"]} if unit.get("groupKind") else {}),
                "memberCount": len(unit.get("memberIds", ())),
                "leads": [_lead_brief(lid, people_map) for lid in unit.get("leadIds", ())],
            })
    return children


def build_owner_anchor(context_view, *, people_map=None, teams_map=None):
    """Build compact strictly-shared Turn-0 owner anchor dict (or None when unconfigured)."""
    owner = context_view.get("owner")
    team = context_view.get("team")
    has_owner = isinstance(owner, dict) and not owner.get("missing") and owner.get("id")
    has_team = isinstance(team, dict) and not team.get("missing") and team.get("id")
    if not has_owner and not has_team:
        return None
    anchor = {}
    if has_owner:
        o_entry = {"id": owner["id"], "name": owner["name"], "path": owner["path"]}
        if owner.get("role"):
            o_entry["role"] = owner["role"]
        anchor["owner"] = o_entry
    if has_team:
        t_entry = {"id": team["id"], "name": team["name"], "path": team["path"]}
        if team.get("groupKind"):
            t_entry["groupKind"] = team["groupKind"]
        anchor["team"] = t_entry
    org_path = context_view.get("orgPath") or []
    if org_path:
        anchor["orgPath"] = [node["name"] for node in org_path if node.get("name")]
    manager = context_view.get("manager")
    if isinstance(manager, dict) and not manager.get("missing") and manager.get("name"):
        m_entry = {"id": manager["id"], "name": manager["name"], "via": manager.get("via")}
        if manager.get("role"):
            m_entry["role"] = manager["role"]
        anchor["manager"] = m_entry
    # Build active member list up to 15 from full team snapshot if available, else context_view["members"].
    active_members = []
    if has_team and teams_map is not None and people_map is not None and team["id"] in teams_map:
        for mid in teams_map[team["id"]].get("memberIds", ()):
            p = people_map.get(mid)
            if p is None or p.get("status", "active") == "inactive":
                continue
            row = {"id": p["id"], "name": p["name"]}
            if p.get("role"):
                row["role"] = p["role"]
            sf = _short_focus(p.get("focus"), 80)
            if sf:
                row["focus"] = sf
            active_members.append(row)
    else:
        for m in context_view.get("members") or ():
            if m.get("missing") or m.get("status", "active") == "inactive":
                continue
            row = {"id": m["id"], "name": m["name"]}
            if m.get("role"):
                row["role"] = m["role"]
            sf = _short_focus(m.get("focus"), 80)
            if sf:
                row["focus"] = sf
            active_members.append(row)
    active_total = len(active_members)
    if active_members:
        anchor["members"] = active_members[:15]
        anchor["membersTotal"] = active_total
        if active_total > 15:
            anchor["membersOmitted"] = active_total - 15
    sub_teams = context_view.get("subTeams") or []
    if sub_teams:
        anchor["subTeams"] = [st["name"] for st in sub_teams[:10] if st.get("name")]
    return anchor


def format_owner_anchor_block(anchor, *, max_chars=1200):
    """Render compact strictly-shared owner anchor for MCP initialize instructions (<= max_chars)."""
    if not anchor:
        return ""

    def _clip(text, limit):
        if len(text) <= limit:
            return text
        return text[: max(1, limit - 1)].rstrip(" ,;:-") + "…"

    lines = ["Active Vault Owner Context (shared profile only):"]
    owner = anchor.get("owner")
    if owner:
        role_part = f" ({_clip(owner['role'], 60)})" if owner.get("role") else ""
        lines.append(f"- Owner: {_clip(owner['name'], 80)}{role_part} [id={owner['id']}]")
    org_path = anchor.get("orgPath") or []
    if org_path:
        path_str = " → ".join(_clip(p, 50) for p in org_path)
        lines.append(f"- Org path: {_clip(path_str, 260)}")
    manager = anchor.get("manager")
    if manager:
        m_role = f" ({_clip(manager['role'], 60)})" if manager.get("role") else ""
        lines.append(f"- Manager: {_clip(manager['name'], 80)}{m_role}")
    team = anchor.get("team")
    members = anchor.get("members") or []
    members_total = anchor.get("membersTotal", len(members))
    sub_teams = anchor.get("subTeams") or []
    if sub_teams:
        lines.append(f"- Sub-teams: {_clip(', '.join(sub_teams), 180)}")

    base_text = "\n".join(lines)
    if team:
        team_label = _clip(team["name"], 80)
        if not members:
            team_line = f"- Direct team: {team_label} [id={team['id']}]"
            if len(base_text) + 1 + len(team_line) <= max_chars:
                lines.append(team_line)
        else:
            prefix = f"- Direct team ({team_label}, {members_total}): "
            formatted = []
            for m in members[:15]:
                details = []
                if m.get("role"):
                    details.append(_clip(m["role"], 48))
                if m.get("focus"):
                    details.append(_clip(m["focus"], 80))
                tag = f" ({'; '.join(details)})" if details else ""
                formatted.append(f"{_clip(m['name'], 60)}{tag}")
            omitted_base = max(0, members_total - len(formatted))
            chosen = []
            for idx, entry in enumerate(formatted):
                rem = omitted_base + (len(formatted) - (idx + 1))
                suffix = f" (+{rem} more via people_read(action='owner_context'))" if rem > 0 else ""
                candidate = base_text + "\n" + prefix + ", ".join([*chosen, entry]) + suffix
                if len(candidate) <= max_chars:
                    chosen.append(entry)
                else:
                    break
            rem = members_total - len(chosen)
            suffix = f" (+{rem} more via people_read(action='owner_context'))" if rem > 0 else ""
            if chosen:
                team_line = prefix + ", ".join(chosen) + suffix
            else:
                team_line = prefix + f"{members_total} members via people_read(action='owner_context')"
            if len(base_text) + 1 + len(team_line) <= max_chars:
                lines.append(team_line)
            else:
                lines.append(_clip(team_line, max(0, max_chars - len(base_text) - 1)))

    result = "\n".join(lines)
    if len(result) > max_chars:
        result = _clip(result, max_chars)
    return result


def _string(value, label):
    if not people._single_line(value):
        raise ValueError(f"Укажите {label} одной непустой строкой.")
    return value


def _paging(limit, offset):
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы от 1 до 100 и неотрицательное смещение.")


def _bounds(lines, markers):
    starts = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == markers[0]]
    ends = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == markers[1]]
    if not starts and not ends:
        return None
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise storage.ConflictError("Проверьте границы раздела связей в Markdown.")
    return starts[0], ends[0]


def _link_marker(line, kind):
    prefix = f"<!-- {kind}-id:"
    if prefix not in line:
        return None
    match = re.search(r"(?<= )" + re.escape(prefix) + r" ([A-Za-z0-9._~%\-]+) -->", line)
    if match is None or line.count(prefix) != 1:
        raise storage.ConflictError("Проверьте ссылку и ID в разделе связей.")
    return match


def _remove_link(lines, index, kind):
    line = lines[index]
    marker = _link_marker(line, kind)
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


def _links(lines, markers, kinds):
    """Read only the marked links; preserve arbitrary owner prose around them."""
    bounds = _bounds(lines, markers)
    links = {}
    if bounds:
        for i in range(bounds[0] + 1, bounds[1]):
            found = [(kind, marker) for kind in kinds if (marker := _link_marker(lines[i], kind))]
            if not found:
                continue
            if len(found) > 1:
                raise storage.ConflictError("Для каждой связи в Markdown нужна отдельная строка.")
            kind, marker = found[0]
            identifier = _string(unquote(marker[1], errors="strict"), "ID")
            key = identifier if markers == _ROSTER else kind
            if key in links:
                raise storage.ConflictError("Одна связь дважды указана в Markdown.")
            links[key] = (identifier, i)
    return links, bounds


def _ensure_section(lines, bounds, heading, markers, newline):
    if bounds:
        return bounds[1]
    if lines and not lines[-1].endswith(("\r", "\n")):
        lines[-1] += newline
    lines.extend(line + newline for line in ("", heading, "", *markers))
    return len(lines) - 1


def _log(lines, message, newline):
    end = _ensure_section(lines, _bounds(lines, _HISTORY), "## История изменений", _HISTORY, newline)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    lines.insert(end, f"- {stamp} · {message}{newline}")


def _strip_legacy_team_markers(lines):
    out = []
    for line in lines:
        stripped = line.rstrip("\r\n")
        if stripped in _ROSTER:
            continue
        ending = line[len(stripped):]
        cleaned = re.sub(r"\s+<!-- person-id: [A-Za-z0-9._~%\-]+ -->\s*$", "", stripped)
        out.append(cleaned + ending)
    lines[:] = out


def _strip_legacy_owner_markers(lines):
    out = []
    for line in lines:
        stripped = line.rstrip("\r\n")
        if stripped in _CONTEXT:
            continue
        ending = line[len(stripped):]
        cleaned = re.sub(r"\s+<!-- (?:owner|team)-id: [A-Za-z0-9._~%\-]+ -->\s*$", "", stripped)
        out.append(cleaned + ending)
    lines[:] = out


def read_group_links(root, path, record):
    """Read group members from legacy markers OR clean CommonMark + Settings/State/teams/."""
    body = record["body"]
    lines = body.splitlines()
    if _ROSTER[0] in body or _ROSTER[1] in body or "<!-- person-id:" in body:
        return _links(lines, _ROSTER, ("person",))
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
            _ROSTER_HEADING,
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


def read_owner_links(root, path, lines):
    """Read owner/team links from Settings/Owner.md (legacy markers OR pure CommonMark + Settings/State/owner/)."""
    joined = "".join(lines) if lines and lines[0].endswith(("\n", "\r")) else "\n".join(lines)
    if _CONTEXT[0] in joined or _CONTEXT[1] in joined or "<!-- owner-id:" in joined or "<!-- team-id:" in joined:
        return _links(lines, _CONTEXT, ("owner", "team"))
    owner_state = state_store.read_state(Path(root), "owner", "profile") if root is not None else None
    window = link_sections.section_window(lines, _CONTEXT_HEADING)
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


def _identity_link(link, identifier):
    return link + " (" + storage.markdown_label(identifier) + ")"


def _missing(identifier):
    return {"id": identifier, "name": None, "path": None, "missing": True}


def _require_revision(revision):
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision):
        raise ValueError("Укажите прочитанную ревизию записи.")


def _check_revision(revision, expected):
    if revision != expected:
        raise storage.ConflictError("Запись изменилась. Перечитайте её перед сохранением.")


class Teams:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.people = people.People(self.root)
        if not any((self.root / folder).is_dir() for folder in ("People", *storage.KINDS.values())):
            raise ValueError("Сначала подготовьте хранилище командой init.")

    def _groups(self, identifiers=None):
        seen = set()
        previous = plan_transaction.previous_versions(self.root)
        for path in self.people.paths(identifiers):
            data = previous[path][0] if path in previous else path.read_bytes()
            try:
                record, header = storage._parse_record(path, data, kinds=_GROUPS)
            except storage.UnmanagedMarkdown:
                continue
            identifier = _string(record["id"], "ID группы")
            _string(record["title"], "название группы")
            if identifier in seen:
                raise ValueError(f"Один ID группы найден в нескольких карточках: {identifier}")
            seen.add(identifier)
            state_store.apply_revision(self.root, record)
            yield path, data, record, header

    def card_paths(self):
        """Yield group cards for folder inventory without counting them as people."""
        for path, _, _, _ in self._groups():
            yield path

    def _group(self, identifier):
        identifier = _string(identifier, "ID группы")
        matches = [entry for entry in self._groups({identifier}) if entry[2]["id"] == identifier]
        if not matches:
            raise FileNotFoundError(f"Группа не найдена: {identifier}")
        return matches[0]

    def _person(self, identifier):
        path, _, record = self.people._locate(identifier)
        return self.people._summary(path, record)

    def _group_summary(self, path, record):
        summary_text, _ = read_group_summary(self.root, record)
        row = {
            "id": record["id"],
            "name": record["title"],
            "path": path.relative_to(self.root).as_posix(),
            "status": storage.validate_team_status(record.get("status")) or "active",
        }
        if record.get("group_kind"):
            row["groupKind"] = record["group_kind"]
        if summary_text:
            row["summary"] = summary_text
        if record.get("aliases"):
            row["aliases"] = list(record["aliases"])
        if record.get("external_id"):
            row["externalId"] = record["external_id"]
        return row

    def create_person(
        self,
        name,
        *,
        request_id,
        placement="root",
        role=None,
        focus=None,
        contacts=None,
        status=None,
        external_id=None,
        aliases=None,
        manager=None,
    ):
        name = _string(name, "имя человека").strip()
        key = _string(request_id, "ключ запроса")
        if len(key) > 128:
            raise ValueError("Ключ запроса должен занимать до 128 символов.")
        if placement not in people.PLACEMENTS:
            raise ValueError("Укажите placement: root или directory.")
        validated_status = storage.validate_person_status(status)
        validated_contacts = storage.validate_contacts(contacts)
        if aliases is not None:
            if not isinstance(aliases, list) or not all(people._single_line(a) for a in aliases):
                raise ValueError("Укажите список дополнительных имён человека.")
            aliases = [a.strip() for a in aliases]
        for val, label in ((role, "должность"), (focus, "фокус"), (external_id, "external_id")):
            if val is not None:
                _string(val, label)
        if manager is not None:
            _string(manager, "ID руководителя")
        identifier = str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/direct/person/{key}"))
        fingerprint = hashlib.sha256(name.encode()).hexdigest()
        fields = {"type": "person", "schema_version": 1, "id": identifier, "title": name, "creation_hash": fingerprint}
        if aliases:
            fields["aliases"] = aliases
        if role is not None:
            fields["role"] = role.strip()
        if focus is not None:
            fields["focus"] = focus.strip()
        if validated_contacts is not None:
            fields["contacts"] = validated_contacts
        if validated_status is not None:
            fields["status"] = validated_status
        if external_id is not None:
            fields["external_id"] = external_id.strip()
        target_dir = people.DIRECTORY_FOLDER if placement == "directory" else "People"
        kinds = {"person": target_dir}
        with storage._write_lock(self.root):
            try:
                entry = self.people._locate(identifier)
            except FileNotFoundError:
                mgr_row = None
                if manager is not None:
                    if manager == identifier:
                        raise ValueError("Человек не может быть собственным руководителем.")
                    mgr_row = self._person(manager)
                folder = storage._inside(self.root, target_dir)
                folder.mkdir(parents=True, exist_ok=True)
                body = "# " + storage.markdown_label(name) + "\n"
                if mgr_row is not None:
                    mgr_link = self._markdown_link(mgr_row, folder)
                    body += f"\n{people._MANAGER_HEADING}\n\n- {mgr_link}\n"
                created_path = storage._publish_record(self.root, fields, body, kinds=kinds)
                if mgr_row is not None:
                    state_store.write_domain(
                        self.root, "person", identifier, "manager",
                        {"id": mgr_row["id"], "path": mgr_row["path"]},
                    )
                _ = created_path
            else:
                if entry[2].get("creation_hash") != fingerprint:
                    raise storage.ConflictError("Ключ запроса уже использован с другим именем.")
            return self._person(identifier)

    def create(
        self,
        name,
        *,
        request_id,
        group_kind=None,
        summary=None,
        parent=None,
        leads=None,
        status=None,
        aliases=None,
        external_id=None,
    ):
        name = _string(name, "название группы").strip()
        key = _string(request_id, "ключ запроса")
        if len(key) > 128:
            raise ValueError("Ключ запроса должен занимать до 128 символов.")
        validated_kind = storage.validate_group_kind(group_kind)
        validated_status = storage.validate_team_status(status)
        validated_summary = _validate_summary(summary)
        if aliases is not None:
            if not isinstance(aliases, list) or not all(people._single_line(a) for a in aliases):
                raise ValueError("Укажите список алиасов подразделения.")
            aliases = [a.strip() for a in aliases]
        if external_id is not None:
            external_id = _string(external_id, "external_id").strip()
        if parent is not None:
            parent = _string(parent, "ID родительского подразделения")
        lead_ids = []
        if leads is not None:
            if not isinstance(leads, list) or not all(people._single_line(pid) for pid in leads):
                raise ValueError("Укажите список ID руководителей подразделения.")
            lead_ids = list(dict.fromkeys(leads))
        identifier = str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/direct/team/{key}"))
        fingerprint = hashlib.sha256(name.encode()).hexdigest()
        fields = {"type": "team", "schema_version": 1, "id": identifier, "title": name, "creation_hash": fingerprint}
        if aliases:
            fields["aliases"] = aliases
        if validated_kind is not None:
            fields["group_kind"] = validated_kind
        if validated_status is not None:
            fields["status"] = validated_status
        if external_id is not None:
            fields["external_id"] = external_id
        with storage._write_lock(self.root):
            try:
                entry = self._group(identifier)
            except FileNotFoundError:
                folder = storage._inside(self.root, _GROUPS["team"])
                folder.mkdir(parents=True, exist_ok=True)
                parent_row = None
                if parent is not None:
                    if parent == identifier:
                        raise ValueError("Нельзя создать цикл в подчинении подразделений.")
                    p_path, _, p_rec, _ = self._group(parent)
                    parent_row = {"id": p_rec["id"], "name": p_rec["title"], "path": p_path.relative_to(self.root).as_posix()}
                lead_rows = [self._person(pid) for pid in lead_ids]
                parts = ["# " + storage.markdown_label(name)]
                if validated_summary:
                    parts.append(f"{_SUMMARY_HEADING}\n\n{validated_summary}")
                if parent_row is not None:
                    parts.append(f"{_PARENT_HEADING}\n\n- {self._markdown_link(parent_row, folder)}")
                if lead_rows:
                    lead_lines = "\n".join("- " + self._markdown_link(row, folder) for row in lead_rows)
                    parts.append(f"{_LEADS_HEADING}\n\n{lead_lines}")
                parts.append(_ROSTER_HEADING)
                body = "\n\n".join(parts) + "\n"
                storage._publish_record(self.root, fields, body, kinds=_GROUPS)
                state_payload = {}
                if parent_row is not None:
                    state_payload["parent"] = {"id": parent_row["id"], "path": parent_row["path"]}
                if lead_rows:
                    state_payload["leads"] = [{"id": r["id"], "path": r["path"]} for r in lead_rows]
                if validated_summary is not None:
                    state_payload["summary"] = validated_summary
                if validated_kind is not None:
                    state_payload["groupKind"] = validated_kind
                if validated_status is not None:
                    state_payload["status"] = validated_status
                if external_id is not None:
                    state_payload["externalId"] = external_id
                if state_payload:
                    state_store.write_domains(self.root, "team", identifier, state_payload)
            else:
                if entry[2].get("creation_hash") != fingerprint:
                    raise storage.ConflictError("Ключ запроса уже использован с другим именем.")
            return self.show(identifier)

    def _group_page(self, match, person_id, limit, offset):
        _paging(limit, offset)
        if not isinstance(match, str):
            raise ValueError("Укажите фрагмент названия группы.")
        term = match.strip().casefold()
        rows = []
        with storage._vault_lock(self.root, write=False):
            for path, _, record, _ in self._groups():
                summary_text, _ = read_group_summary(self.root, record)
                searchable = [record["title"], *record["aliases"], summary_text or ""]
                if term and not any(term in text.casefold() for text in searchable if text):
                    continue
                links, _ = read_group_links(self.root, path, record)
                parent_id, _, _, _ = read_group_parent(self.root, path, record)
                leads, _ = read_group_leads(self.root, path, record)
                row = {
                    **self._group_summary(path, record),
                    "revision": record["revision"],
                    "total": len(links),
                    "parentId": parent_id,
                    "leadIds": list(leads.keys()),
                }
                if person_id is not None:
                    if person_id not in links and person_id not in leads:
                        continue
                    if person_id in links:
                        idx = links[person_id][1]
                        row["line"] = record["body_start"] + max(idx, 0)
                    else:
                        idx = leads[person_id][1]
                        row["line"] = record["body_start"] + max(idx, 0)
                        row["isLead"] = True
                rows.append(row)
        return brief.page(sorted(rows, key=lambda r: (r["name"].casefold(), r["id"])), limit, offset)

    def list(self, match="", limit=20, offset=0):
        return self._group_page(match, None, limit, offset)

    def for_person(self, person_id, *, match="", limit=20, offset=0):
        return self._group_page(match, _string(person_id, "ID человека"), limit, offset)

    def show(self, identifier, *, limit=20, offset=0):
        _paging(limit, offset)
        with storage._vault_lock(self.root, write=False):
            path, _, record, _ = self._group(identifier)
            return self._detail(path, record, limit, offset)

    def _detail(self, path, record, limit=20, offset=0):
        links, _ = read_group_links(self.root, path, record)
        leads_map, _ = read_group_leads(self.root, path, record)
        parent_id, parent_idx, _, _ = read_group_parent(self.root, path, record)
        page = brief.page(links.values(), limit, offset)
        wanted = {key for key, _ in page["items"]} | set(leads_map.keys())
        people_by_id = {r["id"]: self.people._summary(p, r) for p, _, r in self.people._cards(self.people.paths(wanted))
                        if r["id"] in wanted} if wanted else {}
        members = [{**people_by_id.get(key, _missing(key)), "line": record["body_start"] + max(i, 0)}
                   for key, i in page["items"]]
        leads = [{**people_by_id.get(key, _missing(key)), "line": record["body_start"] + max(i, 0)}
                 for key, i in leads_map.values()]
        parent_info = None
        if parent_id is not None:
            p_line = (record["body_start"] + parent_idx) if parent_idx is not None and parent_idx >= 0 else None
            try:
                p_path, _, p_rec, _ = self._group(parent_id)
                parent_info = {
                    "id": p_rec["id"],
                    "name": p_rec["title"],
                    "path": p_path.relative_to(self.root).as_posix(),
                    **({"line": p_line} if p_line is not None else {}),
                }
            except FileNotFoundError:
                parent_info = {**_missing(parent_id), **({"line": p_line} if p_line is not None else {})}
        return {
            **self._group_summary(path, record),
            "parent": parent_info,
            "leads": leads,
            "revision": record["revision"],
            "members": members,
            "total": page["total"],
            "truncated": page["truncated"],
        }

    def _group_history(self, group_id):
        present, raw = state_store.get_domain(self.root, "team", group_id, "history")
        return list(raw) if present and isinstance(raw, list) else []

    def _save_group(self, path, before, header, lines, *, group_id, state_updates=None, extra_tx=()):
        after = header + "".join(lines).encode()
        saved, _ = storage._parse_record(path, after, kinds=_GROUPS)
        tx = [(path, before, after), *extra_tx]
        state_bytes = state_store._UNSET
        if state_updates:
            s_path, s_before, s_after = state_store.prepare_domains(self.root, "team", group_id, state_updates)
            if s_after != s_before:
                tx.append((s_path, s_before, s_after, path))
            state_bytes = s_after
        state_store.apply_revision(self.root, saved, state_bytes=state_bytes)
        if len(tx) > 1:
            plan_transaction.publish(self.root, tx)
        elif tx:
            storage.replace_bytes(path, before, after)
        return self._detail(path, saved)

    def update(self, identifier, revision, **changes):
        """Update team org fields (parent, leads, group_kind, summary, status, aliases, external_id, name)."""
        allowed = {"parent", "leads", "group_kind", "summary", "status", "aliases", "external_id", "name"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(f"Неподдерживаемые поля подразделения: {', '.join(sorted(unknown))}.")
        if not changes:
            raise ValueError("Укажите хотя бы одно поле для обновления подразделения.")
        _require_revision(revision)
        with storage._write_lock(self.root):
            path, before, record, header = self._group(identifier)
            _check_revision(revision, record["revision"])
            newline = storage.header_newline(header)
            lines = record["body"].splitlines(keepends=True)
            header_patch = {}
            state_updates = {}
            log_parts = []
            profile_edits = ()

            if "name" in changes:
                new_name = _string(changes["name"], "название группы").strip()
                if new_name != record["title"]:
                    header_patch["title"] = new_name
                    old = "# " + storage.markdown_label(record["title"])
                    if lines and lines[0].rstrip("\r\n") == old:
                        lines[0] = "# " + storage.markdown_label(new_name) + lines[0][len(old):]
                    profile_edits = self._renamed_profile_link(identifier, path, new_name)
                    log_parts.append(f"Название «{storage.markdown_label(record['title'])}» → «{storage.markdown_label(new_name)}»")
            if "aliases" in changes:
                aliases = changes["aliases"]
                if aliases is None:
                    aliases = []
                if not isinstance(aliases, list) or not all(people._single_line(a) for a in aliases):
                    raise ValueError("Укажите список алиасов подразделения.")
                cleaned_aliases = [a.strip() for a in aliases]
                if cleaned_aliases != record["aliases"]:
                    header_patch["aliases"] = cleaned_aliases
                    log_parts.append("Обновлены алиасы")
            if "group_kind" in changes:
                kind_val = storage.validate_group_kind(changes["group_kind"])
                if kind_val != record.get("group_kind"):
                    header_patch["group_kind"] = kind_val
                    log_parts.append(f"Тип → {kind_val or 'не указан'}")
                state_updates["groupKind"] = kind_val
            if "status" in changes:
                st_val = storage.validate_team_status(changes["status"])
                if st_val != record.get("status"):
                    header_patch["status"] = st_val
                    log_parts.append(f"Статус → {st_val or 'active'}")
                state_updates["status"] = st_val or "active"
            if "external_id" in changes:
                ext_val = changes["external_id"]
                if ext_val is not None:
                    ext_val = _string(ext_val, "external_id").strip()
                if ext_val != record.get("external_id"):
                    header_patch["external_id"] = ext_val
                    log_parts.append("Обновлён external_id")
                state_updates["externalId"] = ext_val
            if "summary" in changes:
                sum_val = _validate_summary(changes["summary"])
                link_sections.replace_section_content(
                    lines,
                    _SUMMARY_HEADING,
                    sum_val.splitlines() if sum_val else None,
                    newline,
                    before_headings=(_PARENT_HEADING, _LEADS_HEADING, _ROSTER_HEADING),
                )
                state_updates["summary"] = sum_val
                log_parts.append("Обновлено описание подразделения")
            if "parent" in changes:
                new_parent = changes["parent"]
                if new_parent is not None:
                    new_parent = _string(new_parent, "ID родительского подразделения")
                    p_path, _, p_rec, _ = self._group(new_parent)
                    parent_map = {}
                    for gp, _, gr, _ in self._groups():
                        gp_parent, _, _, _ = read_group_parent(self.root, gp, gr)
                        parent_map[gr["id"]] = gp_parent
                    check_parent_cycle(parent_map, identifier, new_parent)
                    p_row = {"id": p_rec["id"], "name": p_rec["title"], "path": p_path.relative_to(self.root).as_posix()}
                    link_sections.replace_section_content(
                        lines,
                        _PARENT_HEADING,
                        ["- " + self._markdown_link(p_row, path.parent)],
                        newline,
                        before_headings=(_LEADS_HEADING, _ROSTER_HEADING),
                    )
                    state_updates["parent"] = {"id": p_row["id"], "path": p_row["path"]}
                    log_parts.append("Родитель → " + _identity_link(self._markdown_link(p_row, path.parent), new_parent))
                else:
                    link_sections.replace_section_content(lines, _PARENT_HEADING, None, newline)
                    state_updates["parent"] = None
                    log_parts.append("Снято подчинение")
            if "leads" in changes:
                raw_leads = changes["leads"]
                if raw_leads is None:
                    raw_leads = []
                if not isinstance(raw_leads, list) or not all(people._single_line(pid) for pid in raw_leads):
                    raise ValueError("Укажите список ID руководителей подразделения.")
                lead_ids = list(dict.fromkeys(raw_leads))
                lead_rows = [self._person(pid) for pid in lead_ids]
                lead_lines = ["- " + self._markdown_link(row, path.parent) for row in lead_rows]
                link_sections.replace_section_content(
                    lines,
                    _LEADS_HEADING,
                    lead_lines or None,
                    newline,
                    before_headings=(_ROSTER_HEADING,),
                )
                state_updates["leads"] = [{"id": r["id"], "path": r["path"]} for r in lead_rows]
                log_parts.append(f"Обновлены руководители ({len(lead_rows)})")

            new_header = storage._patch_header(header, record, header_patch)
            if log_parts:
                stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
                hist = self._group_history(identifier)
                hist.append({"updated": stamp, "message": " · ".join(log_parts)})
                state_updates["history"] = hist
            return self._save_group(
                path, before, new_header, lines, group_id=identifier,
                state_updates=state_updates or None, extra_tx=profile_edits,
            )

    def rename(self, identifier, name, revision):
        _require_revision(revision)
        name = _string(name, "название группы").strip()
        with storage._write_lock(self.root):
            path, before, record, header = self._group(identifier)
            profile_edits = self._renamed_profile_link(identifier, path, name)
            if record["title"] != name:
                _check_revision(revision, record["revision"])
                header = storage._patch_header(header, record, {"title": name})
                old = "# " + storage.markdown_label(record["title"])
                lines = record["body"].splitlines(keepends=True)
                if lines and lines[0].rstrip("\r\n") == old:
                    lines[0] = "# " + storage.markdown_label(name) + lines[0][len(old):]
                previous = storage.markdown_label(record["title"])
                current = storage.markdown_label(name)
                stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
                hist = self._group_history(identifier)
                hist.append({"updated": stamp, "message": f"Название группы «{previous}» → «{current}» ({identifier})"})
                return self._save_group(path, before, header, lines, group_id=identifier,
                                        state_updates={"history": hist}, extra_tx=profile_edits)
            if len(profile_edits) > 1:
                storage.publish_transaction(self.root, list(profile_edits))
            elif profile_edits:
                storage.replace_bytes(*profile_edits[0])
            return self._detail(path, record)

    def _renamed_profile_link(self, identifier, group_path, name):
        path, data, lines, refs, _ = self._profile(selected_team=identifier)
        if "team" not in refs or refs["team"][0] != identifier:
            return ()
        index = refs["team"][1]
        if index < 0:
            return ()
        row = lines[index]
        link = storage.markdown_link(name, group_path, path.parent)
        marker = _link_marker(row, "team")
        if marker is not None:
            before = row[:marker.start()]
            if before.endswith(link + " "):
                return ()
            previous = re.match(r"(Моя команда — )\[(?:\\.|[^\]\\])*\]\([^)]+\)", before)
            if previous:
                before = previous[1] + link + before[previous.end():]
            if not before.endswith(link + " "):
                before += link + " "
            lines[index] = before + row[marker.start():]
        else:
            ending = row[len(row.rstrip("\r\n")):]
            stripped = row.rstrip("\r\n")
            updated = re.sub(r"(Моя команда — )\[(?:\\.|[^\]\\])*\]\([^)]+\)", lambda m: m[1] + link, stripped, count=1)
            if updated == stripped:
                return ()
            lines[index] = updated + ending
        ops = [(path, data, "".join(lines).encode())]
        existing_state = state_store.read_state(self.root, "owner", "profile")
        if isinstance(existing_state, dict) and isinstance(existing_state.get("team"), dict) and existing_state["team"].get("id") == identifier:
            new_rel = group_path.relative_to(self.root).as_posix()
            if existing_state["team"].get("path") != new_rel:
                s_path, s_before, s_after = state_store.prepare_domains(
                    self.root, "owner", "profile",
                    {"team": {"id": identifier, "path": new_rel}},
                )
                if s_after != s_before:
                    ops.append((s_path, s_before, s_after, path))
        return tuple(ops)

    def _markdown_link(self, row, directory):
        return storage.markdown_link(row["name"], self.root / row["path"], directory)

    def _identity(self, kind, identifier):
        if kind in ("person", "owner"):
            return self._person(identifier)
        path, _, record, _ = self._group(identifier)
        return self.people._summary(path, record)

    def _previous_identity(self, kind, identifier, directory):
        # Audit only the canonical identity even if the owner added a private
        # annotation alongside its link. After removal the ID remains usable.
        try:
            row = self._identity(kind, identifier)
        except FileNotFoundError:
            return storage.markdown_label(identifier)
        return _identity_link(self._markdown_link(row, directory), identifier)

    def member(self, identifier, person_id, *, present, revision):
        _require_revision(revision)
        person_id = _string(person_id, "ID человека")
        if type(present) is not bool:
            raise ValueError("Укажите, нужно добавить человека в группу или исключить.")
        with storage._write_lock(self.root):
            path, before, record, header = self._group(identifier)
            lines = record["body"].splitlines(keepends=True)
            is_legacy = _ROSTER[0] in record["body"] or _ROSTER[1] in record["body"] or "<!-- person-id:" in record["body"]
            links, _ = read_group_links(self.root, path, record)
            if (person_id in links) != present:
                _check_revision(revision, record["revision"])
                newline = storage.header_newline(header)
                extra_paths = {}
                if present:
                    person = self._person(person_id)
                    extra_paths[person_id] = person["path"]
                    link = self._markdown_link(person, path.parent)
                    if is_legacy:
                        _strip_legacy_team_markers(lines)
                    link_sections.insert_clean_link(lines, _ROSTER_HEADING, "- " + link, newline)
                    change = "Добавлен участник · " + _identity_link(link, person_id)
                    new_ids = [*links.keys(), person_id]
                else:
                    idx = links[person_id][1]
                    if is_legacy and idx >= 0:
                        _remove_link(lines, idx, "person")
                        _strip_legacy_team_markers(lines)
                    elif idx >= 0:
                        found = link_sections.extract_line_links(self.root, path.parent, lines[idx].rstrip("\r\n"))
                        norm_rel = next((n for _, _, n in found if n.startswith("People/")), None)
                        link_sections.remove_clean_link(lines, idx, root=self.root, card_dir=path.parent, norm_rel=norm_rel)
                    change = "Исключён участник · " + self._previous_identity("person", person_id, path.parent)
                    new_ids = [pid for pid in links if pid != person_id]
                _, existing_mem = state_store.get_domain(self.root, "team", identifier, "members")
                path_by_id = {}
                if isinstance(existing_mem, list):
                    for item in existing_mem:
                        if isinstance(item, dict) and item.get("id") and item.get("path"):
                            path_by_id[item["id"]] = item["path"]
                path_by_id.update(extra_paths)
                for line in lines:
                    for _, _, norm in link_sections.extract_line_links(self.root, path.parent, line.rstrip("\r\n")):
                        if norm.startswith("People/"):
                            cid = link_sections.read_card_id(self.root, norm, ("person",))
                            if cid:
                                path_by_id[cid] = norm
                members_state = [
                    {"id": pid, **({"path": path_by_id[pid]} if pid in path_by_id else {})}
                    for pid in dict.fromkeys(new_ids)
                ]
                stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
                hist = self._group_history(identifier)
                hist.append({"updated": stamp, "message": change})
                return self._save_group(
                    path, before, header, lines, group_id=identifier,
                    state_updates={"members": members_state, "history": hist},
                )
            return self._detail(path, record)

    def _profile(self, *, selected_team=None):
        path = storage._inside(self.root, _PROFILE)
        previous = plan_transaction.previous_versions(self.root)
        if path in previous:
            data = previous[path][0]
        else:
            data = path.read_bytes() if path.exists() else None
        lines = data.decode().splitlines(keepends=True) if data is not None else []
        refs, bounds = read_owner_links(self.root, path, lines)
        if selected_team is not None:
            if "team" not in refs or refs["team"][0] != selected_team:
                return path, data, [], {}, None
        return path, data, lines, refs, bounds

    def link_fragment(self, relative, start, end):
        """Expose one current link or shared profile/unit line from Owner.md, a team, or a person card."""
        with storage._vault_lock(self.root, write=False):
            if relative.as_posix() == _PROFILE:
                path, _, lines, refs, _ = self._profile()
                links = [(kind, key, i) for kind, (key, i) in refs.items() if i >= 0]
                first, command = 1, "owner-context"
                extra_lines = {}
            elif (relative.parts[:1] == ("People",) and relative.suffix.lower() == ".md"
                  and all(not part.startswith(".") for part in relative.parts)):
                path = storage._inside(self.root, relative)
                if not path.is_file():
                    return None
                raw_bytes = path.read_bytes()
                try:
                    record, _ = storage._parse_record(path, raw_bytes, kinds=_GROUPS)
                except storage.UnmanagedMarkdown:
                    # Check if this is a canonical person card with shared YAML or ## Руководитель line.
                    try:
                        p_record, _ = storage._parse_record(path, raw_bytes, kinds={"person"})
                    except (storage.UnmanagedMarkdown, ValueError):
                        return None
                    if start == end:
                        shared = self.people.shared_profile_lines(path, raw_bytes, p_record)
                        if start in shared:
                            return shared[start]
                    return None
                lines = record["body"].splitlines()
                refs, _ = read_group_links(self.root, path, record)
                leads_refs, _ = read_group_leads(self.root, path, record)
                parent_id, parent_idx, _, _ = read_group_parent(self.root, path, record)
                links = [("person", key, i) for key, i in refs.values() if i >= 0]
                links.extend(("person", key, i) for key, i in leads_refs.values() if i >= 0)
                if parent_id is not None and parent_idx is not None and parent_idx >= 0:
                    links.append(("team", parent_id, parent_idx))
                first, command = record["body_start"], "team-show"
                extra_lines = {}
                raw_lines = raw_bytes.decode("utf-8").splitlines()
                field_lines = record.get("field_lines") or {}
                for key in _TEAM_HEADER_SHARED_KEYS:
                    line_no = field_lines.get(key)
                    if line_no and 1 <= line_no <= len(raw_lines):
                        if key == "aliases" and not record.get("aliases"):
                            continue
                        if key == "group_kind" and not record.get("group_kind"):
                            continue
                        if key == "status" and not record.get("status"):
                            continue
                        extra_lines[line_no] = raw_lines[line_no - 1].rstrip()
                sum_win = link_sections.section_window(lines, _SUMMARY_HEADING)
                if sum_win is not None:
                    _, b_start, b_end = sum_win
                    code, _ = people.fenced_lines([l.rstrip("\r\n") for l in lines], comments=False)
                    for idx in range(b_start, b_end):
                        if idx not in code and lines[idx].strip():
                            extra_lines[first + idx] = lines[idx].strip()
            else:
                return None
            for kind, identifier, i in links:
                if start == end == first + i:
                    raw = lines[i].rstrip()
                    marker_match = _link_marker(raw, kind)
                    try:
                        target = self._identity(kind, identifier)
                    except FileNotFoundError:
                        return marker_match[0] if marker_match else identifier
                    link = self._markdown_link(target, path.parent)
                    if marker_match:
                        full = link + " " + marker_match[0]
                        return full if full in raw else marker_match[0]
                    return link if link in raw else identifier
            if start == end and start in extra_lines:
                return extra_lines[start]
            raise ValueError(f"Укажите одну строку текущей связи. Актуальные номера возвращает {command}.")

    def _snapshot_from_disk(self):
        """Read lightweight shared-only people_map and teams_map from disk (no facts or personal notes)."""
        people_map = {}
        for path, _, record in self.people._cards(warnings=[]):
            mgr_id, _, _ = people.read_person_manager(self.root, path, record)
            summary = self.people._summary(path, record)
            people_map[record["id"]] = {
                **summary,
                "aliases": list(record.get("aliases") or ()),
                "managerId": mgr_id,
            }
        teams_map = {}
        for path, _, record, _ in self._groups():
            parent_id, _, _, _ = read_group_parent(self.root, path, record)
            leads, _ = read_group_leads(self.root, path, record)
            members, _ = read_group_links(self.root, path, record)
            summary = self._group_summary(path, record)
            teams_map[record["id"]] = {
                **summary,
                "parentId": parent_id,
                "leadIds": list(leads.keys()),
                "memberIds": list(members.keys()),
            }
        return people_map, teams_map

    def context(self, *, limit=10, offset=0, snapshot=None):
        _paging(limit, offset)
        with storage._vault_lock(self.root, write=False):
            _, data, _, refs, _ = self._profile()
            return self._context_view(data, refs, limit, offset, snapshot=snapshot)

    def _context_view(self, data, refs, limit=10, offset=0, *, state_bytes=state_store._UNSET, snapshot=None):
        md_rev = hashlib.sha256(data or b"").hexdigest()
        eff_rev = state_store.effective_revision(self.root, "owner", "profile", md_rev, state_bytes=state_bytes)
        result = {
            "path": _PROFILE,
            "revision": eff_rev,
            "owner": None,
            "team": None,
            "ownerLine": None,
            "teamLine": None,
            "orgPath": [],
            "manager": None,
            "subTeams": [],
            "members": [],
            "total": 0,
            "truncated": False,
        }
        owner_id = None
        team_id = None
        for key, (identifier, index) in refs.items():
            result[key + "Line"] = (index + 1) if index >= 0 else None
            try:
                if key == "owner":
                    if snapshot is not None and identifier in snapshot[0]:
                        p = snapshot[0][identifier]
                        result[key] = {k: p[k] for k in ("id", "name", "path", "placement", "status", "role", "focus", "contacts", "externalId") if k in p}
                    else:
                        result[key] = self._person(identifier)
                    owner_id = identifier
                else:
                    group = self.show(identifier, limit=limit, offset=offset)
                    t_brief = {k: group[k] for k in ("id", "name", "path", "groupKind", "status", "summary") if k in group}
                    result[key] = t_brief
                    result.update({k: group[k] for k in ("members", "total", "truncated")})
                    team_id = identifier
            except FileNotFoundError:
                result[key] = _missing(identifier)
        if owner_id is not None or team_id is not None:
            try:
                people_map, teams_map = snapshot if snapshot is not None else self._snapshot_from_disk()
                primary_team = team_id
                if primary_team is None and owner_id is not None:
                    for tid, unit in sorted(teams_map.items(), key=lambda kv: (kv[1]["name"].casefold(), kv[0])):
                        if unit.get("status", "active") != "archived" and (
                            owner_id in unit.get("leadIds", ()) or owner_id in unit.get("memberIds", ())
                        ):
                            primary_team = tid
                            break
                if primary_team is not None:
                    result["orgPath"] = build_org_path(primary_team, teams_map, people_map)
                if owner_id is not None:
                    result["manager"] = resolve_manager(owner_id, people_map, teams_map, primary_team_id=team_id)
                    result["subTeams"] = build_sub_teams(owner_id, team_id, teams_map, people_map)
            except (OSError, ValueError):
                pass
        return result

    def set_context(self, *, revision, **changes):
        _require_revision(revision)
        if changes.keys() - {"owner", "team"} or not changes:
            raise ValueError("Укажите владельца или выбранную команду.")
        with storage._write_lock(self.root):
            path, data, lines, refs, _ = self._profile()
            updated = {key: value for key, value in changes.items()
                       if value != (refs[key][0] if key in refs else None)}
            if updated:
                cur_md_rev = hashlib.sha256(data or b"").hexdigest()
                cur_eff_rev = state_store.effective_revision(self.root, "owner", "profile", cur_md_rev)
                _check_revision(revision, cur_eff_rev)
                newline = "\r\n" if any(line.endswith("\r\n") for line in lines) else "\n"
                raw_text = (data or b"").decode("utf-8")
                is_legacy = _CONTEXT[0] in raw_text or _CONTEXT[1] in raw_text or "<!-- owner-id:" in raw_text or "<!-- team-id:" in raw_text
                existing_state = state_store.read_state(self.root, "owner", "profile") or {}
                owner_entry = existing_state.get("owner")
                team_entry = existing_state.get("team")
                # Seed current owner/team entries if upgrading from legacy
                for k, cur_ref in refs.items():
                    if k == "owner" and owner_entry is None:
                        try:
                            p_row = self._person(cur_ref[0])
                            owner_entry = {"id": cur_ref[0], "path": p_row["path"]}
                        except FileNotFoundError:
                            owner_entry = {"id": cur_ref[0]}
                    if k == "team" and team_entry is None:
                        try:
                            t_row = self._identity("team", cur_ref[0])
                            team_entry = {"id": cur_ref[0], "path": t_row["path"]}
                        except FileNotFoundError:
                            team_entry = {"id": cur_ref[0]}

                additions = {}
                log = []
                for key, value in updated.items():
                    label = "Моя карточка" if key == "owner" else "Моя команда"
                    previous = "не выбрано"
                    if key in refs:
                        previous = self._previous_identity(key, refs[key][0], path.parent)
                    current = "не выбрано"
                    if value is not None:
                        row = self._identity(key, value)
                        link = self._markdown_link(row, path.parent)
                        additions[key] = label + " — " + link
                        current = _identity_link(link, value)
                        entry_obj = {"id": value, "path": row["path"]}
                    else:
                        entry_obj = None
                    if key == "owner":
                        owner_entry = entry_obj
                    else:
                        team_entry = entry_obj
                    log.append(label + " · " + previous + " → " + current)

                if not lines:
                    lines.append("# Профиль владельца" + newline)
                # Update plain clean lines in place; remove superseded lines otherwise.
                inserted_in_place = set()
                for i, key in sorted(((refs[k][1], k) for k in updated if k in refs and refs[k][1] >= 0), reverse=True):
                    if (
                        not is_legacy
                        and key in additions
                        and link_sections._GENERATED_LABELED.fullmatch(lines[i].rstrip("\r\n"))
                    ):
                        ending = lines[i][len(lines[i].rstrip("\r\n")):] or newline
                        lines[i] = additions[key] + ending
                        inserted_in_place.add(key)
                    elif is_legacy and _link_marker(lines[i], key) is not None:
                        _remove_link(lines, i, key)
                    else:
                        found = link_sections.extract_line_links(self.root, path.parent, lines[i].rstrip("\r\n"))
                        norm_rel = found[0][2] if found else None
                        link_sections.remove_clean_link(lines, i, root=self.root, card_dir=path.parent, norm_rel=norm_rel)
                lines[:] = [line for line in lines if line != ""]
                if is_legacy:
                    _strip_legacy_owner_markers(lines)
                for key, add_line in additions.items():
                    if key not in inserted_in_place:
                        link_sections.insert_clean_link(lines, _CONTEXT_HEADING, add_line, newline)
                after = "".join(lines).encode()
                stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
                hist = list(existing_state.get("history", [])) if isinstance(existing_state.get("history"), list) else []
                hist.append({"updated": stamp, "message": " · ".join(log)})
                s_path, s_before, s_after = state_store.prepare_domains(
                    self.root, "owner", "profile",
                    {"owner": owner_entry, "team": team_entry, "history": hist},
                )
                path.parent.mkdir(parents=True, exist_ok=True)
                tx = [(path, data, after)]
                if s_after != s_before:
                    tx.append((s_path, s_before, s_after, path))
                storage.publish_transaction(self.root, tx)
                refs, _ = read_owner_links(self.root, path, after.decode().splitlines(keepends=True))
                return self._context_view(after, refs, state_bytes=s_after)
            return self._context_view(data, refs)

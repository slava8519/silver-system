"""Compute a strictly shared owner context from an existing directory snapshot."""

from __future__ import annotations

from typing import Any, Mapping, cast

from .contracts import (
    EntityBrief,
    MissingEntity,
    OrgPathNode,
    OwnerAnchor,
    OwnerAnchorManager,
    OwnerAnchorMember,
    OwnerAnchorOwner,
    OwnerAnchorTeam,
    PersonSnapshotRow,
    SubTeamNode,
    TeamSnapshotRow,
)

PeopleSnapshotMap = Mapping[str, PersonSnapshotRow]
TeamsSnapshotMap = Mapping[str, TeamSnapshotRow]


def missing_entity(identifier: str) -> MissingEntity:
    return {"id": identifier, "name": None, "path": None, "missing": True}


def _short_focus(value: object, max_len: int = 80) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = " ".join(value.split())
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rstrip(" ,;:-") + "…"


def lead_brief(lead_id: str, people_map: PeopleSnapshotMap) -> EntityBrief:
    person = people_map.get(lead_id)
    if person is None:
        return cast(EntityBrief, missing_entity(lead_id))
    row: EntityBrief = {"id": person["id"], "name": person["name"], "path": person["path"]}
    if "role" in person:
        row["role"] = person["role"]
    if "status" in person:
        row["status"] = person["status"]
    return row


def resolve_manager(
    person_id: str, people_map: PeopleSnapshotMap, teams_map: TeamsSnapshotMap, *, primary_team_id: str | None = None
) -> EntityBrief | None:
    """Resolve direct manager: explicit ## Руководитель > group lead > ancestor unit lead."""
    person = people_map.get(person_id)
    if person is None:
        return None
    explicit_id = person.get("managerId")
    if explicit_id and explicit_id != person_id:
        target = people_map.get(explicit_id)
        if target is None:
            return cast(EntityBrief, {**missing_entity(explicit_id), "via": "explicit"})
        explicit: EntityBrief = {
            "id": target["id"],
            "name": target["name"],
            "path": target["path"],
            "via": "explicit",
        }
        if "role" in target:
            explicit["role"] = target["role"]
        return explicit

    def _pick_lead(unit_id: str) -> EntityBrief | None:
        unit = teams_map.get(unit_id)
        if not unit:
            return None
        leads = [lid for lid in unit.get("leadIds", ()) if lid != person_id]
        if not leads:
            return None
        active = [lid for lid in leads if (p := people_map.get(lid)) is None or p.get("status", "active") == "active"]
        chosen_id = active[0] if active else leads[0]
        target = people_map.get(chosen_id)
        if target is None:
            return cast(EntityBrief, missing_entity(chosen_id))
        brief_row: EntityBrief = {
            "id": target["id"],
            "name": target["name"],
            "path": target["path"],
        }
        if "role" in target:
            brief_row["role"] = target["role"]
        return brief_row

    candidate_teams: list[str] = []
    if primary_team_id and primary_team_id in teams_map:
        unit = teams_map[primary_team_id]
        if person_id in unit.get("memberIds", ()) or person_id in unit.get("leadIds", ()):
            candidate_teams.append(primary_team_id)
    active_member: list[str] = []
    active_lead: list[str] = []
    archived_other: list[str] = []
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


def build_org_path(team_id: str | None, teams_map: TeamsSnapshotMap, people_map: PeopleSnapshotMap) -> list[OrgPathNode]:
    """Return chain of org units from root down to team_id, each with its leads."""
    if not team_id or team_id not in teams_map:
        return []
    chain: list[OrgPathNode] = []
    seen: set[str] = set()
    cur: str | None = team_id
    while cur and cur not in seen and cur in teams_map:
        seen.add(cur)
        unit = teams_map[cur]
        node: OrgPathNode = {
            "id": unit["id"],
            "name": unit["name"],
            "path": unit["path"],
            "leads": [lead_brief(lid, people_map) for lid in unit.get("leadIds", ())],
        }
        if "groupKind" in unit:
            node["groupKind"] = unit["groupKind"]
        chain.append(node)
        cur = unit.get("parentId")
    chain.reverse()
    return chain


def build_sub_teams(
    owner_id: str | None, primary_team_id: str | None, teams_map: TeamsSnapshotMap, people_map: PeopleSnapshotMap
) -> list[SubTeamNode]:
    """Return direct active child units for any active unit led by owner_id."""
    if not owner_id:
        return []
    led_ids = {
        tid for tid, unit in teams_map.items()
        if unit.get("status", "active") != "archived" and owner_id in unit.get("leadIds", ())
    }
    if not led_ids:
        return []
    children: list[SubTeamNode] = []
    for tid, unit in sorted(teams_map.items(), key=lambda kv: (kv[1]["name"].casefold(), kv[0])):
        if unit.get("status", "active") == "archived":
            continue
        if unit.get("parentId") in led_ids and tid not in led_ids:
            sub: SubTeamNode = {
                "id": unit["id"],
                "name": unit["name"],
                "path": unit["path"],
                "memberCount": len(unit.get("memberIds", ())),
                "leads": [lead_brief(lid, people_map) for lid in unit.get("leadIds", ())],
            }
            if "groupKind" in unit:
                sub["groupKind"] = unit["groupKind"]
            children.append(sub)
    return children


def build_owner_anchor(
    context_view: Mapping[str, Any], *, people_map: PeopleSnapshotMap | None = None, teams_map: TeamsSnapshotMap | None = None
) -> OwnerAnchor | None:
    """Build compact strictly-shared Turn-0 owner anchor dict (or None when unconfigured)."""
    owner = context_view.get("owner")
    team = context_view.get("team")
    anchor: OwnerAnchor = {}
    if isinstance(owner, dict) and not owner.get("missing") and owner.get("id"):
        o_entry: OwnerAnchorOwner = {"id": owner["id"], "name": owner["name"], "path": owner["path"]}
        if owner.get("role"):
            o_entry["role"] = owner["role"]
        anchor["owner"] = o_entry
    if isinstance(team, dict) and not team.get("missing") and team.get("id"):
        t_entry: OwnerAnchorTeam = {"id": team["id"], "name": team["name"], "path": team["path"]}
        if team.get("groupKind"):
            t_entry["groupKind"] = team["groupKind"]
        anchor["team"] = t_entry
    if not anchor:
        return None
    org_path = context_view.get("orgPath") or []
    if org_path:
        anchor["orgPath"] = [node["name"] for node in org_path if node.get("name")]
    manager = context_view.get("manager")
    if isinstance(manager, dict) and not manager.get("missing") and manager.get("name"):
        m_entry: OwnerAnchorManager = {"id": manager["id"], "name": manager["name"], "via": manager.get("via")}
        if manager.get("role"):
            m_entry["role"] = manager["role"]
        anchor["manager"] = m_entry
    # Build active member list up to 15 from full team snapshot if available, else context_view["members"].
    active_members: list[OwnerAnchorMember] = []
    team_id = anchor.get("team", {}).get("id")
    if team_id and teams_map is not None and people_map is not None and team_id in teams_map:
        for mid in teams_map[team_id].get("memberIds", ()):
            p = people_map.get(mid)
            if p is None or p.get("status", "active") == "inactive":
                continue
            row: OwnerAnchorMember = {"id": p["id"], "name": p["name"]}
            if "role" in p:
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


def format_owner_anchor_block(anchor: OwnerAnchor | Mapping[str, Any] | None, *, max_chars: int = 1200) -> str:
    """Render compact strictly-shared owner anchor for MCP initialize instructions (<= max_chars)."""
    if not anchor:
        return ""

    def _clip(text: str, limit: int) -> str:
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
            chosen: list[str] = []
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

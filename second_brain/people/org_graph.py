"""Org-structure graph queries, Turn-0 owner anchor, and SQLite-cached directory access."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, cast

from ..core import brief, storage
from ..search import search_index
from ..core.text_utils import normalize
from . import people, teams


def _load_from_sqlite(root: Path) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]] | None:
    """Read (people_map, teams_map) from warm unified SQLite org_entities table, or None."""
    try:
        with search_index.optional(root, allow_sync=True) as db:
            if db is None:
                return None
            # Check table exists (guards older SQLite schemas before v19).
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='org_entities'"
            ).fetchone()
            if not exists:
                return None
            people_map: dict[str, dict[str, Any]] = {}
            teams_map: dict[str, dict[str, Any]] = {}
            for row in db.execute(
                """SELECT entity_type, id, path, title, aliases, role, focus, contacts,
                          status, placement, group_kind, summary, external_id,
                          parent_id, manager_id, lead_ids, member_ids
                   FROM org_entities"""
            ):
                etype = row["entity_type"]
                aliases = json.loads(row["aliases"]) if row["aliases"] else []
                if etype == "person":
                    item: dict[str, Any] = {
                        "id": row["id"], "name": row["title"], "path": row["path"],
                        "placement": row["placement"] or "root", "status": row["status"] or "active",
                        "aliases": aliases, "managerId": row["manager_id"],
                    }
                    if row["role"]:
                        item["role"] = row["role"]
                    if row["focus"]:
                        item["focus"] = row["focus"]
                    if row["contacts"]:
                        item["contacts"] = json.loads(row["contacts"])
                    if row["external_id"]:
                        item["externalId"] = row["external_id"]
                    people_map[row["id"]] = item
                elif etype == "team":
                    item = {
                        "id": row["id"], "name": row["title"], "path": row["path"],
                        "status": row["status"] or "active", "aliases": aliases,
                        "parentId": row["parent_id"],
                        "leadIds": json.loads(row["lead_ids"]) if row["lead_ids"] else [],
                        "memberIds": json.loads(row["member_ids"]) if row["member_ids"] else [],
                    }
                    if row["group_kind"]:
                        item["groupKind"] = row["group_kind"]
                    if row["summary"]:
                        item["summary"] = row["summary"]
                    if row["external_id"]:
                        item["externalId"] = row["external_id"]
                    teams_map[row["id"]] = item
            return people_map, teams_map
    except Exception:
        return None


def load_snapshot(
    root: Path,
    *,
    use_cache: bool = True,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Return (people_map, teams_map) strictly from shared metadata (never ## Личные наблюдения)."""
    resolved = Path(root).expanduser().resolve()
    if use_cache:
        cached = _load_from_sqlite(resolved)
        if cached is not None:
            return cached
    service = teams.Teams(resolved)
    with storage.vault_lock(resolved, write=False):
        return cast("tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]", service.snapshot_from_disk())


def owner_context(root: Path, *, limit: int = 10, offset: int = 0) -> dict[str, Any]:
    """Enriched owner context using cached org snapshot when available."""
    resolved = Path(root).expanduser().resolve()
    service = teams.Teams(resolved)
    snapshot = load_snapshot(resolved, use_cache=True)
    return cast("dict[str, Any]", service.context(limit=limit, offset=offset, snapshot=snapshot))


def owner_anchor(root: Path) -> dict[str, Any] | None:
    """Build compact strictly-shared owner anchor for MCP initialize and vault_overview(attention)."""
    resolved = Path(root).expanduser().resolve()
    try:
        profile_path = storage.inside_vault(resolved, teams.OWNER_PROFILE_PATH)
        if not profile_path.is_file():
            return None
        service = teams.Teams(resolved)
        with storage.vault_lock(resolved, write=False):
            _, _, _, refs, _ = service.owner_profile()
        if not refs:
            return None
        people_map, teams_map = load_snapshot(resolved, use_cache=True)
        owner_id = refs["owner"][0] if "owner" in refs else None
        team_id = refs["team"][0] if "team" in refs else None
        owner_row = people_map.get(owner_id) if owner_id else None
        team_row = teams_map.get(team_id) if team_id else None
        if owner_row is None and team_row is None:
            return None
        primary_team = team_id if team_row is not None else None
        if primary_team is None and owner_id is not None:
            for tid, unit in sorted(teams_map.items(), key=lambda kv: (kv[1]["name"].casefold(), kv[0])):
                if unit.get("status", "active") != "archived" and (
                    owner_id in unit.get("leadIds", ()) or owner_id in unit.get("memberIds", ())
                ):
                    primary_team = tid
                    break
        org_path = teams.build_org_path(primary_team, teams_map, people_map) if primary_team else []
        manager = teams.resolve_manager(owner_id, people_map, teams_map, primary_team_id=team_id) if owner_id else None
        sub_teams = teams.build_sub_teams(owner_id, team_id, teams_map, people_map) if owner_id else []
        ctx_stub = {
            "owner": owner_row, "team": team_row, "orgPath": org_path,
            "manager": manager, "subTeams": sub_teams, "members": [],
        }
        return cast("dict[str, Any] | None", teams.build_owner_anchor(ctx_stub, people_map=people_map, teams_map=teams_map))
    except (OSError, ValueError):
        return None


def build_server_instructions(root: Path, base_instructions: str, *, max_anchor_chars: int = 1200) -> str:
    """Append compact strictly-shared owner context block to MCP SERVER_INSTRUCTIONS."""
    anchor = owner_anchor(root)
    if not anchor:
        return base_instructions
    block = cast("str", teams.format_owner_anchor_block(anchor, max_chars=max_anchor_chars))
    if not block:
        return base_instructions
    return f"{base_instructions}\n\n{block}"


def _person_brief(person: Mapping[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": person["id"], "name": person["name"], "path": person["path"],
        "placement": person.get("placement", "root"), "status": person.get("status", "active"),
    }
    for key in ("role", "focus", "contacts", "externalId"):
        if key in person and person[key] is not None:
            row[key] = person[key]
    return row


def _descendant_team_ids(root_team_id: str, children_map: Mapping[str, list[str]]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    stack = [root_team_id]
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        result.append(cur)
        for child_id in reversed(children_map.get(cur, ())):
            if child_id not in seen:
                stack.append(child_id)
    return result


def _children_index(
    teams_map: Mapping[str, dict[str, Any]],
    *,
    include_inactive: bool = False,
) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]]]:
    visible = {
        tid: unit for tid, unit in teams_map.items()
        if include_inactive or unit.get("status", "active") != "archived"
    }
    children: dict[str, list[str]] = {}
    for tid, unit in sorted(visible.items(), key=lambda kv: (kv[1]["name"].casefold(), kv[0])):
        pid = unit.get("parentId")
        if pid and pid in visible:
            children.setdefault(pid, []).append(tid)
    return visible, children


def _subtree_people_ids(
    team_id: str,
    visible_teams: Mapping[str, dict[str, Any]],
    children_map: Mapping[str, list[str]],
    visible_people: Mapping[str, dict[str, Any]],
) -> set[str]:
    ids: set[str] = set()
    for tid in _descendant_team_ids(team_id, children_map):
        unit = visible_teams.get(tid)
        if not unit:
            continue
        for pid in (*unit.get("leadIds", ()), *unit.get("memberIds", ())):
            if pid in visible_people:
                ids.add(pid)
    return ids


def org_tree(
    root: Path,
    *,
    root_id: str | None = None,
    depth: int = 3,
    include_members: bool = False,
    include_inactive: bool = False,
) -> dict[str, Any]:
    """Return compact hierarchical org tree from SQLite org_entities cache."""
    if type(depth) is not int or not 1 <= depth <= 12:
        raise ValueError("Укажите глубину дерева depth от 1 до 12.")
    if type(include_members) is not bool or type(include_inactive) is not bool:
        raise ValueError("Параметры include_members и include_inactive должны быть логическими.")
    people_map, teams_map = load_snapshot(root, use_cache=True)
    visible_teams, children_map = _children_index(teams_map, include_inactive=include_inactive)
    visible_people = {
        pid: p for pid, p in people_map.items()
        if include_inactive or p.get("status", "active") != "inactive"
    }

    if root_id is not None:
        if root_id not in teams_map:
            raise FileNotFoundError(f"Подразделение не найдено: {root_id}")
        if root_id not in visible_teams:
            visible_teams[root_id] = teams_map[root_id]
        root_ids = [root_id]
    else:
        root_ids = [
            tid for tid, unit in sorted(visible_teams.items(), key=lambda kv: (kv[1]["name"].casefold(), kv[0]))
            if not unit.get("parentId") or unit["parentId"] not in visible_teams
        ]

    def build_node(tid: str, level: int, ancestry: set[str]) -> dict[str, Any]:
        unit = visible_teams[tid]
        direct_members = [mid for mid in unit.get("memberIds", ()) if mid in visible_people]
        subtree_ids = _subtree_people_ids(tid, visible_teams, children_map, visible_people)
        child_ids = [cid for cid in children_map.get(tid, ()) if cid not in ancestry]
        node: dict[str, Any] = {
            "id": unit["id"], "name": unit["name"], "path": unit["path"],
            "status": unit.get("status", "active"),
            **({"groupKind": unit["groupKind"]} if unit.get("groupKind") else {}),
            **({"summary": unit["summary"]} if unit.get("summary") else {}),
            "leads": [teams.lead_brief(lid, people_map) for lid in unit.get("leadIds", ())],
            "memberCount": len(direct_members),
            "totalSubtreeCount": len(subtree_ids),
            "childCount": len(child_ids),
        }
        if include_members:
            node["members"] = [_person_brief(visible_people[mid]) for mid in direct_members]
        if level < depth:
            node["children"] = [build_node(cid, level + 1, ancestry | {cid}) for cid in child_ids]
        else:
            node["children"] = []
            if child_ids:
                node["truncatedChildren"] = True
        return node

    assigned_people: set[str] = set()
    for unit in visible_teams.values():
        for pid in (*unit.get("leadIds", ()), *unit.get("memberIds", ())):
            if pid in visible_people:
                assigned_people.add(pid)

    return {
        "roots": [build_node(rid, 1, {rid}) for rid in root_ids],
        "totalUnits": len(visible_teams),
        "totalPeople": len(visible_people),
        "unassignedCount": len(visible_people) - len(assigned_people),
    }


def _unit_child_summaries(
    parent_id: str,
    visible_teams: Mapping[str, dict[str, Any]],
    children_map: Mapping[str, list[str]],
    active_people: Mapping[str, dict[str, Any]],
    people_map: Mapping[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    child_list: list[dict[str, Any]] = []
    for cid in children_map.get(parent_id, ()):
        cu = visible_teams[cid]
        child_list.append({
            "id": cid, "name": cu["name"], "path": cu["path"],
            **({"groupKind": cu["groupKind"]} if cu.get("groupKind") else {}),
            "memberCount": sum(1 for m in cu.get("memberIds", ()) if m in active_people),
            "totalSubtreeCount": len(_subtree_people_ids(cid, visible_teams, children_map, active_people)),
            "leads": [teams.lead_brief(lid, people_map) for lid in cu.get("leadIds", ())],
        })
    return child_list


def _person_units_and_led_ids(
    entity_id: str,
    teams_map: Mapping[str, dict[str, Any]],
    people_map: Mapping[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], set[str]]:
    member_units: list[dict[str, Any]] = []
    led_unit_ids: set[str] = set()
    for tid, unit in sorted(
        teams_map.items(),
        key=lambda kv: (kv[1].get("status") == "archived", kv[1]["name"].casefold(), kv[0]),
    ):
        is_lead = entity_id in unit.get("leadIds", ())
        is_member = entity_id in unit.get("memberIds", ())
        if not is_lead and not is_member:
            continue
        if is_lead:
            led_unit_ids.add(tid)
        path_nodes = teams.build_org_path(tid, teams_map, people_map)
        member_units.append({
            "id": tid, "name": unit["name"], "path": unit["path"],
            **({"groupKind": unit["groupKind"]} if unit.get("groupKind") else {}),
            "status": unit.get("status", "active"), "isLead": is_lead, "isMember": is_member,
            "orgPath": [n["name"] for n in path_nodes],
        })
    return member_units, led_unit_ids


def _person_escalation_and_reports(
    entity_id: str,
    manager: dict[str, Any] | None,
    led_unit_ids: set[str],
    teams_map: Mapping[str, dict[str, Any]],
    children_map: Mapping[str, list[str]],
    active_people: Mapping[str, dict[str, Any]],
    people_map: Mapping[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    escalation: list[dict[str, Any]] = []
    seen = {entity_id}
    cur_mgr = manager
    while cur_mgr and cur_mgr.get("id") and cur_mgr["id"] not in seen:
        escalation.append(cur_mgr)
        seen.add(cur_mgr["id"])
        if cur_mgr.get("missing"):
            break
        cur_mgr = teams.resolve_manager(cur_mgr["id"], people_map, teams_map)

    candidate_reports: set[str] = set()
    for pid, p in active_people.items():
        if pid != entity_id and p.get("managerId") == entity_id:
            candidate_reports.add(pid)
    for tid in led_unit_ids:
        unit = teams_map[tid]
        for mid in unit.get("memberIds", ()):
            if mid != entity_id and mid in active_people:
                candidate_reports.add(mid)
        for cid in children_map.get(tid, ()):
            child = teams_map[cid]
            for lid in child.get("leadIds", ()):
                if lid != entity_id and lid in active_people:
                    candidate_reports.add(lid)
            if not child.get("leadIds"):
                for mid in child.get("memberIds", ()):
                    if mid != entity_id and mid in active_people:
                        candidate_reports.add(mid)
    direct_reports: list[dict[str, Any]] = []
    for cid in sorted(candidate_reports, key=lambda pid: (people_map[pid]["name"].casefold(), pid)):
        resolved_mgr = teams.resolve_manager(cid, people_map, teams_map)
        if resolved_mgr and resolved_mgr.get("id") == entity_id:
            direct_reports.append({**_person_brief(people_map[cid]), "via": resolved_mgr.get("via")})
    return escalation, direct_reports


def _org_chain_person(
    entity_id: str,
    people_map: Mapping[str, dict[str, Any]],
    teams_map: Mapping[str, dict[str, Any]],
    visible_teams: Mapping[str, dict[str, Any]],
    children_map: Mapping[str, list[str]],
    active_people: Mapping[str, dict[str, Any]],
    *,
    include_peers: bool,
) -> dict[str, Any]:
    person = people_map[entity_id]
    member_units, led_unit_ids = _person_units_and_led_ids(entity_id, teams_map, people_map)
    primary_unit_id = member_units[0]["id"] if member_units else None
    org_path = teams.build_org_path(primary_unit_id, teams_map, people_map) if primary_unit_id else []
    manager = cast("dict[str, Any] | None", teams.resolve_manager(entity_id, people_map, teams_map, primary_team_id=primary_unit_id))
    explicit_mgr: dict[str, Any] | None = None
    if person.get("managerId"):
        explicit_mgr = (
            _person_brief(people_map[person["managerId"]])
            if person["managerId"] in people_map
            else cast("dict[str, Any]", teams.missing_entity(person["managerId"]))
        )
    escalation, direct_reports = _person_escalation_and_reports(
        entity_id, manager, led_unit_ids, teams_map, children_map, active_people, people_map
    )
    led_units: list[dict[str, Any]] = []
    for tid in sorted(led_unit_ids, key=lambda u: (teams_map[u]["name"].casefold(), u)):
        unit = teams_map[tid]
        led_units.append({
            "id": tid, "name": unit["name"], "path": unit["path"],
            **({"groupKind": unit["groupKind"]} if unit.get("groupKind") else {}),
            "memberCount": sum(1 for m in unit.get("memberIds", ()) if m in active_people),
            "totalSubtreeCount": len(_subtree_people_ids(tid, visible_teams, children_map, active_people)) if tid in visible_teams else 0,
            "childUnits": _unit_child_summaries(tid, visible_teams, children_map, active_people, people_map),
        })
    result: dict[str, Any] = {
        "entityType": "person", "person": _person_brief(person), "manager": manager,
        "explicitManager": explicit_mgr, "units": member_units, "orgPath": org_path,
        "escalationChain": escalation, "directReports": direct_reports, "ledUnits": led_units,
    }
    if include_peers:
        peer_ids: set[str] = set()
        if primary_unit_id and primary_unit_id in teams_map:
            for mid in teams_map[primary_unit_id].get("memberIds", ()):
                if mid != entity_id and mid in active_people:
                    peer_ids.add(mid)
        result["peers"] = [
            _person_brief(active_people[pid])
            for pid in sorted(peer_ids, key=lambda x: (active_people[x]["name"].casefold(), x))
        ]
    return result


def _org_chain_team(
    entity_id: str,
    teams_map: Mapping[str, dict[str, Any]],
    people_map: Mapping[str, dict[str, Any]],
    visible_teams: Mapping[str, dict[str, Any]],
    children_map: Mapping[str, list[str]],
    active_people: Mapping[str, dict[str, Any]],
    *,
    include_peers: bool,
) -> dict[str, Any]:
    unit = teams_map[entity_id]
    org_path = teams.build_org_path(entity_id, teams_map, people_map)
    parent_id = unit.get("parentId")
    parent_info: dict[str, Any] | None = None
    if parent_id:
        if parent_id in teams_map:
            pu = teams_map[parent_id]
            parent_info = {
                "id": pu["id"], "name": pu["name"], "path": pu["path"],
                **({"groupKind": pu["groupKind"]} if pu.get("groupKind") else {}),
            }
        else:
            parent_info = cast("dict[str, Any]", teams.missing_entity(parent_id))
    child_units = _unit_child_summaries(entity_id, visible_teams, children_map, active_people, people_map)
    escalation: list[dict[str, Any]] = []
    seen_leads: set[str] = set()
    for node in reversed(org_path):
        for lead in node.get("leads", ()):
            if lead.get("id") and lead["id"] not in seen_leads:
                seen_leads.add(lead["id"])
                escalation.append({**lead, "viaTeamId": node["id"], "viaTeamName": node["name"]})
    team_summary: dict[str, Any] = {
        "id": unit["id"], "name": unit["name"], "path": unit["path"],
        "status": unit.get("status", "active"),
        **({"groupKind": unit["groupKind"]} if unit.get("groupKind") else {}),
        **({"summary": unit["summary"]} if unit.get("summary") else {}),
    }
    member_count = sum(1 for m in unit.get("memberIds", ()) if m in active_people)
    result: dict[str, Any] = {
        "entityType": "team", "team": team_summary, "parent": parent_info,
        "leads": [teams.lead_brief(lid, people_map) for lid in unit.get("leadIds", ())],
        "orgPath": org_path, "escalationChain": escalation, "childUnits": child_units,
        "memberCount": member_count,
        "totalSubtreeCount": (
            len(_subtree_people_ids(entity_id, visible_teams, children_map, active_people))
            if entity_id in visible_teams else member_count
        ),
    }
    if include_peers:
        result["peers"] = [
            {
                "id": tid, "name": sibling["name"], "path": sibling["path"],
                **({"groupKind": sibling["groupKind"]} if sibling.get("groupKind") else {}),
                "leads": [teams.lead_brief(lid, people_map) for lid in sibling.get("leadIds", ())],
            }
            for tid, sibling in sorted(visible_teams.items(), key=lambda kv: (kv[1]["name"].casefold(), kv[0]))
            if tid != entity_id and sibling.get("parentId") == parent_id
        ]
    return result


def org_chain(root: Path, entity_id: str, *, include_peers: bool = False) -> dict[str, Any]:
    """Return upward escalation chain and downward direct reports / sub-units for a person or unit."""
    if not isinstance(entity_id, str) or not entity_id.strip():
        raise ValueError("Укажите ID человека или подразделения.")
    if type(include_peers) is not bool:
        raise ValueError("Параметр include_peers должен быть логическим.")
    people_map, teams_map = load_snapshot(root, use_cache=True)
    visible_teams, children_map = _children_index(teams_map, include_inactive=False)
    active_people = {pid: p for pid, p in people_map.items() if p.get("status", "active") != "inactive"}

    if entity_id in people_map:
        return _org_chain_person(
            entity_id, people_map, teams_map, visible_teams, children_map, active_people, include_peers=include_peers
        )
    if entity_id in teams_map:
        return _org_chain_team(
            entity_id, teams_map, people_map, visible_teams, children_map, active_people, include_peers=include_peers
        )
    raise FileNotFoundError(f"Человек или подразделение не найдены: {entity_id}")


def list_people(
    root: Path,
    *,
    match: str = "",
    direction_id: str | None = None,
    team_id: str | None = None,
    subtree: bool = False,
    placement: str | None = None,
    status: str | None = "active",
    leads_only: bool = False,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """Fast filtered people directory backed by SQLite org_entities cache."""
    if not isinstance(match, str) or type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("Проверьте строку поиска, размер и начало страницы людей.")
    if placement is not None and placement not in (*people.PLACEMENTS, "all"):
        raise ValueError("Укажите placement: root, directory или all.")
    if status is not None and status not in (*storage.PERSON_STATUSES, "all"):
        raise ValueError("Укажите status: active, inactive или all.")
    if type(subtree) is not bool or type(leads_only) is not bool:
        raise ValueError("Параметры subtree и leads_only должны быть логическими.")

    resolved = Path(root).expanduser().resolve()
    direction_people: set[str] | None = None
    if direction_id is not None:
        storage.check_direction(resolved, "note", direction_id)
        direction_people = {
            fact["personId"]
            for fact in people.People(resolved).shared_facts([direction_id], skipped=lambda _: None)
        }

    people_map, teams_map = load_snapshot(resolved, use_cache=True)
    target_units: set[str] | None = None
    if team_id is not None:
        if team_id not in teams_map:
            raise FileNotFoundError(f"Группа не найдена: {team_id}")
        if subtree:
            _, all_children = _children_index(teams_map, include_inactive=True)
            target_units = set(_descendant_team_ids(team_id, all_children))
        else:
            target_units = {team_id}

    person_units: dict[str, list[tuple[str, dict[str, Any], bool]]] = {}
    for tid, unit in sorted(teams_map.items(), key=lambda kv: (kv[1]["name"].casefold(), kv[0])):
        lead_set = set(unit.get("leadIds", ()))
        mem_set = set(unit.get("memberIds", ()))
        for pid in lead_set | mem_set:
            person_units.setdefault(pid, []).append((tid, unit, pid in lead_set))

    term = normalize(match.strip())
    entries: list[dict[str, Any]] = []
    for pid, p in people_map.items():
        if status and status != "all" and p.get("status", "active") != status:
            continue
        if placement and placement != "all" and p.get("placement", "root") != placement:
            continue
        if direction_people is not None and pid not in direction_people:
            continue
        p_units = person_units.get(pid, ())
        if target_units is not None:
            matched_units = [entry for entry in p_units if entry[0] in target_units]
            if not matched_units:
                continue
            if leads_only and not any(is_lead for _, _, is_lead in matched_units):
                continue
        elif leads_only:
            if not any(is_lead and unit.get("status", "active") != "archived" for _, unit, is_lead in p_units):
                continue
        if term:
            searchable = [
                p["name"], *p.get("aliases", ()), p.get("role") or "", p.get("focus") or "",
                people.contacts_text(p.get("contacts")),
            ]
            for _, unit, _ in p_units:
                searchable.append(unit["name"])
                searchable.extend(unit.get("aliases", ()))
            if not any(term in normalize(text) for text in searchable if text):
                continue
        row = _person_brief(p)
        if p_units:
            row["units"] = [
                {"id": tid, "name": unit["name"], **({"isLead": True} if is_lead else {})}
                for tid, unit, is_lead in p_units
            ]
        entries.append(row)

    entries.sort(key=lambda entry: (entry["name"].casefold(), entry["id"]))
    return brief.page(entries, limit, offset)

"""Pure normalization, state initialization, entity matching, and invariant planning for org_sync."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import uuid

from ..core import storage
from ..core.text_utils import normalize
from . import people, teams
from .contracts import ExistingPersonState, ExistingTeamState


UNIT_PATH_SPLIT = "/"


def split_unit_path(raw: str) -> list[str]:
    if not isinstance(raw, str) or "\0" in raw:
        raise ValueError("Путь подразделения должен быть строкой.")
    parts = [part.strip() for part in raw.split(UNIT_PATH_SPLIT) if part.strip()]
    if not parts:
        raise ValueError("Укажите непустое название или путь подразделения.")
    for part in parts:
        if part.splitlines() != [part]:
            raise ValueError("Каждый сегмент пути подразделения должен быть одной строкой.")
    return parts


def canon_path(parts: list[str]) -> str:
    return " / ".join(parts)


def norm_key(text: str) -> str:
    return normalize(text.strip())


def deterministic_id(kind: str, seed: str, existing_ids: set[str]) -> str:
    candidate = str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/org-sync/{kind}/{seed}"))
    counter = 1
    while candidate in existing_ids:
        counter += 1
        candidate = str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/org-sync/{kind}/{seed}#{counter}"))
    return candidate


def unique_card_path(root: Path, folder: str, title: str, identifier: str, reserved_paths: set[str]) -> Path:
    stem = storage.safe_filename(title)
    rel = f"{folder}/{stem}.md"
    path = storage.inside_vault(root, rel)
    if rel in reserved_paths or path.exists():
        rel = f"{folder}/{stem} ({identifier}).md"
        path = storage.inside_vault(root, rel)
    reserved_paths.add(rel)
    return path


def ambiguous_candidate(obj: dict[str, Any], *, include_role: bool = False) -> dict[str, Any]:
    cand: dict[str, Any] = {"id": obj["id"], "name": obj["name"], "path": obj["rel"]}
    if include_role and obj.get("role"):
        cand["role"] = obj["role"]
    return cand


def record_ambiguity(
    state: OrgSyncState,
    kind: str,
    ref: str,
    reason: str,
    *,
    candidates: list[str] | None = None,
    pool: dict[str, dict[str, Any]] | None = None,
    include_role: bool = False,
    external_id: str | None = None,
) -> None:
    entry: dict[str, Any] = {"kind": kind, "ref": ref}
    if external_id is not None:
        entry["externalId"] = external_id
    entry["reason"] = reason
    if candidates is not None and pool is not None:
        entry["candidates"] = [ambiguous_candidate(pool[c], include_role=include_role) for c in candidates]
    state.ambiguous.append(entry)


def existing_unit_path(tid: str, existing_teams: dict[str, ExistingTeamState]) -> str:
    parts: list[str] = []
    seen: set[str] = set()
    cur: str | None = tid
    while cur and cur not in seen and cur in existing_teams:
        seen.add(cur)
        parts.append(str(existing_teams[cur]["name"]))
        parent = existing_teams[cur]["parentId"]
        cur = str(parent) if isinstance(parent, str) else None
    parts.reverse()
    return norm_key(canon_path(parts))


@dataclass
class OrgSyncState:
    root: Path
    all_ids: set[str]
    reserved_paths: set[str]
    existing_people: dict[str, ExistingPersonState]
    existing_teams: dict[str, ExistingTeamState]
    planned_units: dict[str, dict[str, Any]]
    planned_people: dict[str, dict[str, Any]]
    planned_unit_by_path: dict[str, str]
    planned_unit_by_ext: dict[str, list[str]]
    planned_unit_by_name: dict[str, list[str]]
    planned_unit_by_parent_name: dict[tuple[str | None, str], list[str]]
    planned_person_by_ext: dict[str, list[str]]
    planned_person_by_name: dict[str, list[str]]
    synced_unit_ids: set[str] = field(default_factory=set)
    synced_person_ids: set[str] = field(default_factory=set)
    ambiguous: list[dict[str, Any]] = field(default_factory=list)
    cycles: list[dict[str, Any]] = field(default_factory=list)
    mark_inactive: list[dict[str, Any]] = field(default_factory=list)
    move_memberships: list[dict[str, Any]] = field(default_factory=list)


def init_sync_state(
    root: Path,
    existing_people: dict[str, ExistingPersonState],
    existing_teams: dict[str, ExistingTeamState],
    reserved_paths: set[str],
) -> OrgSyncState:
    all_ids = set(existing_people) | set(existing_teams)

    planned_unit_by_ext: dict[str, list[str]] = {}
    planned_unit_by_name: dict[str, list[str]] = {}
    planned_unit_by_parent_name: dict[tuple[str | None, str], list[str]] = {}
    for tid, t in existing_teams.items():
        if t["externalId"]:
            planned_unit_by_ext.setdefault(str(t["externalId"]), []).append(tid)
        for label in (t["name"], *t["aliases"]):
            nk = norm_key(str(label))
            if nk:
                planned_unit_by_name.setdefault(nk, []).append(tid)
        parent = t["parentId"]
        parent_key = str(parent) if isinstance(parent, str) else None
        planned_unit_by_parent_name.setdefault((parent_key, norm_key(str(t["name"]))), []).append(tid)

    planned_person_by_ext: dict[str, list[str]] = {}
    planned_person_by_name: dict[str, list[str]] = {}
    for pid, p in existing_people.items():
        if p["externalId"]:
            planned_person_by_ext.setdefault(str(p["externalId"]), []).append(pid)
        for label in (p["name"], *p["aliases"]):
            nk = norm_key(str(label))
            if nk:
                planned_person_by_name.setdefault(nk, []).append(pid)

    planned_units: dict[str, dict[str, Any]] = {
        tid: {
            "id": tid,
            "existing": True,
            "name": t["name"],
            "path": t["path"],
            "rel": t["rel"],
            "aliases": list(t["aliases"]),
            "groupKind": t["groupKind"],
            "summary": t["summary"],
            "status": t["status"],
            "externalId": t["externalId"],
            "parentId": t["parentId"],
            "leadIds": list(t["leadIds"]),
            "memberIds": list(t["memberIds"]),
        }
        for tid, t in existing_teams.items()
    }
    planned_people: dict[str, dict[str, Any]] = {
        pid: {
            "id": pid,
            "existing": True,
            "name": p["name"],
            "path": p["path"],
            "rel": p["rel"],
            "placement": p["placement"],
            "aliases": list(p["aliases"]),
            "role": p["role"],
            "focus": p["focus"],
            "contacts": p["contacts"],
            "status": p["status"],
            "externalId": p["externalId"],
            "managerId": p["managerId"],
        }
        for pid, p in existing_people.items()
    }

    planned_unit_by_path: dict[str, str] = {}
    for tid in existing_teams:
        pk = existing_unit_path(tid, existing_teams)
        if pk and pk not in planned_unit_by_path:
            planned_unit_by_path[pk] = tid

    return OrgSyncState(
        root=root,
        all_ids=all_ids,
        reserved_paths=reserved_paths,
        existing_people=existing_people,
        existing_teams=existing_teams,
        planned_units=planned_units,
        planned_people=planned_people,
        planned_unit_by_path=planned_unit_by_path,
        planned_unit_by_ext=planned_unit_by_ext,
        planned_unit_by_name=planned_unit_by_name,
        planned_unit_by_parent_name=planned_unit_by_parent_name,
        planned_person_by_ext=planned_person_by_ext,
        planned_person_by_name=planned_person_by_name,
    )


def register_new_unit(
    state: OrgSyncState,
    name: str,
    parent_id: str | None,
    *,
    external_id: str | None = None,
    group_kind: str | None = None,
    summary: str | None = None,
    aliases: list[str] | None = None,
    status: str | None = None,
    path_key: str | None = None,
) -> str:
    fallback_key = f"{parent_id or ''}::{norm_key(name)}"
    seed = f"ext:{external_id}" if external_id else f"path:{path_key or fallback_key}"
    uid = deterministic_id("team", seed, state.all_ids)
    state.all_ids.add(uid)
    u_path = unique_card_path(state.root, teams.TEAM_KINDS["team"], name, uid, state.reserved_paths)
    u_rel = u_path.relative_to(state.root).as_posix()
    alias_list = list(aliases or ())
    unit_obj: dict[str, Any] = {
        "id": uid,
        "existing": False,
        "name": name,
        "path": u_path,
        "rel": u_rel,
        "aliases": alias_list,
        "groupKind": group_kind,
        "summary": summary,
        "status": status or "active",
        "externalId": external_id,
        "parentId": parent_id,
        "leadIds": [],
        "memberIds": [],
    }
    state.planned_units[uid] = unit_obj
    if external_id:
        state.planned_unit_by_ext.setdefault(external_id, []).append(uid)
    for lbl in (name, *alias_list):
        nk = norm_key(lbl)
        if nk:
            state.planned_unit_by_name.setdefault(nk, []).append(uid)
    state.planned_unit_by_parent_name.setdefault((parent_id, norm_key(name)), []).append(uid)
    if path_key:
        state.planned_unit_by_path[path_key] = uid
    state.synced_unit_ids.add(uid)
    return uid


def ensure_unit_path_chain(state: OrgSyncState, parts: list[str]) -> str | None:
    parent_id: str | None = None
    prefix: list[str] = []
    for seg in parts:
        prefix.append(seg)
        pk = norm_key(canon_path(prefix))
        if pk in state.planned_unit_by_path:
            parent_id = state.planned_unit_by_path[pk]
            state.synced_unit_ids.add(parent_id)
            continue
        cands = state.planned_unit_by_parent_name.get((parent_id, norm_key(seg)), [])
        if len(cands) == 1:
            parent_id = cands[0]
            state.planned_unit_by_path[pk] = parent_id
            state.synced_unit_ids.add(parent_id)
            continue
        if len(cands) > 1:
            record_ambiguity(state, "unit", canon_path(prefix), "multiple_units_same_parent", candidates=cands, pool=state.planned_units)
            return None
        parent_id = register_new_unit(state, seg, parent_id, path_key=pk)
    return parent_id


def resolve_unit_ref(state: OrgSyncState, ref: str, *, auto_create_path: bool = False) -> str | None:
    if ref in state.planned_units:
        return ref
    ext_hits = state.planned_unit_by_ext.get(ref, [])
    if len(ext_hits) == 1:
        return ext_hits[0]
    if len(ext_hits) > 1:
        record_ambiguity(state, "unit", ref, "duplicate_external_id", candidates=ext_hits, pool=state.planned_units)
        return None
    if UNIT_PATH_SPLIT in ref:
        parts = split_unit_path(ref)
        pk = norm_key(canon_path(parts))
        if pk in state.planned_unit_by_path:
            return state.planned_unit_by_path[pk]
        if auto_create_path:
            return ensure_unit_path_chain(state, parts)
    nk = norm_key(ref)
    if nk in state.planned_unit_by_path:
        return state.planned_unit_by_path[nk]
    name_hits = list(dict.fromkeys(state.planned_unit_by_name.get(nk, [])))
    if len(name_hits) == 1:
        return name_hits[0]
    if len(name_hits) > 1:
        record_ambiguity(state, "unit", ref, "ambiguous_unit_name", candidates=name_hits, pool=state.planned_units)
        return None
    if auto_create_path:
        return ensure_unit_path_chain(state, [ref])
    return None


def plan_units(state: OrgSyncState, unit_specs: list[dict[str, Any]]) -> None:
    deferred_unit_parents: list[tuple[str, str]] = []
    for spec in unit_specs:
        uid: str | None = None
        parent_id: str | None = None
        path_key: str | None = None
        if spec["unit_path_parts"]:
            parts: list[str] = spec["unit_path_parts"]
            if len(parts) > 1:
                parent_id = ensure_unit_path_chain(state, parts[:-1])
                if parent_id is None:
                    continue
            path_key = norm_key(canon_path(parts))
        if spec["id"] and spec["id"] in state.planned_units:
            uid = str(spec["id"])
        elif spec["external_id"]:
            ext_hits = state.planned_unit_by_ext.get(spec["external_id"], [])
            if len(ext_hits) == 1:
                uid = ext_hits[0]
            elif len(ext_hits) > 1:
                record_ambiguity(state, "unit", spec["name"], "duplicate_external_id", candidates=ext_hits, pool=state.planned_units, external_id=spec["external_id"])
                continue
        if uid is None and path_key and path_key in state.planned_unit_by_path:
            uid = state.planned_unit_by_path[path_key]
        if uid is None and parent_id is not None:
            pn_hits = state.planned_unit_by_parent_name.get((parent_id, norm_key(spec["name"])), [])
            if len(pn_hits) == 1:
                uid = pn_hits[0]
            elif len(pn_hits) > 1:
                record_ambiguity(state, "unit", spec["name"], "ambiguous_unit_name", candidates=pn_hits, pool=state.planned_units)
                continue
        if uid is None and not spec["unit_path_parts"]:
            name_hits = list(dict.fromkeys(state.planned_unit_by_name.get(norm_key(spec["name"]), [])))
            if len(name_hits) == 1:
                uid = name_hits[0]
            elif len(name_hits) > 1:
                record_ambiguity(state, "unit", spec["name"], "ambiguous_unit_name", candidates=name_hits, pool=state.planned_units)
                continue

        if uid is None:
            uid = register_new_unit(
                state,
                spec["name"],
                parent_id,
                external_id=spec["external_id"],
                group_kind=spec.get("group_kind"),
                summary=spec.get("summary"),
                aliases=spec.get("aliases"),
                status=spec.get("status"),
                path_key=path_key,
            )
        else:
            state.synced_unit_ids.add(uid)
            u = state.planned_units[uid]
            if path_key:
                state.planned_unit_by_path[path_key] = uid
            if parent_id is not None:
                u["parentId"] = parent_id
            if spec["name"] != u["name"]:
                u["name"] = spec["name"]
            if "group_kind" in spec:
                u["groupKind"] = spec["group_kind"]
            if "summary" in spec:
                u["summary"] = spec["summary"]
            if "status" in spec and spec["status"] is not None:
                u["status"] = spec["status"]
            if "aliases" in spec:
                u["aliases"] = spec["aliases"]
            if spec["external_id"] is not None:
                u["externalId"] = spec["external_id"]
                if uid not in state.planned_unit_by_ext.get(spec["external_id"], []):
                    state.planned_unit_by_ext.setdefault(spec["external_id"], []).append(uid)

        if spec["parent_ref"] is not None and not spec["unit_path_parts"]:
            deferred_unit_parents.append((uid, str(spec["parent_ref"])))

    for uid, pref in deferred_unit_parents:
        resolved_pid = resolve_unit_ref(state, pref, auto_create_path=True)
        if resolved_pid is None:
            state.ambiguous.append({
                "kind": "unit",
                "ref": pref,
                "forUnit": state.planned_units[uid]["name"],
                "reason": "parent_not_found",
            })
            continue
        state.planned_units[uid]["parentId"] = resolved_pid


def resolve_person_ref(state: OrgSyncState, ref: str) -> str | None:
    if ref in state.planned_people:
        return ref
    ext_hits = state.planned_person_by_ext.get(ref, [])
    if len(ext_hits) == 1:
        return ext_hits[0]
    if len(ext_hits) > 1:
        state.ambiguous.append({"kind": "person", "ref": ref, "reason": "duplicate_external_id"})
        return None
    name_hits = list(dict.fromkeys(state.planned_person_by_name.get(norm_key(ref), [])))
    if len(name_hits) == 1:
        return name_hits[0]
    if len(name_hits) > 1:
        record_ambiguity(state, "person", ref, "ambiguous_manager", candidates=name_hits, pool=state.planned_people)
        return None
    return None


def plan_people(state: OrgSyncState, person_specs: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    resolved_person_specs: list[tuple[str, dict[str, Any]]] = []
    for spec in person_specs:
        pid: str | None = None
        if spec["id"] and spec["id"] in state.planned_people:
            pid = str(spec["id"])
        elif spec["external_id"]:
            ext_hits = state.planned_person_by_ext.get(spec["external_id"], [])
            if len(ext_hits) == 1:
                pid = ext_hits[0]
            elif len(ext_hits) > 1:
                record_ambiguity(state, "person", spec["name"], "duplicate_external_id", candidates=ext_hits, pool=state.planned_people, external_id=spec["external_id"])
                continue
        if pid is None:
            keys = [norm_key(lbl) for lbl in (spec["name"], *spec.get("aliases", ())) if norm_key(lbl)]
            matched_set: list[str] = []
            for k in keys:
                for cid in state.planned_person_by_name.get(k, ()):
                    if cid not in matched_set:
                        matched_set.append(cid)
            if len(matched_set) == 1:
                pid = matched_set[0]
            elif len(matched_set) > 1:
                record_ambiguity(state, "person", spec["name"], "namesake_ambiguous", candidates=matched_set, pool=state.planned_people, include_role=True)
                continue

        if pid is None:
            seed = f"ext:{spec['external_id']}" if spec["external_id"] else f"name:{norm_key(spec['name'])}"
            pid = deterministic_id("person", seed, state.all_ids)
            state.all_ids.add(pid)
            folder = people.DIRECTORY_FOLDER if spec["placement"] == "directory" else "People"
            p_path = unique_card_path(state.root, folder, spec["name"], pid, state.reserved_paths)
            p_rel = p_path.relative_to(state.root).as_posix()
            aliases = list(spec.get("aliases") or ())
            p_obj: dict[str, Any] = {
                "id": pid,
                "existing": False,
                "name": spec["name"],
                "path": p_path,
                "rel": p_rel,
                "placement": spec["placement"],
                "aliases": aliases,
                "role": spec.get("role"),
                "focus": spec.get("focus"),
                "contacts": spec.get("contacts"),
                "status": spec.get("status") or "active",
                "externalId": spec["external_id"],
                "managerId": None,
            }
            state.planned_people[pid] = p_obj
            if spec["external_id"]:
                state.planned_person_by_ext.setdefault(spec["external_id"], []).append(pid)
            for lbl in (spec["name"], *aliases):
                nk = norm_key(lbl)
                if nk:
                    state.planned_person_by_name.setdefault(nk, []).append(pid)
        else:
            p_obj = state.planned_people[pid]
            if "aliases" in spec:
                p_obj["aliases"] = spec["aliases"]
            if "role" in spec:
                p_obj["role"] = spec["role"]
            if "focus" in spec:
                p_obj["focus"] = spec["focus"]
            if "contacts" in spec:
                p_obj["contacts"] = spec["contacts"]
            if "status" in spec and spec["status"] is not None:
                p_obj["status"] = spec["status"]
            if spec["external_id"] is not None:
                p_obj["externalId"] = spec["external_id"]
                if pid not in state.planned_person_by_ext.get(spec["external_id"], []):
                    state.planned_person_by_ext.setdefault(spec["external_id"], []).append(pid)

        state.synced_person_ids.add(pid)
        resolved_person_specs.append((pid, spec))
    return resolved_person_specs


def apply_person_relations(
    state: OrgSyncState,
    resolved_person_specs: list[tuple[str, dict[str, Any]]],
    mode: str,
) -> None:
    for pid, spec in resolved_person_specs:
        p_obj = state.planned_people[pid]
        if "manager" in spec:
            if spec["manager"] is None:
                p_obj["managerId"] = None
            else:
                mgr_id = resolve_person_ref(state, str(spec["manager"]))
                if mgr_id is None:
                    state.ambiguous.append({
                        "kind": "manager",
                        "ref": spec["manager"],
                        "forPerson": p_obj["name"],
                        "reason": "manager_not_found",
                    })
                elif mgr_id == pid:
                    state.cycles.append({
                        "kind": "manager",
                        "id": pid,
                        "name": p_obj["name"],
                        "reason": "self_manager",
                    })
                else:
                    p_obj["managerId"] = mgr_id

        if "units" in spec:
            target_uids: list[str] = []
            for uref in spec["units"]:
                uid = resolve_unit_ref(state, uref, auto_create_path=True)
                if uid is not None and uid not in target_uids:
                    target_uids.append(uid)
                    state.synced_unit_ids.add(uid)
            scope_to_clean = set(state.planned_units.keys()) if (mode == "full" or spec["replace_units"]) else state.synced_unit_ids
            for tid in scope_to_clean:
                u = state.planned_units[tid]
                if tid in target_uids:
                    if pid not in u["memberIds"]:
                        u["memberIds"].append(pid)
                elif pid in u["memberIds"]:
                    u["memberIds"] = [m for m in u["memberIds"] if m != pid]

        if "lead_of" in spec:
            target_lead_uids: list[str] = []
            for uref in spec["lead_of"]:
                uid = resolve_unit_ref(state, uref, auto_create_path=True)
                if uid is not None and uid not in target_lead_uids:
                    target_lead_uids.append(uid)
                    state.synced_unit_ids.add(uid)
            scope_to_clean = set(state.planned_units.keys()) if mode == "full" else state.synced_unit_ids
            for tid in scope_to_clean:
                u = state.planned_units[tid]
                if tid in target_lead_uids:
                    if pid not in u["leadIds"]:
                        u["leadIds"].append(pid)
                elif pid in u["leadIds"]:
                    u["leadIds"] = [lead for lead in u["leadIds"] if lead != pid]


def finalize_sync_invariants(state: OrgSyncState, mode: str) -> None:
    if mode == "full":
        for pid, p_obj in state.planned_people.items():
            if p_obj["existing"] and pid not in state.synced_person_ids and p_obj["status"] != "inactive":
                p_obj["status"] = "inactive"
                state.mark_inactive.append({"id": pid, "name": p_obj["name"], "path": p_obj["rel"]})

    planned_parent_map: dict[str, str | None] = {tid: u["parentId"] for tid, u in state.planned_units.items()}
    for tid, u in state.planned_units.items():
        if u["parentId"] is not None:
            try:
                teams.check_parent_cycle(planned_parent_map, tid, u["parentId"])
            except ValueError:
                state.cycles.append({
                    "kind": "unit_parent",
                    "id": tid,
                    "name": u["name"],
                    "parentId": u["parentId"],
                })

    before_member_units: dict[str, set[str]] = {}
    for tid, t in state.existing_teams.items():
        for mid in t["memberIds"]:
            before_member_units.setdefault(str(mid), set()).add(tid)

    after_member_units: dict[str, set[str]] = {}
    for tid, u in state.planned_units.items():
        for mid in u["memberIds"]:
            after_member_units.setdefault(str(mid), set()).add(tid)

    for pid in sorted(state.synced_person_ids, key=lambda x: (str(state.planned_people[x]["name"]).casefold(), x)):
        prev_set = before_member_units.get(pid, set())
        next_set = after_member_units.get(pid, set())
        if prev_set != next_set:
            removed = sorted(prev_set - next_set)
            added = sorted(next_set - prev_set)
            state.move_memberships.append({
                "personId": pid,
                "name": state.planned_people[pid]["name"],
                "path": state.planned_people[pid]["rel"],
                "removedUnits": [{"id": tid, "name": state.planned_units[tid]["name"]} for tid in removed if tid in state.planned_units],
                "addedUnits": [{"id": tid, "name": state.planned_units[tid]["name"]} for tid in added if tid in state.planned_units],
            })


def plan_org_sync(
    root: Path,
    existing_people: dict[str, ExistingPersonState],
    existing_teams: dict[str, ExistingTeamState],
    reserved_paths: set[str],
    unit_specs: list[dict[str, Any]],
    person_specs: list[dict[str, Any]],
    mode: str,
) -> OrgSyncState:
    state = init_sync_state(root, existing_people, existing_teams, reserved_paths)
    plan_units(state, unit_specs)
    resolved_person_specs = plan_people(state, person_specs)
    apply_person_relations(state, resolved_person_specs, mode)
    finalize_sync_invariants(state, mode)
    return state

"""Transactional byte/diff preparation, planHash computation, and publishing for org_sync."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any

from ..core import link_sections, plan_transaction, state_store, storage
from . import people, teams
from .org_sync_plan import OrgSyncState


def person_link(state: OrgSyncState, pid: str, from_dir: Path) -> str:
    p = state.planned_people[pid]
    return storage.markdown_link(p["name"], p["path"], from_dir)


def unit_link(state: OrgSyncState, tid: str, from_dir: Path) -> str:
    u = state.planned_units[tid]
    return storage.markdown_link(u["name"], u["path"], from_dir)


def prepare_create_person_tx(
    state: OrgSyncState,
    pid: str,
    p_obj: dict[str, Any],
    tx_ops: list[tuple[Any, ...]],
    create_people_diff: list[dict[str, Any]],
) -> None:
    fields: dict[str, Any] = {"type": "person", "schema_version": 1, "id": pid, "title": p_obj["name"]}
    if p_obj["aliases"]:
        fields["aliases"] = p_obj["aliases"]
    if p_obj["role"] is not None:
        fields["role"] = p_obj["role"]
    if p_obj["focus"] is not None:
        fields["focus"] = p_obj["focus"]
    if p_obj["contacts"] is not None:
        fields["contacts"] = p_obj["contacts"]
    if p_obj["status"] != "active":
        fields["status"] = p_obj["status"]
    if p_obj["externalId"] is not None:
        fields["external_id"] = p_obj["externalId"]
    header = "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in fields.items())
    body = "# " + storage.markdown_label(p_obj["name"]) + "\n"
    if p_obj["managerId"] and p_obj["managerId"] in state.planned_people:
        body += f"\n{people.MANAGER_HEADING}\n\n- {person_link(state, p_obj['managerId'], p_obj['path'].parent)}\n"
    after = ("---\n" + header + "---\n" + body).encode("utf-8")
    storage.parse_record(p_obj["path"], after, kinds={"person"})
    tx_ops.append((p_obj["path"], None, after))
    if p_obj["managerId"] and p_obj["managerId"] in state.planned_people:
        mgr = state.planned_people[p_obj["managerId"]]
        s_path, s_before, s_after = state_store.prepare_domains(
            state.root, "person", pid, {"manager": {"id": mgr["id"], "path": mgr["rel"]}}
        )
        if s_after != s_before:
            tx_ops.append((s_path, s_before, s_after, p_obj["path"]))
    create_people_diff.append({
        "id": pid,
        "name": p_obj["name"],
        "path": p_obj["rel"],
        "placement": p_obj["placement"],
        **({"role": p_obj["role"]} if p_obj.get("role") else {}),
    })


def prepare_update_person_tx(
    state: OrgSyncState,
    pid: str,
    p_obj: dict[str, Any],
    tx_ops: list[tuple[Any, ...]],
    update_people_diff: list[dict[str, Any]],
) -> None:
    orig = state.existing_people[pid]
    header_patch: dict[str, Any] = {}
    changed_fields: list[str] = []
    if p_obj["aliases"] != orig["aliases"]:
        header_patch["aliases"] = p_obj["aliases"]
        changed_fields.append("aliases")
    if p_obj["role"] != orig["role"]:
        header_patch["role"] = p_obj["role"]
        changed_fields.append("role")
    if p_obj["focus"] != orig["focus"]:
        header_patch["focus"] = p_obj["focus"]
        changed_fields.append("focus")
    if p_obj["contacts"] != orig["contacts"]:
        header_patch["contacts"] = p_obj["contacts"]
        changed_fields.append("contacts")
    if p_obj["status"] != orig["status"]:
        header_patch["status"] = p_obj["status"]
        changed_fields.append("status")
    if p_obj["externalId"] != orig["externalId"]:
        header_patch["external_id"] = p_obj["externalId"]
        changed_fields.append("external_id")
    mgr_changed = p_obj["managerId"] != orig["managerId"]
    if mgr_changed:
        changed_fields.append("manager")
    if not changed_fields:
        return

    new_header = storage.patch_header(orig["header"], orig["record"], header_patch)
    newline = storage.header_newline(orig["header"])
    body_lines: list[str] = orig["record"]["body"].splitlines(keepends=True)
    state_updates: dict[str, Any] = {}
    if mgr_changed:
        if p_obj["managerId"] and p_obj["managerId"] in state.planned_people:
            mgr = state.planned_people[p_obj["managerId"]]
            link_sections.replace_section_content(
                body_lines,
                people.MANAGER_HEADING,
                ["- " + person_link(state, mgr["id"], orig["path"].parent)],
                newline,
                before_headings=(people.SHARED_HEADING, people.PERSONAL_HEADING),
            )
            state_updates["manager"] = {"id": mgr["id"], "path": mgr["rel"]}
        else:
            link_sections.replace_section_content(body_lines, people.MANAGER_HEADING, None, newline)
            state_updates["manager"] = None
    after = new_header + "".join(body_lines).encode("utf-8")
    storage.parse_record(orig["path"], after, kinds={"person"})
    if after != orig["raw"]:
        tx_ops.append((orig["path"], orig["raw"], after))
    if state_updates:
        s_path, s_before, s_after = state_store.prepare_domains(state.root, "person", pid, state_updates)
        if s_after != s_before:
            tx_ops.append((s_path, s_before, s_after, orig["path"] if after != orig["raw"] else None))
    update_people_diff.append({
        "id": pid,
        "name": p_obj["name"],
        "path": orig["rel"],
        "fields": changed_fields,
    })


def prepare_create_unit_tx(
    state: OrgSyncState,
    tid: str,
    u_obj: dict[str, Any],
    mode: str,
    stamp: str,
    source_note: str,
    tx_ops: list[tuple[Any, ...]],
    create_units_diff: list[dict[str, Any]],
) -> None:
    fields: dict[str, Any] = {"type": "team", "schema_version": 1, "id": tid, "title": u_obj["name"]}
    if u_obj["aliases"]:
        fields["aliases"] = u_obj["aliases"]
    if u_obj["groupKind"] is not None:
        fields["group_kind"] = u_obj["groupKind"]
    if u_obj["status"] != "active":
        fields["status"] = u_obj["status"]
    if u_obj["externalId"] is not None:
        fields["external_id"] = u_obj["externalId"]
    header = "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in fields.items())
    parts = ["# " + storage.markdown_label(u_obj["name"])]
    if u_obj["summary"]:
        parts.append(f"{teams.SUMMARY_HEADING}\n\n{u_obj['summary']}")
    if u_obj["parentId"] and u_obj["parentId"] in state.planned_units:
        parts.append(f"{teams.PARENT_HEADING}\n\n- {unit_link(state, u_obj['parentId'], u_obj['path'].parent)}")
    if u_obj["leadIds"]:
        l_lines = "\n".join(
            "- " + person_link(state, lid, u_obj["path"].parent)
            for lid in u_obj["leadIds"]
            if lid in state.planned_people
        )
        if l_lines:
            parts.append(f"{teams.LEADS_HEADING}\n\n{l_lines}")
    m_lines = "\n".join(
        "- " + person_link(state, mid, u_obj["path"].parent)
        for mid in u_obj["memberIds"]
        if mid in state.planned_people
    )
    parts.append(f"{teams.ROSTER_HEADING}\n\n{m_lines}" if m_lines else teams.ROSTER_HEADING)
    body = "\n\n".join(parts) + "\n"
    after = ("---\n" + header + "---\n" + body).encode("utf-8")
    storage.parse_record(u_obj["path"], after, kinds=teams.TEAM_KINDS)
    tx_ops.append((u_obj["path"], None, after))
    st_payload: dict[str, Any] = {
        "parent": (
            {"id": u_obj["parentId"], "path": state.planned_units[u_obj["parentId"]]["rel"]}
            if u_obj["parentId"] and u_obj["parentId"] in state.planned_units
            else None
        ),
        "leads": [{"id": lid, "path": state.planned_people[lid]["rel"]} for lid in u_obj["leadIds"] if lid in state.planned_people],
        "members": [{"id": mid, "path": state.planned_people[mid]["rel"]} for mid in u_obj["memberIds"] if mid in state.planned_people],
        "summary": u_obj["summary"],
        "groupKind": u_obj["groupKind"],
        "status": u_obj["status"],
        "externalId": u_obj["externalId"],
        "history": [{"updated": stamp, "message": f"Создано через org_sync ({mode}){source_note}"}],
    }
    s_path, s_before, s_after = state_store.prepare_domains(state.root, "team", tid, st_payload)
    if s_after != s_before:
        tx_ops.append((s_path, s_before, s_after, u_obj["path"]))
    create_units_diff.append({
        "id": tid,
        "name": u_obj["name"],
        "path": u_obj["rel"],
        **({"groupKind": u_obj["groupKind"]} if u_obj.get("groupKind") else {}),
        **({"parentId": u_obj["parentId"]} if u_obj.get("parentId") else {}),
    })


def prepare_update_unit_tx(
    state: OrgSyncState,
    tid: str,
    u_obj: dict[str, Any],
    mode: str,
    stamp: str,
    source_note: str,
    tx_ops: list[tuple[Any, ...]],
    update_units_diff: list[dict[str, Any]],
) -> None:
    orig = state.existing_teams[tid]
    header_patch: dict[str, Any] = {}
    changed_fields: list[str] = []
    if u_obj["name"] != orig["name"]:
        header_patch["title"] = u_obj["name"]
        changed_fields.append("name")
    if u_obj["aliases"] != orig["aliases"]:
        header_patch["aliases"] = u_obj["aliases"]
        changed_fields.append("aliases")
    if u_obj["groupKind"] != orig["groupKind"]:
        header_patch["group_kind"] = u_obj["groupKind"]
        changed_fields.append("group_kind")
    if u_obj["status"] != orig["status"]:
        header_patch["status"] = u_obj["status"]
        changed_fields.append("status")
    if u_obj["externalId"] != orig["externalId"]:
        header_patch["external_id"] = u_obj["externalId"]
        changed_fields.append("external_id")
    if u_obj["summary"] != orig["summary"]:
        changed_fields.append("summary")
    if u_obj["parentId"] != orig["parentId"]:
        changed_fields.append("parent")
    if u_obj["leadIds"] != orig["leadIds"]:
        changed_fields.append("leads")
    if u_obj["memberIds"] != orig["memberIds"]:
        changed_fields.append("members")
    if not changed_fields:
        return

    new_header = storage.patch_header(orig["header"], orig["record"], header_patch)
    newline = storage.header_newline(orig["header"])
    body_lines: list[str] = orig["record"]["body"].splitlines(keepends=True)
    if "name" in changed_fields:
        old_h1 = "# " + storage.markdown_label(orig["name"])
        if body_lines and body_lines[0].rstrip("\r\n") == old_h1:
            body_lines[0] = "# " + storage.markdown_label(u_obj["name"]) + body_lines[0][len(old_h1):]
    if "summary" in changed_fields:
        link_sections.replace_section_content(
            body_lines,
            teams.SUMMARY_HEADING,
            u_obj["summary"].splitlines() if u_obj["summary"] else None,
            newline,
            before_headings=(teams.PARENT_HEADING, teams.LEADS_HEADING, teams.ROSTER_HEADING),
        )
    if "parent" in changed_fields:
        p_lines = (
            ["- " + unit_link(state, u_obj["parentId"], orig["path"].parent)]
            if u_obj["parentId"] and u_obj["parentId"] in state.planned_units
            else None
        )
        link_sections.replace_section_content(
            body_lines,
            teams.PARENT_HEADING,
            p_lines,
            newline,
            before_headings=(teams.LEADS_HEADING, teams.ROSTER_HEADING),
        )
    if "leads" in changed_fields:
        lead_lines = [
            "- " + person_link(state, lid, orig["path"].parent)
            for lid in u_obj["leadIds"]
            if lid in state.planned_people
        ]
        link_sections.replace_section_content(
            body_lines,
            teams.LEADS_HEADING,
            lead_lines or None,
            newline,
            before_headings=(teams.ROSTER_HEADING,),
        )
    if "members" in changed_fields:
        is_legacy = (
            teams.ROSTER_MARKERS[0] in orig["record"]["body"]
            or teams.ROSTER_MARKERS[1] in orig["record"]["body"]
            or "<!-- person-id:" in orig["record"]["body"]
        )
        if is_legacy:
            teams.strip_legacy_team_markers(body_lines)
        member_lines = [
            "- " + person_link(state, mid, orig["path"].parent)
            for mid in u_obj["memberIds"]
            if mid in state.planned_people
        ]
        link_sections.replace_section_content(body_lines, teams.ROSTER_HEADING, member_lines or None, newline)
    after = new_header + "".join(body_lines).encode("utf-8")
    storage.parse_record(orig["path"], after, kinds=teams.TEAM_KINDS)
    if after != orig["raw"]:
        tx_ops.append((orig["path"], orig["raw"], after))
    _, existing_hist = state_store.get_domain(state.root, "team", tid, "history")
    hist = list(existing_hist) if isinstance(existing_hist, list) else []
    hist.append({"updated": stamp, "message": f"Обновлено через org_sync ({', '.join(changed_fields)}){source_note}"})
    st_updates: dict[str, Any] = {
        "parent": (
            {"id": u_obj["parentId"], "path": state.planned_units[u_obj["parentId"]]["rel"]}
            if u_obj["parentId"] and u_obj["parentId"] in state.planned_units
            else None
        ),
        "leads": [{"id": lid, "path": state.planned_people[lid]["rel"]} for lid in u_obj["leadIds"] if lid in state.planned_people],
        "members": [{"id": mid, "path": state.planned_people[mid]["rel"]} for mid in u_obj["memberIds"] if mid in state.planned_people],
        "summary": u_obj["summary"],
        "groupKind": u_obj["groupKind"],
        "status": u_obj["status"],
        "externalId": u_obj["externalId"],
        "history": hist,
    }
    s_path, s_before, s_after = state_store.prepare_domains(state.root, "team", tid, st_updates)
    if s_after != s_before:
        tx_ops.append((s_path, s_before, s_after, orig["path"] if after != orig["raw"] else None))
    update_units_diff.append({
        "id": tid,
        "name": u_obj["name"],
        "path": orig["rel"],
        "fields": changed_fields,
    })


def prepare_sync_tx(
    state: OrgSyncState,
    mode: str,
    source_path: str | None,
) -> tuple[list[tuple[Any, ...]], dict[str, list[dict[str, Any]]]]:
    tx_ops: list[tuple[Any, ...]] = []
    create_people_diff: list[dict[str, Any]] = []
    update_people_diff: list[dict[str, Any]] = []
    create_units_diff: list[dict[str, Any]] = []
    update_units_diff: list[dict[str, Any]] = []
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    source_note = f" · источник: {source_path}" if source_path else ""

    for pid in sorted(state.planned_people, key=lambda x: (str(state.planned_people[x]["rel"]), x)):
        p_obj = state.planned_people[pid]
        if not p_obj["existing"]:
            prepare_create_person_tx(state, pid, p_obj, tx_ops, create_people_diff)
        else:
            prepare_update_person_tx(state, pid, p_obj, tx_ops, update_people_diff)

    for tid in sorted(state.planned_units, key=lambda x: (str(state.planned_units[x]["rel"]), x)):
        u_obj = state.planned_units[tid]
        if not u_obj["existing"]:
            prepare_create_unit_tx(state, tid, u_obj, mode, stamp, source_note, tx_ops, create_units_diff)
        else:
            prepare_update_unit_tx(state, tid, u_obj, mode, stamp, source_note, tx_ops, update_units_diff)

    diffs = {
        "createUnits": create_units_diff,
        "updateUnits": update_units_diff,
        "createPeople": create_people_diff,
        "updatePeople": update_people_diff,
    }
    return tx_ops, diffs


def build_sync_response(
    state: OrgSyncState,
    diffs: dict[str, list[dict[str, Any]]],
    *,
    mode: str,
    default_placement: str,
    dry_run: bool,
) -> dict[str, Any]:
    create_units_diff = diffs["createUnits"]
    update_units_diff = diffs["updateUnits"]
    create_people_diff = diffs["createPeople"]
    update_people_diff = diffs["updatePeople"]

    touched_revs = sorted([
        *(str(state.existing_people[d["id"]]["revision"]) for d in update_people_diff),
        *(str(state.existing_teams[d["id"]]["revision"]) for d in update_units_diff),
    ])
    hash_payload = {
        "mode": mode,
        "defaultPlacement": default_placement,
        "createUnits": create_units_diff,
        "updateUnits": update_units_diff,
        "createPeople": create_people_diff,
        "updatePeople": update_people_diff,
        "moveMemberships": state.move_memberships,
        "markInactive": state.mark_inactive,
        "ambiguous": state.ambiguous,
        "cycles": state.cycles,
        "touchedRevisions": touched_revs,
    }
    computed_hash = hashlib.sha256(
        json.dumps(hash_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    sync_summary: dict[str, int] = {
        "createUnits": len(create_units_diff),
        "updateUnits": len(update_units_diff),
        "createPeople": len(create_people_diff),
        "updatePeople": len(update_people_diff),
        "moveMemberships": len(state.move_memberships),
        "markInactive": len(state.mark_inactive),
        "ambiguous": len(state.ambiguous),
        "cycles": len(state.cycles),
        "appliedFiles": 0,
    }
    return {
        "dryRun": dry_run,
        "mode": mode,
        "defaultPlacement": default_placement,
        "planHash": computed_hash,
        "createUnits": create_units_diff,
        "updateUnits": update_units_diff,
        "createPeople": create_people_diff,
        "updatePeople": update_people_diff,
        "moveMemberships": state.move_memberships,
        "markInactive": state.mark_inactive,
        "ambiguous": state.ambiguous,
        "cycles": state.cycles,
        "summary": sync_summary,
    }


def publish_sync_tx(
    root: Path,
    tx_ops: list[tuple[Any, ...]],
    response: dict[str, Any],
    *,
    dry_run: bool,
    plan_hash: str | None,
) -> dict[str, Any]:
    if dry_run:
        return response
    if response["cycles"]:
        raise ValueError("Невозможно применить org_sync: обнаружены циклы в иерархии подразделений.")
    if response["ambiguous"]:
        raise ValueError("Невозможно применить org_sync: есть неоднозначные совпадения (тёзки). Укажите external_id или id.")
    if plan_hash != response["planHash"]:
        raise storage.ConflictError("План изменений устарел — хранилище изменилось. Повторите org_sync с dry_run=true.")

    if tx_ops:
        plan_transaction.publish(root, tx_ops)
    summary: dict[str, int] = response["summary"]
    summary["appliedFiles"] = len(tx_ops)
    return response

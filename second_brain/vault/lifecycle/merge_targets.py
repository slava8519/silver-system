"""Prepare updates to groups, managers, owner profile, and receipts during people merge."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any, Mapping

from ...core import link_sections, state_store, storage
from ...inbox import api as inbox_core
from ...people import api as people_api
from .common import iter_md_files, rewrite_links_in_text, split_frontmatter


def _replace_marker_and_link_on_line(
    line: str,
    root: Path,
    src_dir: Path,
    entity: str,
    old_id: str,
    new_id: str,
    old_rel: str,
    old_path: Path,
    new_path: Path,
    new_label: str,
) -> str:
    marker = people_api.link_marker(line, entity)
    if marker is None:
        return line
    before = line[:marker.start()]
    after = line[marker.end():]
    rewritten_bytes, _ = rewrite_links_in_text(
        before.encode("utf-8"),
        root,
        src_dir,
        src_dir,
        old_target_rel=old_rel,
        old_target_path=old_path,
        new_target_path=new_path,
        replacement_label=new_label,
    )
    new_before = rewritten_bytes.decode("utf-8")
    return new_before + storage.id_marker(entity, new_id) + after


def _rewrite_receipt_for_merge(
    receipt_before: bytes,
    root: Path,
    receipt_path: Path,
    keep_id: str,
    merge_id: str,
    keep_rel: str,
    merge_rel: str,
    merge_path: Path,
    keep_path: Path,
    fact_id_map: dict[str, str],
) -> tuple[bytes, bool]:
    text = receipt_before.removeprefix(storage.BOM_UTF8).decode("utf-8")
    bom = receipt_before.startswith(storage.BOM_UTF8)
    lines = text.splitlines(keepends=True)
    old_person_marker = storage.id_marker("person", merge_id)
    new_person_marker = storage.id_marker("person", keep_id)
    fact_marker_map = {
        storage.id_marker("fact", old_fid): storage.id_marker("fact", new_fid)
        for old_fid, new_fid in fact_id_map.items()
    }
    seen_person = False
    seen_facts: set[str] = set()
    changed = False
    output: list[str] = []

    for raw_line in lines:
        stripped = raw_line.rstrip("\r\n")
        ending = raw_line[len(stripped):]

        if stripped == new_person_marker:
            if seen_person:
                changed = True
                continue
            seen_person = True
            output.append(raw_line)
            continue

        if stripped == old_person_marker:
            changed = True
            if seen_person:
                continue
            seen_person = True
            output.append(new_person_marker + ending)
            continue

        if stripped in fact_marker_map:
            new_marker = fact_marker_map[stripped]
            changed = True
            if new_marker in seen_facts:
                continue
            seen_facts.add(new_marker)
            output.append(new_marker + ending)
            continue

        if stripped.startswith("<!-- fact-id: ") and stripped.endswith(" -->"):
            if stripped in seen_facts:
                changed = True
                continue
            seen_facts.add(stripped)
            output.append(raw_line)
            continue

        if stripped.startswith(inbox_core.BATCH_MARKER):
            event = people_api.parse_markup(stripped, inbox_core.BATCH_MARKER)
            if event.get("op") == "step":
                step = event.get("result")
                if isinstance(step, dict) and step.get("kind") == "person" and step.get("person") == merge_id:
                    step["person"] = keep_id
                    if "path" in step:
                        step["path"] = keep_rel
                    output.append(people_api.format_marker(inbox_core.BATCH_MARKER, event) + ending)
                    changed = True
                    continue
            output.append(raw_line)
            continue

        rewritten, line_changed = rewrite_links_in_text(
            raw_line.encode("utf-8"),
            root,
            receipt_path.parent,
            receipt_path.parent,
            old_target_rel=merge_rel,
            old_target_path=merge_path,
            new_target_path=keep_path,
        )
        if line_changed:
            changed = True
            output.append(rewritten.decode("utf-8"))
        else:
            output.append(raw_line)

    if not changed:
        return receipt_before, False
    rebuilt = "".join(output).encode("utf-8")
    return (storage.BOM_UTF8 + rebuilt) if bom else rebuilt, True


def _rewrite_receipt_state(
    s_data: dict[str, Any],
    keep_id: str,
    merge_id: str,
    keep_rel: str,
    merge_rel: str,
    fact_id_map: dict[str, str],
) -> bool:
    s_changed = False
    if isinstance(s_data.get("participants"), list) and merge_id in s_data["participants"]:
        s_data["participants"] = list(dict.fromkeys(
            keep_id if p == merge_id else p for p in s_data["participants"]
        ))
        s_changed = True
    if isinstance(s_data.get("facts"), list) and any(f in fact_id_map for f in s_data["facts"]):
        s_data["facts"] = list(dict.fromkeys(
            fact_id_map.get(f, f) for f in s_data["facts"]
        ))
        s_changed = True
    if isinstance(s_data.get("events"), list):
        for ev in s_data["events"]:
            if not isinstance(ev, dict):
                continue
            if ev.get("op") == "step" and isinstance(ev.get("result"), dict):
                res = ev["result"]
                if res.get("kind") == "person":
                    if res.get("person") == merge_id:
                        res["person"] = keep_id
                        s_changed = True
                    if res.get("path") == merge_rel:
                        res["path"] = keep_rel
                        s_changed = True
            elif ev.get("op") == "begin" and isinstance(ev.get("actions"), list):
                for act in ev["actions"]:
                    if isinstance(act, dict) and act.get("kind") == "person":
                        p_choice = act.get("person")
                        if isinstance(p_choice, dict) and p_choice.get("id") == merge_id:
                            p_choice["id"] = keep_id
                            s_changed = True
    return s_changed


def prepare_group_updates(
    root: Path,
    keep_path: Path,
    keep_record: Mapping[str, Any],
    merge_path: Path,
    merge_record: Mapping[str, Any],
) -> tuple[list[tuple[Any, ...]], list[str]]:
    """Prepare People/Groups edits replacing or deduplicating merge_id memberships and leads."""
    keep_id, merge_id = keep_record["id"], merge_record["id"]
    keep_rel = keep_path.relative_to(root).as_posix()
    merge_rel = merge_path.relative_to(root).as_posix()
    updates: list[tuple[Any, ...]] = []
    updated_paths: list[str] = []
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for g_path, g_before, g_record, g_header in people_api.Teams(root).groups():
        g_lines = g_record["body"].splitlines(keepends=True)
        is_legacy = (
            people_api.ROSTER_MARKERS[0] in g_record["body"]
            or people_api.ROSTER_MARKERS[1] in g_record["body"]
            or "<!-- person-id:" in g_record["body"]
        )
        links, _ = people_api.read_group_links(root, g_path, g_record)
        leads, _ = people_api.read_group_leads(root, g_path, g_record)
        in_members = merge_id in links
        in_leads = merge_id in leads
        if not in_members and not in_leads:
            continue
        merge_link = storage.markdown_link(merge_record["title"], merge_path, g_path.parent)
        keep_link = storage.markdown_link(keep_record["title"], keep_path, g_path.parent)
        state_updates: dict[str, Any] = {}

        def _rewrite_or_remove_idx(idx: int, has_keep: bool, legacy_marker: bool = False) -> None:
            if idx < 0:
                return
            if has_keep:
                if legacy_marker and people_api.link_marker(g_lines[idx], "person") is not None:
                    people_api.remove_marked_link(g_lines, idx, "person")
                else:
                    link_sections.remove_clean_link(g_lines, idx, root=root, card_dir=g_path.parent, norm_rel=merge_rel)
            else:
                if legacy_marker and people_api.link_marker(g_lines[idx], "person") is not None:
                    g_lines[idx] = _replace_marker_and_link_on_line(
                        g_lines[idx], root, g_path.parent, "person",
                        merge_id, keep_id, merge_rel, merge_path, keep_path, keep_record["title"],
                    )
                else:
                    rewritten, _ = rewrite_links_in_text(
                        g_lines[idx].encode("utf-8"), root, g_path.parent, g_path.parent,
                        old_target_rel=merge_rel, old_target_path=merge_path, new_target_path=keep_path,
                    )
                    line_txt = rewritten.decode("utf-8")
                    old_lbl = f"[{storage.markdown_label(merge_record['title'])}]("
                    new_lbl = f"[{storage.markdown_label(keep_record['title'])}]("
                    g_lines[idx] = line_txt.replace(old_lbl, new_lbl, 1)

        # Edit higher line indices first so removals don't shift indices of earlier sections.
        edits: list[tuple[int, str]] = []
        if in_members:
            edits.append((links[merge_id][1], "members"))
        if in_leads:
            edits.append((leads[merge_id][1], "leads"))
        for idx, section_kind in sorted(edits, key=lambda item: item[0], reverse=True):
            if section_kind == "members":
                _rewrite_or_remove_idx(idx, keep_id in links, legacy_marker=is_legacy)
            else:
                _rewrite_or_remove_idx(idx, keep_id in leads, legacy_marker=False)
        if is_legacy and in_members:
            people_api.strip_legacy_team_markers(g_lines)
        g_after = g_header + "".join(g_lines).encode("utf-8")
        storage.parse_record(g_path, g_after, kinds=people_api.TEAM_KINDS)
        updates.append((g_path, g_before, g_after))
        updated_paths.append(g_path.relative_to(root).as_posix())

        path_by_id = {keep_id: keep_rel}
        for line in g_lines:
            for _, _, norm in link_sections.extract_line_links(root, g_path.parent, line.rstrip("\r\n")):
                if norm.startswith("People/"):
                    cid = link_sections.read_card_id(root, norm, ("person",))
                    if cid:
                        path_by_id[cid] = norm
        if in_members:
            _, existing_mem = state_store.get_domain(root, "team", g_record["id"], "members")
            if isinstance(existing_mem, list):
                for item in existing_mem:
                    if isinstance(item, dict) and item.get("id") and item.get("path") and item["id"] not in path_by_id:
                        path_by_id[item["id"]] = item["path"]
            new_mem_ids = (
                [pid for pid in links if pid != merge_id]
                if keep_id in links
                else [keep_id if pid == merge_id else pid for pid in links]
            )
            state_updates["members"] = [
                {"id": pid, **({"path": path_by_id[pid]} if pid in path_by_id else {})}
                for pid in dict.fromkeys(new_mem_ids)
            ]
        if in_leads:
            _, existing_leads = state_store.get_domain(root, "team", g_record["id"], "leads")
            if isinstance(existing_leads, list):
                for item in existing_leads:
                    if isinstance(item, dict) and item.get("id") and item.get("path") and item["id"] not in path_by_id:
                        path_by_id[item["id"]] = item["path"]
            new_lead_ids = (
                [pid for pid in leads if pid != merge_id]
                if keep_id in leads
                else [keep_id if pid == merge_id else pid for pid in leads]
            )
            state_updates["leads"] = [
                {"id": pid, **({"path": path_by_id[pid]} if pid in path_by_id else {})}
                for pid in dict.fromkeys(new_lead_ids)
            ]
        _, existing_hist = state_store.get_domain(root, "team", g_record["id"], "history")
        hist = list(existing_hist) if isinstance(existing_hist, list) else []
        hist.append({
            "updated": stamp,
            "message": f"Объединён участник · {people_api.identity_link(merge_link, merge_id)} → {people_api.identity_link(keep_link, keep_id)}",
        })
        state_updates["history"] = hist
        s_path, s_before, s_after = state_store.prepare_domains(
            root, "team", g_record["id"], state_updates
        )
        if s_after != s_before:
            updates.append((s_path, s_before, s_after, g_path))
    return updates, updated_paths


def prepare_person_manager_updates(
    root: Path,
    keep_path: Path,
    keep_record: Mapping[str, Any],
    merge_path: Path,
    merge_record: Mapping[str, Any],
) -> tuple[list[tuple[Any, ...]], list[str]]:
    """Rewrite ## Руководитель links in other People/ cards pointing to merge_id."""
    keep_id, merge_id = keep_record["id"], merge_record["id"]
    keep_rel = keep_path.relative_to(root).as_posix()
    merge_rel = merge_path.relative_to(root).as_posix()
    updates: list[tuple[Any, ...]] = []
    updated_paths: list[str] = []
    service = people_api.People(root)
    for p_path, p_before, p_record in service.cards():
        if p_record["id"] in (keep_id, merge_id):
            continue
        mgr_id, mgr_idx, _ = people_api.read_person_manager(root, p_path, p_record)
        if mgr_id != merge_id:
            continue
        p_header, p_body_bytes = split_frontmatter(p_before)
        p_lines = p_body_bytes.decode("utf-8").splitlines(keepends=True)
        if mgr_idx is not None and 0 <= mgr_idx < len(p_lines):
            rewritten, _ = rewrite_links_in_text(
                p_lines[mgr_idx].encode("utf-8"), root, p_path.parent, p_path.parent,
                old_target_rel=merge_rel, old_target_path=merge_path, new_target_path=keep_path,
            )
            line_txt = rewritten.decode("utf-8")
            old_lbl = f"[{storage.markdown_label(merge_record['title'])}]("
            new_lbl = f"[{storage.markdown_label(keep_record['title'])}]("
            p_lines[mgr_idx] = line_txt.replace(old_lbl, new_lbl, 1)
        p_after = p_header + "".join(p_lines).encode("utf-8")
        storage.parse_record(p_path, p_after, kinds={"person"})
        if p_after != p_before:
            updates.append((p_path, p_before, p_after))
        s_path, s_before, s_after = state_store.prepare_domains(
            root, "person", p_record["id"], {"manager": {"id": keep_id, "path": keep_rel}}
        )
        if s_after != s_before:
            updates.append((s_path, s_before, s_after, p_path if p_after != p_before else None))
        updated_paths.append(p_path.relative_to(root).as_posix())
    return updates, updated_paths


def prepare_owner_update(
    root: Path,
    keep_path: Path,
    keep_record: Mapping[str, Any],
    merge_path: Path,
    merge_record: Mapping[str, Any],
) -> list[tuple[Any, ...]]:
    """Prepare Settings/Owner.md + Settings/State/owner/profile.json edit if owner points to merge_id."""
    owner_path = storage.inside_vault(root, people_api.OWNER_PROFILE_PATH)
    if not owner_path.is_file():
        return []
    owner_before = owner_path.read_bytes()
    owner_text = owner_before.decode("utf-8")
    owner_lines = owner_text.splitlines(keepends=True)
    is_legacy = people_api.CONTEXT_MARKERS[0] in owner_text or people_api.CONTEXT_MARKERS[1] in owner_text or "<!-- owner-id:" in owner_text
    refs, _ = people_api.read_owner_links(root, owner_path, owner_lines)
    keep_id, merge_id = keep_record["id"], merge_record["id"]
    if "owner" not in refs or refs["owner"][0] != merge_id:
        return []
    idx = refs["owner"][1]
    keep_rel = keep_path.relative_to(root).as_posix()
    merge_rel = merge_path.relative_to(root).as_posix()
    merge_link = storage.markdown_link(merge_record["title"], merge_path, owner_path.parent)
    keep_link = storage.markdown_link(keep_record["title"], keep_path, owner_path.parent)
    if idx >= 0:
        if is_legacy and people_api.link_marker(owner_lines[idx], "owner") is not None:
            owner_lines[idx] = _replace_marker_and_link_on_line(
                owner_lines[idx], root, owner_path.parent, "owner",
                merge_id, keep_id, merge_rel, merge_path, keep_path, keep_record["title"],
            )
        else:
            rewritten, _ = rewrite_links_in_text(
                owner_lines[idx].encode("utf-8"), root, owner_path.parent, owner_path.parent,
                old_target_rel=merge_rel, old_target_path=merge_path, new_target_path=keep_path,
            )
            line_txt = rewritten.decode("utf-8")
            old_lbl = f"[{storage.markdown_label(merge_record['title'])}]("
            new_lbl = f"[{storage.markdown_label(keep_record['title'])}]("
            owner_lines[idx] = line_txt.replace(old_lbl, new_lbl, 1)
    if is_legacy:
        people_api.strip_legacy_owner_markers(owner_lines)
    owner_after = "".join(owner_lines).encode("utf-8")
    existing_state: Mapping[str, Any] = state_store.read_state(root, "owner", "profile") or {}
    hist = list(existing_state.get("history", [])) if isinstance(existing_state.get("history"), list) else []
    hist.append({
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "message": f"Моя карточка (объединение) · {people_api.identity_link(merge_link, merge_id)} → {people_api.identity_link(keep_link, keep_id)}",
    })
    team_entry = existing_state.get("team")
    if team_entry is None and "team" in refs:
        team_entry = {"id": refs["team"][0]}
    s_path, s_before, s_after = state_store.prepare_domains(
        root, "owner", "profile",
        {"owner": {"id": keep_id, "path": keep_rel}, "team": team_entry, "history": hist},
    )
    ops: list[tuple[Any, ...]] = [(owner_path, owner_before, owner_after)]
    if s_after != s_before:
        ops.append((s_path, s_before, s_after, owner_path))
    return ops


def prepare_receipt_updates(
    root: Path,
    keep_path: Path,
    keep_id: str,
    merge_path: Path,
    merge_id: str,
    fact_id_map: dict[str, str],
) -> tuple[list[tuple[Any, ...]], list[str]]:
    """Prepare Sources/Processed + Settings/State/receipts/ edits updating person/fact IDs to keep_id."""
    keep_rel = keep_path.relative_to(root).as_posix()
    merge_rel = merge_path.relative_to(root).as_posix()
    updates: list[tuple[Any, ...]] = []
    updated_paths: list[str] = []
    for r_path in iter_md_files(root, ("Sources/Processed",)):
        r_before = r_path.read_bytes()
        r_changed = False
        try:
            r_after, r_changed = _rewrite_receipt_for_merge(
                r_before, root, r_path, keep_id, merge_id,
                keep_rel, merge_rel, merge_path, keep_path, fact_id_map,
            )
        except (ValueError, UnicodeDecodeError):
            r_after = r_before
        if r_changed:
            updates.append((r_path, r_before, r_after))
            updated_paths.append(r_path.relative_to(root).as_posix())
        # Also update companion Settings/State/receipts/<digest>.json if present.
        digest = r_path.stem
        if re.fullmatch(r"[0-9a-f]{64}", digest):
            s_path = state_store.state_path(root, "receipt", digest)
            if s_path.is_file() and not s_path.is_symlink():
                try:
                    s_before = s_path.read_bytes()
                    s_data = dict(state_store.parse_state(root, s_path, s_before, expected_kind="receipt"))
                except (OSError, storage.ConflictError):
                    continue
                if _rewrite_receipt_state(s_data, keep_id, merge_id, keep_rel, merge_rel, fact_id_map):
                    s_after = state_store.serialize("receipt", digest, s_data)
                    updates.append((s_path, s_before, s_after, r_path if r_changed else None))
                    if r_path.relative_to(root).as_posix() not in updated_paths:
                        updated_paths.append(r_path.relative_to(root).as_posix())
    return updates, updated_paths

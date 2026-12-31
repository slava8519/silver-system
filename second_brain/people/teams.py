"""Public team editor and compatibility exports for membership and owner operations."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping
import uuid

from ..core import link_sections as link_sections, plan_transaction, state_store, storage
from . import people
from .team_directory import TeamDirectory
from .org_context import build_org_path as build_org_path
from .org_context import build_owner_anchor as build_owner_anchor
from .org_context import build_sub_teams as build_sub_teams
from .org_context import format_owner_anchor_block as format_owner_anchor_block
from .org_context import lead_brief as lead_brief
from .org_context import missing_entity as missing_entity
from .org_context import resolve_manager as resolve_manager
from .team_links import CONTEXT_HEADING as CONTEXT_HEADING
from .team_links import CONTEXT_MARKERS as CONTEXT_MARKERS
from .team_links import LEADS_HEADING as LEADS_HEADING
from .team_links import OWNER_PROFILE_PATH as OWNER_PROFILE_PATH
from .team_links import PARENT_HEADING as PARENT_HEADING
from .team_links import ROSTER_HEADING as ROSTER_HEADING
from .team_links import ROSTER_MARKERS as ROSTER_MARKERS
from .team_links import SUMMARY_HEADING as SUMMARY_HEADING
from .team_links import TEAM_KINDS as TEAM_KINDS
from .team_links import check_parent_cycle as check_parent_cycle
from .team_links import check_revision as check_revision
from .team_links import ensure_section as ensure_section
from .team_links import identity_link as identity_link
from .team_links import link_marker as link_marker
from .team_links import marker_bounds as marker_bounds
from .team_links import read_group_leads as read_group_leads
from .team_links import read_group_links as read_group_links
from .team_links import read_group_parent as read_group_parent
from .team_links import read_group_summary as read_group_summary
from .team_links import read_owner_links as read_owner_links
from .team_links import remove_marked_link as remove_marked_link
from .team_links import require_revision as require_revision
from .team_links import require_text as require_text
from .team_links import strip_legacy_owner_markers as strip_legacy_owner_markers
from .team_links import strip_legacy_team_markers as strip_legacy_team_markers
from .team_links import validate_page as validate_page
from .team_links import validate_summary as validate_summary


TEAM_EDIT_FIELDS = ("parent", "leads", "group_kind", "summary", "status", "aliases", "external_id", "name")


def _creation_hash(fields: Mapping[str, Any], *links: Any) -> str:
    payload = json.dumps([fields, *links], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def _check_replay(entry: Mapping[str, Any], name: str, fingerprint: str) -> None:
    # Older cards only recorded the name. Preserve their original replay semantics.
    if entry.get("creation_hash") not in (fingerprint, hashlib.sha256(name.encode()).hexdigest()):
        raise storage.ConflictError("Ключ запроса уже использован с другими данными.")


class Teams(TeamDirectory):
    """Apply edits under the vault lock using the directory's resolution and visibility rules."""

    def create_person(
        self,
        name: str,
        *,
        request_id: str,
        placement: str = "root",
        role: str | None = None,
        focus: str | None = None,
        contacts: str | list[str] | dict[str, str] | None = None,
        status: str | None = None,
        external_id: str | None = None,
        aliases: list[str] | None = None,
        manager: str | None = None,
    ) -> dict[str, Any]:
        name = require_text(name, "имя человека").strip()
        key = require_text(request_id, "ключ запроса")
        if len(key) > 128:
            raise ValueError("Ключ запроса должен занимать до 128 символов.")
        if placement not in people.PLACEMENTS:
            raise ValueError("Укажите placement: root или directory.")
        validated_status = storage.validate_person_status(status)
        validated_contacts = storage.validate_contacts(contacts)
        if aliases is not None:
            if not isinstance(aliases, list) or not all(people.is_single_line(a) for a in aliases):
                raise ValueError("Укажите список дополнительных имён человека.")
            aliases = [a.strip() for a in aliases]
        for val, label in ((role, "должность"), (focus, "фокус"), (external_id, "external_id")):
            if val is not None:
                require_text(val, label)
        if manager is not None:
            require_text(manager, "ID руководителя")
        identifier = str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/direct/person/{key}"))
        fields: dict[str, Any] = {"type": "person", "schema_version": 1, "id": identifier, "title": name}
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
        fields["creation_hash"] = _creation_hash(fields, placement, manager)
        with storage.write_lock(self.root):
            try:
                entry = self.people.locate(identifier)
            except FileNotFoundError:
                mgr_row = None
                if manager is not None:
                    if manager == identifier:
                        raise ValueError("Человек не может быть собственным руководителем.")
                    mgr_row = self.person_summary(manager)
                folder = storage.inside_vault(self.root, target_dir)
                folder.mkdir(parents=True, exist_ok=True)
                body = "# " + storage.markdown_label(name) + "\n"
                if mgr_row is not None:
                    mgr_link = self.member_link(mgr_row, folder)
                    body += f"\n{people.MANAGER_HEADING}\n\n- {mgr_link}\n"
                state = {"manager": {"id": mgr_row["id"], "path": mgr_row["path"]}} if mgr_row is not None else {}
                state_store.create_record(self.root, fields, body, kinds=kinds, state=state)
            else:
                _check_replay(entry[2], name, fields["creation_hash"])
            return self.person_summary(identifier)

    def create(
        self,
        name: str,
        *,
        request_id: str,
        group_kind: str | None = None,
        summary: str | None = None,
        parent: str | None = None,
        leads: list[str] | None = None,
        status: str | None = None,
        aliases: list[str] | None = None,
        external_id: str | None = None,
    ) -> dict[str, Any]:
        name = require_text(name, "название группы").strip()
        key = require_text(request_id, "ключ запроса")
        if len(key) > 128:
            raise ValueError("Ключ запроса должен занимать до 128 символов.")
        validated_kind = storage.validate_group_kind(group_kind)
        validated_status = storage.validate_team_status(status)
        validated_summary = validate_summary(summary)
        if aliases is not None:
            if not isinstance(aliases, list) or not all(people.is_single_line(a) for a in aliases):
                raise ValueError("Укажите список алиасов подразделения.")
            aliases = [a.strip() for a in aliases]
        if external_id is not None:
            external_id = require_text(external_id, "external_id").strip()
        if parent is not None:
            parent = require_text(parent, "ID родительского подразделения")
        lead_ids = []
        if leads is not None:
            if not isinstance(leads, list) or not all(people.is_single_line(pid) for pid in leads):
                raise ValueError("Укажите список ID руководителей подразделения.")
            lead_ids = list(dict.fromkeys(leads))
        identifier = str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/direct/team/{key}"))
        fields: dict[str, Any] = {"type": "team", "schema_version": 1, "id": identifier, "title": name}
        if aliases:
            fields["aliases"] = aliases
        if validated_kind is not None:
            fields["group_kind"] = validated_kind
        if validated_status is not None:
            fields["status"] = validated_status
        if external_id is not None:
            fields["external_id"] = external_id
        fields["creation_hash"] = _creation_hash(fields, parent, lead_ids, validated_summary)
        with storage.write_lock(self.root):
            try:
                entry = self.group_record(identifier)
            except FileNotFoundError:
                folder = storage.inside_vault(self.root, TEAM_KINDS["team"])
                folder.mkdir(parents=True, exist_ok=True)
                parent_row = None
                if parent is not None:
                    if parent == identifier:
                        raise ValueError("Нельзя создать цикл в подчинении подразделений.")
                    p_path, _, p_rec, _ = self.group_record(parent)
                    parent_row = {"id": p_rec["id"], "name": p_rec["title"], "path": p_path.relative_to(self.root).as_posix()}
                lead_rows = [self.person_summary(pid) for pid in lead_ids]
                parts = ["# " + storage.markdown_label(name)]
                if validated_summary:
                    parts.append(f"{SUMMARY_HEADING}\n\n{validated_summary}")
                if parent_row is not None:
                    parts.append(f"{PARENT_HEADING}\n\n- {self.member_link(parent_row, folder)}")
                if lead_rows:
                    lead_lines = "\n".join("- " + self.member_link(row, folder) for row in lead_rows)
                    parts.append(f"{LEADS_HEADING}\n\n{lead_lines}")
                parts.append(ROSTER_HEADING)
                body = "\n\n".join(parts) + "\n"
                state_payload: dict[str, object] = {}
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
                state_store.create_record(self.root, fields, body, kinds=TEAM_KINDS, state=state_payload)
            else:
                _check_replay(entry[2], name, fields["creation_hash"])
            return self.show(identifier)

    def _group_history(self, group_id: str) -> list[dict[str, Any]]:
        present, raw = state_store.get_domain(self.root, "team", group_id, "history")
        return list(raw) if present and isinstance(raw, list) else []

    def _save_group(
        self, path: Path, before: bytes, header: bytes, lines: list[str], *,
        group_id: str, state_updates: Mapping[str, object] | None = None, extra_tx: tuple[tuple[Any, ...], ...] = (),
    ) -> dict[str, Any]:
        after = header + "".join(lines).encode()
        saved, _ = storage.parse_record(path, after, kinds=TEAM_KINDS)
        tx = [(path, before, after), *extra_tx]
        state_bytes = state_store.UNSET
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
        return self.group_detail(path, saved)

    def update(self, identifier: str, revision: str, **changes: Any) -> dict[str, Any]:
        """Update team org fields (parent, leads, group_kind, summary, status, aliases, external_id, name)."""
        unknown = set(changes) - set(TEAM_EDIT_FIELDS)
        if unknown:
            raise ValueError(f"Неподдерживаемые поля подразделения: {', '.join(sorted(unknown))}.")
        if not changes:
            raise ValueError("Укажите хотя бы одно поле для обновления подразделения.")
        require_revision(revision)
        with storage.write_lock(self.root):
            path, before, record, header = self.group_record(identifier)
            check_revision(revision, record["revision"])
            newline = storage.header_newline(header)
            lines = record["body"].splitlines(keepends=True)
            header_patch: dict[str, object] = {}
            state_updates: dict[str, object] = {}
            log_parts = []
            profile_edits: tuple[tuple[Any, ...], ...] = ()

            if "name" in changes:
                new_name = require_text(changes["name"], "название группы").strip()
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
                if not isinstance(aliases, list) or not all(people.is_single_line(a) for a in aliases):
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
                    ext_val = require_text(ext_val, "external_id").strip()
                if ext_val != record.get("external_id"):
                    header_patch["external_id"] = ext_val
                    log_parts.append("Обновлён external_id")
                state_updates["externalId"] = ext_val
            if "summary" in changes:
                sum_val = validate_summary(changes["summary"])
                link_sections.replace_section_content(
                    lines,
                    SUMMARY_HEADING,
                    sum_val.splitlines() if sum_val else None,
                    newline,
                    before_headings=(PARENT_HEADING, LEADS_HEADING, ROSTER_HEADING),
                )
                state_updates["summary"] = sum_val
                log_parts.append("Обновлено описание подразделения")
            if "parent" in changes:
                new_parent = changes["parent"]
                if new_parent is not None:
                    new_parent = require_text(new_parent, "ID родительского подразделения")
                    p_path, _, p_rec, _ = self.group_record(new_parent)
                    parent_map = {}
                    for gp, _, gr, _ in self.groups():
                        gp_parent, _, _, _ = read_group_parent(self.root, gp, gr)
                        parent_map[gr["id"]] = gp_parent
                    check_parent_cycle(parent_map, identifier, new_parent)
                    p_row = {"id": p_rec["id"], "name": p_rec["title"], "path": p_path.relative_to(self.root).as_posix()}
                    link_sections.replace_section_content(
                        lines,
                        PARENT_HEADING,
                        ["- " + self.member_link(p_row, path.parent)],
                        newline,
                        before_headings=(LEADS_HEADING, ROSTER_HEADING),
                    )
                    state_updates["parent"] = {"id": p_row["id"], "path": p_row["path"]}
                    log_parts.append("Родитель → " + identity_link(self.member_link(p_row, path.parent), new_parent))
                else:
                    link_sections.replace_section_content(lines, PARENT_HEADING, None, newline)
                    state_updates["parent"] = None
                    log_parts.append("Снято подчинение")
            if "leads" in changes:
                raw_leads = changes["leads"]
                if raw_leads is None:
                    raw_leads = []
                if not isinstance(raw_leads, list) or not all(people.is_single_line(pid) for pid in raw_leads):
                    raise ValueError("Укажите список ID руководителей подразделения.")
                lead_ids = list(dict.fromkeys(raw_leads))
                lead_rows = [self.person_summary(pid) for pid in lead_ids]
                lead_lines = ["- " + self.member_link(row, path.parent) for row in lead_rows]
                link_sections.replace_section_content(
                    lines,
                    LEADS_HEADING,
                    lead_lines or None,
                    newline,
                    before_headings=(ROSTER_HEADING,),
                )
                state_updates["leads"] = [{"id": r["id"], "path": r["path"]} for r in lead_rows]
                log_parts.append(f"Обновлены руководители ({len(lead_rows)})")

            new_header = storage.patch_header(header, record, header_patch)
            if log_parts:
                stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
                hist = self._group_history(identifier)
                hist.append({"updated": stamp, "message": " · ".join(log_parts)})
                state_updates["history"] = hist
            return self._save_group(
                path, before, new_header, lines, group_id=identifier,
                state_updates=state_updates or None, extra_tx=profile_edits,
            )

    def rename(self, identifier: str, name: str, revision: str) -> dict[str, Any]:
        require_revision(revision)
        name = require_text(name, "название группы").strip()
        with storage.write_lock(self.root):
            path, before, record, header = self.group_record(identifier)
            profile_edits = self._renamed_profile_link(identifier, path, name)
            if record["title"] != name or profile_edits:
                check_revision(revision, record["revision"])
            if record["title"] != name:
                header = storage.patch_header(header, record, {"title": name})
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
            return self.group_detail(path, record)

    def _renamed_profile_link(self, identifier: str, group_path: Path, name: str) -> tuple[tuple[Any, ...], ...]:
        path, data, lines, refs, _ = self.owner_profile(selected_team=identifier)
        if "team" not in refs or refs["team"][0] != identifier:
            return ()
        index = refs["team"][1]
        if index < 0:
            return ()
        row = lines[index]
        link = storage.markdown_link(name, group_path, path.parent)
        marker = link_marker(row, "team")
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
        ops: list[tuple[Any, ...]] = [(path, data, "".join(lines).encode())]
        existing_state = state_store.read_state(self.root, "owner", "profile")
        team = existing_state.get("team") if existing_state else None
        if isinstance(team, dict) and team.get("id") == identifier:
            new_rel = group_path.relative_to(self.root).as_posix()
            if team.get("path") != new_rel:
                s_path, s_before, s_after = state_store.prepare_domains(
                    self.root, "owner", "profile",
                    {"team": {"id": identifier, "path": new_rel}},
                )
                if s_after != s_before:
                    ops.append((s_path, s_before, s_after, path))
        return tuple(ops)

    def _previous_identity(self, kind: str, identifier: str, directory: Path) -> str:
        # Audit only the canonical identity even if the owner added a private
        # annotation alongside its link. After removal the ID remains usable.
        try:
            row = self.identity(kind, identifier)
        except FileNotFoundError:
            return storage.markdown_label(identifier)
        return identity_link(self.member_link(row, directory), identifier)

    def member(self, identifier: str, person_id: str, *, present: bool, revision: str) -> dict[str, Any]:
        require_revision(revision)
        person_id = require_text(person_id, "ID человека")
        if type(present) is not bool:
            raise ValueError("Укажите, нужно добавить человека в группу или исключить.")
        with storage.write_lock(self.root):
            path, before, record, header = self.group_record(identifier)
            lines = record["body"].splitlines(keepends=True)
            is_legacy = ROSTER_MARKERS[0] in record["body"] or ROSTER_MARKERS[1] in record["body"] or "<!-- person-id:" in record["body"]
            links, _ = read_group_links(self.root, path, record)
            if (person_id in links) != present:
                check_revision(revision, record["revision"])
                newline = storage.header_newline(header)
                extra_paths = {}
                if present:
                    person = self.person_summary(person_id)
                    extra_paths[person_id] = person["path"]
                    link = self.member_link(person, path.parent)
                    if is_legacy:
                        strip_legacy_team_markers(lines)
                    link_sections.insert_clean_link(lines, ROSTER_HEADING, "- " + link, newline)
                    change = "Добавлен участник · " + identity_link(link, person_id)
                    new_ids = [*links.keys(), person_id]
                else:
                    idx = links[person_id][1]
                    if is_legacy and idx >= 0:
                        remove_marked_link(lines, idx, "person")
                        strip_legacy_team_markers(lines)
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
            return self.group_detail(path, record)

    def set_context(self, *, revision: str, **changes: str | None) -> dict[str, Any]:
        require_revision(revision)
        if changes.keys() - {"owner", "team"} or not changes:
            raise ValueError("Укажите владельца или выбранную команду.")
        with storage.write_lock(self.root):
            path, data, lines, refs, _ = self.owner_profile()
            updated = {key: value for key, value in changes.items()
                       if value != (refs[key][0] if key in refs else None)}
            if updated:
                cur_md_rev = hashlib.sha256(data or b"").hexdigest()
                cur_eff_rev = state_store.effective_revision(self.root, "owner", "profile", cur_md_rev)
                check_revision(revision, cur_eff_rev)
                newline = "\r\n" if any(line.endswith("\r\n") for line in lines) else "\n"
                raw_text = (data or b"").decode("utf-8")
                is_legacy = CONTEXT_MARKERS[0] in raw_text or CONTEXT_MARKERS[1] in raw_text or "<!-- owner-id:" in raw_text or "<!-- team-id:" in raw_text
                existing_state: Mapping[str, Any] = state_store.read_state(self.root, "owner", "profile") or {}
                owner_entry = existing_state.get("owner")
                team_entry = existing_state.get("team")
                # Seed current owner/team entries if upgrading from legacy
                for k, cur_ref in refs.items():
                    if k == "owner" and owner_entry is None:
                        try:
                            p_row = self.person_summary(cur_ref[0])
                            owner_entry = {"id": cur_ref[0], "path": p_row["path"]}
                        except FileNotFoundError:
                            owner_entry = {"id": cur_ref[0]}
                    if k == "team" and team_entry is None:
                        try:
                            t_row = self.identity("team", cur_ref[0])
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
                        row = self.identity(key, value)
                        link = self.member_link(row, path.parent)
                        additions[key] = label + " — " + link
                        current = identity_link(link, value)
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
                        and link_sections.GENERATED_LABELED_RE.fullmatch(lines[i].rstrip("\r\n"))
                    ):
                        ending = lines[i][len(lines[i].rstrip("\r\n")):] or newline
                        lines[i] = additions[key] + ending
                        inserted_in_place.add(key)
                    elif is_legacy and link_marker(lines[i], key) is not None:
                        remove_marked_link(lines, i, key)
                    else:
                        found = link_sections.extract_line_links(self.root, path.parent, lines[i].rstrip("\r\n"))
                        norm_rel = found[0][2] if found else None
                        link_sections.remove_clean_link(lines, i, root=self.root, card_dir=path.parent, norm_rel=norm_rel)
                lines[:] = [line for line in lines if line != ""]
                if is_legacy:
                    strip_legacy_owner_markers(lines)
                for key, add_line in additions.items():
                    if key not in inserted_in_place:
                        link_sections.insert_clean_link(lines, CONTEXT_HEADING, add_line, newline)
                after = "".join(lines).encode()
                stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
                hist = list(existing_state.get("history", [])) if isinstance(existing_state.get("history"), list) else []
                hist.append({"updated": stamp, "message": " · ".join(log)})
                s_path, s_before, s_after = state_store.prepare_domains(
                    self.root, "owner", "profile",
                    {"owner": owner_entry, "team": team_entry, "history": hist},
                )
                path.parent.mkdir(parents=True, exist_ok=True)
                tx: list[tuple[Any, ...]] = [(path, data, after)]
                if s_after != s_before:
                    tx.append((s_path, s_before, s_after, path))
                storage.publish_transaction(self.root, tx)
                refs, _ = read_owner_links(self.root, path, after.decode().splitlines(keepends=True))
                return self.context_view(after, refs, state_bytes=s_after)
            return self.context_view(data, refs)

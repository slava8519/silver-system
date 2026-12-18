"""Read-only team catalogue, shared profile views and link resolution."""

from __future__ import annotations

import hashlib
from pathlib import Path, PurePath
from typing import Any, Iterable, Iterator, Mapping, Optional, Union, cast

from ..core import brief, link_sections, plan_transaction, state_store, storage
from ..core.types import Record
from . import people
from .contracts import (
    GroupDetailResult,
    GroupSummaryRow,
    PersonSnapshotRow,
    TeamParentInfo,
    TeamSnapshotRow,
)
from .org_context import build_org_path, build_sub_teams, missing_entity, resolve_manager
from .team_links import (
    OWNER_PROFILE_PATH, SUMMARY_HEADING, TEAM_HEADER_SHARED_KEYS, TEAM_KINDS, Bounds, Links, Window,
    link_marker, read_group_leads, read_group_links, read_group_parent, read_group_summary, read_owner_links,
    require_text, validate_page,
)


Snapshot = tuple[dict[str, PersonSnapshotRow], dict[str, TeamSnapshotRow]]
Group = tuple[Path, bytes, Record, bytes]
OwnerProfile = tuple[Path, Optional[bytes], list[str], Links, Union[Window, Bounds, None]]


class TeamDirectory:
    """One view of the same people and links used by the team editor."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).expanduser().resolve()
        self.people = people.People(self.root)
        if not any((self.root / folder).is_dir() for folder in ("People", *storage.KINDS.values())):
            raise ValueError("Сначала подготовьте хранилище командой init.")

    def groups(self, identifiers: set[str] | None = None) -> Iterator[Group]:
        return self._groups(self.people.paths(identifiers))

    def _groups(self, paths: Iterable[Path]) -> Iterator[Group]:
        seen = set()
        previous = plan_transaction.previous_versions(self.root)
        for path in paths:
            data = previous[path][0] if path in previous else path.read_bytes()
            if data is None:
                continue
            try:
                record, header = storage.parse_record(path, data, kinds=TEAM_KINDS)
            except storage.UnmanagedMarkdown:
                continue
            identifier = require_text(record["id"], "ID группы")
            require_text(record["title"], "название группы")
            if identifier in seen:
                raise ValueError(f"Один ID группы найден в нескольких карточках: {identifier}")
            seen.add(identifier)
            state_store.apply_revision(self.root, record)
            yield path, data, record, header

    def card_paths(self) -> Iterator[Path]:
        """Yield group cards for folder inventory without counting them as people."""
        for path, _, _, _ in self.groups():
            yield path

    def group_record(self, identifier: str) -> Group:
        identifier = require_text(identifier, "ID группы")
        matches = [entry for entry in self.groups({identifier}) if entry[2]["id"] == identifier]
        if not matches:
            raise FileNotFoundError(f"Группа не найдена: {identifier}")
        return matches[0]

    def person_summary(self, identifier: str) -> dict[str, Any]:
        path, _, record = self.people.locate(identifier)
        return self.people.summary(path, record)

    def _group_summary(self, path: Path, record: Record) -> GroupSummaryRow:
        summary_text, _ = read_group_summary(self.root, record)
        row: GroupSummaryRow = {
            "id": record["id"],
            "name": record["title"],
            "path": path.relative_to(self.root).as_posix(),
            "status": storage.validate_team_status(record.get("status")) or "active",
        }
        if "group_kind" in record:
            row["groupKind"] = record["group_kind"]
        if summary_text:
            row["summary"] = summary_text
        if record.get("aliases"):
            row["aliases"] = list(record["aliases"])
        if "external_id" in record:
            row["externalId"] = record["external_id"]
        return row

    def _group_page(self, match: str, person_id: str | None, limit: int, offset: int) -> dict[str, Any]:
        validate_page(limit, offset)
        if not isinstance(match, str):
            raise ValueError("Укажите фрагмент названия группы.")
        term = match.strip().casefold()
        rows = []
        with storage.vault_lock(self.root, write=False):
            for path, _, record, _ in self.groups():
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

    def list(self, match: str = "", limit: int = 20, offset: int = 0) -> dict[str, Any]:
        return self._group_page(match, None, limit, offset)

    def for_person(self, person_id: str, *, match: str = "", limit: int = 20, offset: int = 0) -> dict[str, Any]:
        return self._group_page(match, require_text(person_id, "ID человека"), limit, offset)

    def show(self, identifier: str, *, limit: int = 20, offset: int = 0) -> dict[str, Any]:
        validate_page(limit, offset)
        with storage.vault_lock(self.root, write=False):
            path, _, record, _ = self.group_record(identifier)
            return self.group_detail(path, record, limit, offset)

    def group_detail(self, path: Path, record: Record, limit: int = 20, offset: int = 0) -> dict[str, Any]:
        links, _ = read_group_links(self.root, path, record)
        leads_map, _ = read_group_leads(self.root, path, record)
        parent_id, parent_idx, _, _ = read_group_parent(self.root, path, record)
        page = brief.page(links.values(), limit, offset)
        wanted = {key for key, _ in page["items"]} | set(leads_map.keys())
        people_by_id = {r["id"]: self.people.summary(p, r) for p, _, r in self.people.cards(self.people.paths(wanted))
                        if r["id"] in wanted} if wanted else {}
        members = [{**people_by_id.get(key, missing_entity(key)), "line": record["body_start"] + max(i, 0)}
                   for key, i in page["items"]]
        leads = [{**people_by_id.get(key, missing_entity(key)), "line": record["body_start"] + max(i, 0)}
                 for key, i in leads_map.values()]
        parent_info: TeamParentInfo | None = None
        if parent_id is not None:
            p_line = (record["body_start"] + parent_idx) if parent_idx is not None and parent_idx >= 0 else None
            try:
                p_path, _, p_rec, _ = self.group_record(parent_id)
                parent_info = {
                    "id": p_rec["id"],
                    "name": p_rec["title"],
                    "path": p_path.relative_to(self.root).as_posix(),
                }
                if p_line is not None:
                    parent_info["line"] = p_line
            except FileNotFoundError:
                parent_info = {
                    "id": parent_id,
                    "name": None,
                    "path": None,
                    "missing": True,
                }
                if p_line is not None:
                    parent_info["line"] = p_line
        base_summary = self._group_summary(path, record)
        detail: GroupDetailResult = {
            "id": base_summary["id"],
            "name": base_summary["name"],
            "path": base_summary["path"],
            "status": base_summary["status"],
            "parent": parent_info,
            "leads": leads,
            "revision": record["revision"],
            "members": members,
            "total": page["total"],
            "truncated": page["truncated"],
        }
        if "groupKind" in base_summary:
            detail["groupKind"] = base_summary["groupKind"]
        if "summary" in base_summary:
            detail["summary"] = base_summary["summary"]
        if "aliases" in base_summary:
            detail["aliases"] = base_summary["aliases"]
        if "externalId" in base_summary:
            detail["externalId"] = base_summary["externalId"]
        return cast("dict[str, Any]", detail)

    def member_link(self, row: Mapping[str, Any], directory: Path) -> str:
        return storage.markdown_link(row["name"], self.root / row["path"], directory)

    def identity(self, kind: str, identifier: str) -> dict[str, Any]:
        if kind in ("person", "owner"):
            return self.person_summary(identifier)
        path, _, record, _ = self.group_record(identifier)
        return self.people.summary(path, record)

    def owner_profile(
        self, *, selected_team: str | None = None
    ) -> OwnerProfile:
        path = storage.inside_vault(self.root, OWNER_PROFILE_PATH)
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

    def link_fragment(self, relative: PurePath, start: int, end: int) -> str | None:
        """Expose one current link or shared profile/unit line from Owner.md, a team, or a person card."""
        with storage.vault_lock(self.root, write=False):
            if relative.as_posix() == OWNER_PROFILE_PATH:
                path, _, lines, refs, _ = self.owner_profile()
                links = [(kind, key, i) for kind, (key, i) in refs.items() if i >= 0]
                first, command = 1, "owner-context"
                extra_lines: dict[int, str] = {}
            elif (relative.parts[:1] == ("People",) and relative.suffix.lower() == ".md"
                  and all(not part.startswith(".") for part in relative.parts)):
                path = storage.inside_vault(self.root, relative)
                if not path.is_file():
                    return None
                raw_bytes = path.read_bytes()
                try:
                    record, _ = storage.parse_record(path, raw_bytes, kinds=TEAM_KINDS)
                except storage.UnmanagedMarkdown:
                    # Check if this is a canonical person card with shared YAML or ## Руководитель line.
                    try:
                        p_record, _ = storage.parse_record(path, raw_bytes, kinds={"person"})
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
                for key in TEAM_HEADER_SHARED_KEYS:
                    line_no = field_lines.get(key)
                    if line_no and 1 <= line_no <= len(raw_lines):
                        if key == "aliases" and not record.get("aliases"):
                            continue
                        if key == "group_kind" and not record.get("group_kind"):
                            continue
                        if key == "status" and not record.get("status"):
                            continue
                        extra_lines[line_no] = raw_lines[line_no - 1].rstrip()
                sum_win = link_sections.section_window(lines, SUMMARY_HEADING)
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
                    marker_match = link_marker(raw, kind)
                    try:
                        target = self.identity(kind, identifier)
                    except FileNotFoundError:
                        return marker_match[0] if marker_match else identifier
                    link = self.member_link(target, path.parent)
                    if marker_match:
                        full = link + " " + marker_match[0]
                        return full if full in raw else marker_match[0]
                    return link if link in raw else identifier
            if start == end and start in extra_lines:
                return extra_lines[start]
            raise ValueError(f"Укажите одну строку текущей связи. Актуальные номера возвращает {command}.")

    def snapshot_from_disk(self) -> Snapshot:
        """Read lightweight shared-only people_map and teams_map from disk (no facts or personal notes)."""
        paths = tuple(self.people.paths())
        person_paths: set[Path] = set()
        people_map: dict[str, PersonSnapshotRow] = {}
        for path, _, record in self.people.cards(paths, warnings=[]):
            person_paths.add(path)
            mgr_id, _, _ = people.read_person_manager(self.root, path, record)
            summary = self.people.summary(path, record)
            people_map[record["id"]] = cast(PersonSnapshotRow, {
                **summary,
                "aliases": list(record.get("aliases") or ()),
                "managerId": mgr_id,
            })
        teams_map: dict[str, TeamSnapshotRow] = {}
        # A pending transaction can restore a different card at the same path.
        if (self.root / storage.PENDING_JOURNAL).exists():
            person_paths.clear()
        for path, _, record, _ in self._groups(p for p in paths if p not in person_paths):
            with state_store.read_snapshot():
                parent_id, _, _, _ = read_group_parent(self.root, path, record)
                leads, _ = read_group_leads(self.root, path, record)
                members, _ = read_group_links(self.root, path, record)
                group_sum = self._group_summary(path, record)
            teams_map[record["id"]] = cast(TeamSnapshotRow, {
                **group_sum,
                "aliases": list(record.get("aliases") or ()),
                "parentId": parent_id,
                "leadIds": list(leads.keys()),
                "memberIds": list(members.keys()),
            })
        return people_map, teams_map

    def context(self, *, limit: int = 10, offset: int = 0, snapshot: Snapshot | None = None) -> dict[str, Any]:
        validate_page(limit, offset)
        with storage.vault_lock(self.root, write=False):
            _, data, _, refs, _ = self.owner_profile()
            return self.context_view(data, refs, limit, offset, snapshot=snapshot)

    def context_view(
        self, data: bytes | None, refs: Links, limit: int = 10, offset: int = 0,
        *, state_bytes: object = state_store.UNSET, snapshot: Snapshot | None = None,
    ) -> dict[str, Any]:
        md_rev = hashlib.sha256(data or b"").hexdigest()
        eff_rev = state_store.effective_revision(self.root, "owner", "profile", md_rev, state_bytes=state_bytes)
        result: dict[str, Any] = {
            "path": OWNER_PROFILE_PATH,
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
                        p = dict(snapshot[0][identifier])
                        result[key] = {k: p[k] for k in ("id", "name", "path", "placement", "status", "role", "focus", "contacts", "externalId") if k in p}
                    else:
                        result[key] = self.person_summary(identifier)
                    owner_id = identifier
                else:
                    group = self.show(identifier, limit=limit, offset=offset)
                    t_brief = {k: group[k] for k in ("id", "name", "path", "groupKind", "status", "summary") if k in group}
                    result[key] = t_brief
                    result.update({k: group[k] for k in ("members", "total", "truncated")})
                    team_id = identifier
            except FileNotFoundError:
                result[key] = missing_entity(identifier)
        if owner_id is not None or team_id is not None:
            try:
                people_map, teams_map = snapshot if snapshot is not None else self.snapshot_from_disk()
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

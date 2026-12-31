"""Read-only projections for the search index, independent of the indexed org graph."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Iterator

from ..core import link_sections, state_store, storage
from . import team_links
from .contracts import IndexOrgMeta
from .people import MANAGER_HEADING, People, person_placement, read_person_manager


_PARENT_LABEL = team_links.PARENT_HEADING.removeprefix("## ")
_LEADS_LABEL = team_links.LEADS_HEADING.removeprefix("## ")
_ROSTER_LABEL = team_links.ROSTER_HEADING.removeprefix("## ")


def link_dependents(
    root: Path,
    changed: Iterable[tuple[str, str | None, str | None]],
    unchanged: Iterable[tuple[str, str | None]],
) -> Iterator[str]:
    """Revisit potential inbound links when a target appears, disappears or changes ID.

    The index holds resolved IDs, so it cannot identify a previously broken link.
    Reuse the Markdown resolver's header lookup and include unresolved sections.
    Only the people domain inspects the cards, returning paths without any content.
    """
    for path, kind, identifier in changed:
        if kind not in ("person", "team") or not identifier:
            break
        if link_sections.read_card_id(root, path, (kind,)) != identifier:
            break
    else:
        return
    manager = MANAGER_HEADING.encode()
    for path, kind in unchanged:
        if kind == "person":
            # Only the manager section can resolve a relative link on a person.
            # A state-only manager already has a stable ID.
            try:
                if manager not in storage.inside_vault(root, path).read_bytes():
                    continue
            except OSError:
                pass  # Let the normal indexer record an unreadable card.
        yield path


def index_record(
    root: Path, path: Path, skipped: list[Path]
) -> tuple[dict[str, Any] | None, Iterable[dict[str, Any]]]:
    """Use the same validated facts and explicit team links as the directory."""
    try:
        raw_bytes = path.read_bytes()
    except OSError:
        return None, ()
    try:
        team_rec, _ = storage.parse_record(path, raw_bytes, kinds=team_links.TEAM_KINDS)
    except storage.UnmanagedMarkdown:
        team_rec = None
    except ValueError:
        team_rec = None
    if team_rec is not None:
        try:
            state_store.apply_revision(root, team_rec)
            summary_text, sum_win = team_links.read_group_summary(root, team_rec)
            parent_id, parent_idx, _, _ = team_links.read_group_parent(root, path, team_rec)
            leads, _ = team_links.read_group_leads(root, path, team_rec)
            members, _ = team_links.read_group_links(root, path, team_rec)
        except (ValueError, OSError):
            return None, ()
        body_lines = team_rec["body"].splitlines()
        base = team_rec["body_start"]
        summary_lines = []
        if sum_win is not None:
            _, b_start, b_end = sum_win
            for idx in range(b_start, b_end):
                if body_lines[idx].strip():
                    summary_lines.append((base + idx, body_lines[idx].strip()))
        link_lines = []
        if parent_id is not None and parent_idx is not None and parent_idx >= 0:
            link_lines.append((_PARENT_LABEL, base + parent_idx))
        for _, idx in leads.values():
            if idx >= 0:
                link_lines.append((_LEADS_LABEL, base + idx))
        for _, idx in members.values():
            if idx >= 0:
                link_lines.append((_ROSTER_LABEL, base + idx))
        team_rec["raw"] = raw_bytes.decode("utf-8")
        team: dict[str, Any] = dict(team_rec)
        org_meta: IndexOrgMeta = {
            "summary": summary_text,
            "parentId": parent_id,
            "leadIds": list(leads.keys()),
            "memberIds": list(members.keys()),
            "summaryLines": summary_lines,
            "linkLines": link_lines,
        }
        team["_org_meta"] = org_meta
        return team, ()
    card = next(People(root).fact_cards((path,), skipped=skipped.append), None)
    if card is None:
        return None, ()
    _, person, facts = card
    record = dict(person)
    record["_skipped"] = bool(skipped)
    if not skipped:
        record["raw"] = raw_bytes.decode("utf-8")
        record["_placement"] = person_placement(root, path)
        try:
            mgr_id, _, _ = read_person_manager(root, path, record)
        except ValueError:
            mgr_id = None
        record["_manager_id"] = mgr_id
    return record, facts

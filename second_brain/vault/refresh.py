"""One vault-wide pass over supported summaries and sourced histories."""

from __future__ import annotations

from pathlib import Path
import sqlite3

from .workspace import Workspace
from ..core import brief, storage
from ..search import api as search
from ..people.api import refresh_people
from ..planning.api import refresh_planning
from ..projects.api import refresh_projects


def _other_cards(root: Path, issues: list[dict[str, str]]) -> dict[str, int]:
    """Count source cards and historical snapshots that have no generated summary."""
    cards = dict.fromkeys(("direction", "note", "group", "okr", "weeklyReview"), 0)
    for folders, kinds in (
        (storage.KINDS.values(), {"direction": "direction", "note": "note"}),
        (("People",), {"team": "group"}),
        (("Plans/OKR",), {"objective": "okr", "key_result": "okr"}),
        (("Reports",), {"weekly_review": "weeklyReview"}),
    ):
        seen: dict[str, str] = {}
        for path in storage.iter_markdown_paths(root, folders=folders):
            relative = path.relative_to(root).as_posix()
            try:
                record, _ = storage.parse_record(path, path.read_bytes(), kinds=kinds)
            except storage.UnmanagedMarkdown:
                continue
            except (ValueError, OSError) as error:
                issues.append({"path": relative, "reason": str(error)})
                continue
            identifier = record["id"]
            cards[kinds[record["type"]]] += 1
            if identifier in seen:
                issues.append({"path": relative, "reason": "ID совпадает с " + seen[identifier]})
            else:
                seen[identifier] = relative
    return cards


def refresh_all(root: Path | str, *, limit: int = brief.DEFAULT_LIMIT, offset: int = 0) -> dict[str, object]:
    root = Workspace(root).root
    issues: list[dict[str, str]] = []
    with storage.write_lock(root):
        cards = _other_cards(root, issues)
        projects = refresh_projects(root)
        work = refresh_planning(root)
        people = refresh_people(root)
        try:
            rebuilt = search.refresh_index(root)
        except (ValueError, OSError, sqlite3.Error) as error:
            issues.append({"path": ".second-brain/search.sqlite3", "reason": str(error)})
            rebuilt = False

    cards.update(project=projects["examined"], task=work["examined"], plan=work["plans"], person=people["examined"])
    issues.extend(projects["issues"])
    issues.extend(work.pop("issues", []))
    issues.extend(people.pop("issues", []))
    changes = {"projects": {key: value for key, value in projects.items() if key != "issues"},
               "work": work, "people": people}
    # The inventory and the evidence pass can encounter the same invalid card.
    unique = {(issue["path"], issue["reason"]): issue for issue in issues}
    page = brief.page(unique.values(), limit, offset)
    for issue in page["items"]:
        brief.clip_fields(issue, ("reason",))
    return {
        "cards": cards, "totalCards": sum(cards.values()),
        "changedCards": projects["changed"] + work["changed"] + people["changed"],
        "eventsAdded": projects["eventsAdded"] + work["eventsAdded"],
        "summariesUpdated": projects["summariesUpdated"] + work["summariesUpdated"],
        "personHistoryAdded": people["historyAdded"],
        "details": changes, "issues": page,
        "indexRebuilt": rebuilt,
    }

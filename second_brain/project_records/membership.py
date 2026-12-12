"""Read explicitly included projects from a plan, including legacy Markdown links."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Mapping

from ..core import link_sections, state_store, storage


PROJECTS_MARKERS = ("<!-- plan-projects -->", "<!-- /plan-projects -->")
PROJECTS_HEADING = "## Проекты плана"


def read_members(
    lines: list[str], *, root: Path | None = None, plan: Mapping[str, Any] | None = None,
    card_path: Path | None = None,
) -> tuple[Mapping[str, tuple[int, str | re.Match[str] | None]], tuple[int, int] | tuple[int, int, int] | None]:
    joined = "".join(lines) if lines and lines[0].endswith(("\n", "\r")) else "\n".join(lines)
    if PROJECTS_MARKERS[0] in joined or PROJECTS_MARKERS[1] in joined or "<!-- project-id:" in joined:
        return link_sections.connections(lines, PROJECTS_MARKERS, "project", location="плане")
    cpath = Path(card_path) if card_path is not None else (
        Path(plan["_path"]) if isinstance(plan, dict) and plan.get("_path") else None
    )
    state_items = None
    if root is not None and isinstance(plan, dict) and plan.get("id"):
        present, raw = state_store.get_domain(root, "plan", plan["id"], "includedProjects")
        if present:
            state_items = raw
    if root is not None and cpath is not None:
        rows, window = link_sections.read_clean_bullet_links(
            Path(root),
            cpath,
            lines,
            PROJECTS_HEADING,
            allowed_kinds=("project",),
            target_prefixes=("Projects/",),
            state_items=state_items,
            location="плане",
        )
        if window is not None:
            return rows, window
    if isinstance(state_items, list) and state_items:
        return {
            item["id"]: (-1, item.get("path"))
            for item in state_items
            if isinstance(item, dict) and item.get("id")
        }, None
    return {}, None


def included_projects(
    root: Path, plan: Mapping[str, Any], projects: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    identifiers, _ = read_members(plan["body"].splitlines(), root=root, plan=plan)
    if not identifiers:
        return []
    if projects is None:
        projects = {r["id"]: r for r in storage.record_headers(root, ("project",), identifiers)}
    return [{"id": key, "title": projects.get(key, {}).get("title"),
             "direction": projects.get(key, {}).get("direction")} for key in identifiers]

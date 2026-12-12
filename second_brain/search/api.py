"""Public facade for the search domain."""

from __future__ import annotations

from .line_reader import validate_read_path as validate_read_path
from .query import (
    ProjectEntrySources as ProjectEntrySources,
    WorkspaceQuery as WorkspaceQuery,
)
from .relation_map import RelationMap as RelationMap
from .search import (
    HISTORY_MODES as HISTORY_MODES,
    MATCH_MODES as MATCH_MODES,
    UNIFIED_SCOPES as UNIFIED_SCOPES,
    fragment as fragment,
    read_lines as read_lines,
    rebuild as rebuild,
    refresh_index as refresh_index,
    search as search,
    unified_search as unified_search,
    unified_search_page as unified_search_page,
    visible_body_lines as visible_body_lines,
)
from .search_index import (
    find as find,
    optional as optional,
    records as records,
)

__all__ = [
    "validate_read_path",
    "HISTORY_MODES",
    "MATCH_MODES",
    "ProjectEntrySources",
    "RelationMap",
    "UNIFIED_SCOPES",
    "WorkspaceQuery",
    "find",
    "fragment",
    "optional",
    "read_lines",
    "rebuild",
    "records",
    "refresh_index",
    "search",
    "unified_search",
    "unified_search_page",
    "visible_body_lines",
]

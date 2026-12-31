"""Public facade for the search domain."""

from __future__ import annotations

from .line_reader import MAX_READ_LINES as MAX_READ_LINES
from .line_reader import READ_MD_FOLDERS as READ_MD_FOLDERS
from .line_reader import validate_read_path as validate_read_path
from .line_reader import document_text as document_text
from .source_visibility import PRIVATE_MARKER as PRIVATE_MARKER, private_source_lines as private_source_lines
from .query import (
    ProjectEntrySources as ProjectEntrySources,
    WorkspaceQuery as WorkspaceQuery,
)
from .relation_map import RelationMap as RelationMap
from .query_parser import snippet_match as snippet_match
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
    "MAX_READ_LINES",
    "READ_MD_FOLDERS",
    "document_text",
    "validate_read_path",
    "private_source_lines",
    "PRIVATE_MARKER",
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
    "snippet_match",
    "unified_search",
    "unified_search_page",
    "visible_body_lines",
]

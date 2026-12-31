"""Public facade for the people domain."""

from __future__ import annotations

from .org_graph import build_server_instructions as build_server_instructions
from .org_graph import list_people as list_people
from .org_graph import org_chain as org_chain
from .org_graph import org_tree as org_tree
from .org_graph import owner_anchor as owner_anchor
from .org_graph import owner_context as owner_context
from .org_sync import org_sync as org_sync
from .people import MANAGER_HEADING as MANAGER_HEADING
from .people import PERSON_EDIT_FIELDS as PERSON_EDIT_FIELDS
from .people import PLACEMENTS as PLACEMENTS
from .people import People as People
from .people import person_placement as person_placement
from .people import read_person_manager as read_person_manager
from .people_facts import FACT_KINDS as FACT_KINDS
from .people_facts import FACT_MARKER as FACT_MARKER
from .people_facts import VERSION_MARKER as VERSION_MARKER
from .people_facts import fact_id as fact_id
from .people_facts import format_clean_fact_block as format_clean_fact_block
from .people_facts import format_marker as format_marker
from .people_facts import insert_fact_into_section as insert_fact_into_section
from .people_facts import is_single_line as is_single_line
from .people_facts import load_state_facts as load_state_facts
from .people_facts import parse_facts as parse_facts
from .people_facts import parse_markup as parse_markup
from .people_facts import selected_id as selected_id
from .refresh_people import refresh_people as refresh_people
from .target_lookup import PeopleTargetIndex as PeopleTargetIndex
from .target_lookup import index_people_targets as index_people_targets
from .target_lookup import resolve_context_target as resolve_context_target
from .target_lookup import resolve_context_target_title as resolve_context_target_title
from .target_lookup import resolve_indexed_context_target as resolve_indexed_context_target
from .teams import CONTEXT_MARKERS as CONTEXT_MARKERS
from .teams import LEADS_HEADING as LEADS_HEADING
from .teams import OWNER_PROFILE_PATH as OWNER_PROFILE_PATH
from .teams import PARENT_HEADING as PARENT_HEADING
from .teams import ROSTER_MARKERS as ROSTER_MARKERS
from .teams import TEAM_EDIT_FIELDS as TEAM_EDIT_FIELDS
from .teams import TEAM_KINDS as TEAM_KINDS
from .teams import Teams as Teams
from .teams import check_parent_cycle as check_parent_cycle
from .teams import check_revision as check_revision
from .teams import ensure_section as ensure_section
from .teams import identity_link as identity_link
from .teams import link_marker as link_marker
from .teams import link_sections as link_sections
from .teams import marker_bounds as marker_bounds
from .teams import read_group_leads as read_group_leads
from .teams import read_group_links as read_group_links
from .teams import read_group_parent as read_group_parent
from .teams import read_group_summary as read_group_summary
from .teams import read_owner_links as read_owner_links
from .teams import remove_marked_link as remove_marked_link
from .teams import require_revision as require_revision
from .teams import strip_legacy_owner_markers as strip_legacy_owner_markers
from .teams import strip_legacy_team_markers as strip_legacy_team_markers
from .visibility_api import indexed_private_refs as indexed_private_refs
from .visibility_api import private_fact_lines as private_fact_lines
from .visibility_api import require_shared_sources as require_shared_sources
from .visibility_api import resolve_event_source as resolve_event_source

__all__ = [
    "CONTEXT_MARKERS",
    "FACT_KINDS",
    "FACT_MARKER",
    "LEADS_HEADING",
    "MANAGER_HEADING",
    "OWNER_PROFILE_PATH",
    "PARENT_HEADING",
    "PERSON_EDIT_FIELDS",
    "PLACEMENTS",
    "People",
    "PeopleTargetIndex",
    "ROSTER_MARKERS",
    "TEAM_EDIT_FIELDS",
    "TEAM_KINDS",
    "Teams",
    "VERSION_MARKER",
    "build_server_instructions",
    "check_parent_cycle",
    "check_revision",
    "ensure_section",
    "fact_id",
    "format_clean_fact_block",
    "format_marker",
    "identity_link",
    "index_people_targets",
    "indexed_private_refs",
    "insert_fact_into_section",
    "is_single_line",
    "link_marker",
    "link_sections",
    "list_people",
    "load_state_facts",
    "marker_bounds",
    "org_chain",
    "org_sync",
    "org_tree",
    "owner_anchor",
    "owner_context",
    "parse_facts",
    "parse_markup",
    "person_placement",
    "private_fact_lines",
    "read_group_leads",
    "read_group_links",
    "read_group_parent",
    "read_group_summary",
    "read_owner_links",
    "read_person_manager",
    "refresh_people",
    "remove_marked_link",
    "require_revision",
    "require_shared_sources",
    "resolve_context_target",
    "resolve_context_target_title",
    "resolve_event_source",
    "resolve_indexed_context_target",
    "selected_id",
    "strip_legacy_owner_markers",
    "strip_legacy_team_markers",
]

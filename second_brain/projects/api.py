"""Public facade for the projects domain."""

from __future__ import annotations

from ..core.project_layout import COMPACT_ENTRY_MARKER as COMPACT_ENTRY_MARKER
from ..core.project_layout import ENTRY_MARKER as ENTRY_MARKER
from ..core.project_layout import entry_digest as entry_digest
from ..core.project_layout import parse_layout as parse_layout
from ..project_records.api import ProjectFeedback as ProjectFeedback
from ..project_records.api import redact_card as redact_card
from .card_api import PROJECT_STATE_KEYS as PROJECT_STATE_KEYS
from .cascade_close import close_with_cascade as close_with_cascade
from .cascade_close import plan_close_with_cascade as plan_close_with_cascade
from .cascade_close import resolve_item as resolve_item
from .direction_analytics import period_events as period_events
from .direction_analytics import person_review_packet as person_review_packet
from .direction_analytics import unpackaged_activity as unpackaged_activity
from .direction_analytics import work_suggestions as work_suggestions
from .direction_overview import direction_overview as direction_overview
from .direction_overview import is_closed_project_status as is_closed_project_status
from .direction_overview import project_status_group as project_status_group
from .event_dates import set_event_date as set_event_date
from .event_split import split_event as split_event
from .project_activity import ProjectActivity as ProjectActivity
from .project_gantt import ProjectGantt as ProjectGantt
from .project_membership import ProjectMembership as ProjectMembership
from .project_membership import read_members as read_members
from .project_updates import archived_events as archived_events
from .project_updates import close_desk as close_desk
from .project_updates import load_entries_state as load_entries_state
from .project_updates import load_stream_card as load_stream_card
from .project_updates import read_updates as read_updates
from .project_updates import validate_entry_text as validate_entry_text
from .project_updates import verify_source as verify_source
from .project_updates import write_update as write_update
from .refresh_projects import refresh_projects as refresh_projects

from .refresh_projects import validate_state as validate_state

__all__ = [
    "validate_state",
    "COMPACT_ENTRY_MARKER",
    "ENTRY_MARKER",
    "PROJECT_STATE_KEYS",
    "ProjectActivity",
    "ProjectFeedback",
    "ProjectGantt",
    "ProjectMembership",
    "archived_events",
    "close_desk",
    "close_with_cascade",
    "direction_overview",
    "entry_digest",
    "is_closed_project_status",
    "load_entries_state",
    "load_stream_card",
    "parse_layout",
    "period_events",
    "person_review_packet",
    "plan_close_with_cascade",
    "project_status_group",
    "read_members",
    "read_updates",
    "redact_card",
    "refresh_projects",
    "resolve_item",
    "set_event_date",
    "split_event",
    "unpackaged_activity",
    "validate_entry_text",
    "verify_source",
    "work_suggestions",
    "write_update",
]

"""Public facade for pure lower-level core primitives (zero non-core dependencies)."""

from __future__ import annotations

from .brief import DEFAULT_LIMIT as DEFAULT_LIMIT
from .brief import EXCERPT_LENGTH as EXCERPT_LENGTH
from .brief import MAX_LIMIT as MAX_LIMIT
from .brief import clip_fields as clip_fields
from .brief import named_card as named_card
from .brief import offset as offset
from .brief import overview as overview
from .brief import owner_context as owner_context
from .brief import page as page
from .brief import record as record
from .brief import result_limit as result_limit
from .environment_notes import NOTE_MARKERS as NOTE_MARKERS
from .environment_notes import SOURCE_KEY_PATTERN as SOURCE_KEY_PATTERN
from .environment_notes import note_references as note_references
from .environment_notes import note_role as note_role
from .environment_notes import parse_note as parse_note
from .fs_ops import ConflictError as ConflictError
from .fs_ops import UnmanagedMarkdown as UnmanagedMarkdown
from .fs_ops import UnsupportedSchema as UnsupportedSchema
from .fs_ops import inside_vault as inside_vault
from .fs_ops import is_personalization_path as is_personalization_path
from .fs_ops import PENDING_JOURNAL as PENDING_JOURNAL
from .fs_ops import vault_lock as vault_lock
from .import_files import read_import_text as read_import_text, require_import_scope as require_import_scope
from .markdown_sections import fenced_lines as fenced_lines
from .markdown_sections import headings as headings
from .markdown_sections import prose_lines as prose_lines
from .plan_transaction import previous_versions as previous_versions
from .plan_transaction import publish as publish
from .plan_transaction import recover as recover
from .state_store import apply_revision as apply_revision
from .state_store import effective_revision as effective_revision
from .state_store import get_domain as get_domain
from .state_store import read_bytes as read_bytes
from .state_store import read_state as read_state
from .state_store import state_path as state_path
from .state_store import write_domain as write_domain
from .state_store import write_domains as write_domains
from .storage import GROUP_KINDS as GROUP_KINDS
from .storage import KINDS as KINDS
from .storage import PERSON_STATUSES as PERSON_STATUSES
from .storage import TEAM_STATUSES as TEAM_STATUSES
from .storage import create as create
from .storage import direction_headers as direction_headers
from .storage import edit as edit
from .storage import find_record as find_record
from .storage import initialize as initialize
from .storage import iter_markdown_paths as iter_markdown_paths
from .storage import iter_records as iter_records
from .storage import parse_record as parse_record
from .storage import patch_header as patch_header
from .storage import read_record as read_record
from .storage import record_headers as record_headers
from .storage import replace_bytes as replace_bytes
from .storage import update as update
from .storage import vault_language as vault_language
from .storage import write_lock as write_lock
from .text_utils import normalize as normalize
from .text_utils import word_stems as word_stems
from .types import Citation as Citation
from .types import DirectionRecord as DirectionRecord
from .types import EvidenceRef as EvidenceRef
from .types import HistoryMode as HistoryMode
from .types import PlanRow as PlanRow
from .types import PrivacyMode as PrivacyMode
from .types import ProjectRecord as ProjectRecord
from .types import Record as Record
from .types import Resolution as Resolution
from .types import SearchHit as SearchHit
from .types import SearchScope as SearchScope
from .types import StateDocument as StateDocument
from .types import TaskRecord as TaskRecord

__all__ = [
    "Citation",
    "ConflictError",
    "DEFAULT_LIMIT",
    "DirectionRecord",
    "EXCERPT_LENGTH",
    "EvidenceRef",
    "GROUP_KINDS",
    "HistoryMode",
    "KINDS",
    "MAX_LIMIT",
    "NOTE_MARKERS",
    "SOURCE_KEY_PATTERN",
    "note_references",
    "note_role",
    "parse_note",
    "PERSON_STATUSES",
    "PENDING_JOURNAL",
    "PlanRow",
    "PrivacyMode",
    "ProjectRecord",
    "Record",
    "Resolution",
    "SearchHit",
    "SearchScope",
    "StateDocument",
    "TEAM_STATUSES",
    "TaskRecord",
    "UnmanagedMarkdown",
    "UnsupportedSchema",
    "apply_revision",
    "clip_fields",
    "create",
    "direction_headers",
    "edit",
    "effective_revision",
    "fenced_lines",
    "find_record",
    "get_domain",
    "headings",
    "initialize",
    "inside_vault",
    "read_import_text", "require_import_scope",
    "is_personalization_path",
    "iter_markdown_paths",
    "iter_records",
    "named_card",
    "normalize",
    "offset",
    "overview",
    "owner_context",
    "page",
    "parse_record",
    "patch_header",
    "previous_versions",
    "prose_lines",
    "publish",
    "read_bytes",
    "read_record",
    "read_state",
    "record",
    "record_headers",
    "replace_bytes",
    "result_limit",
    "state_path",
    "update",
    "vault_language",
    "vault_lock",
    "word_stems",
    "write_domain",
    "write_domains",
    "write_lock",
]

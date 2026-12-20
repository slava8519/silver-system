"""Public facade for the vault domain."""

from __future__ import annotations

from .history_recovery import history_operation as history_operation
from .attention import overview_attention as overview_attention
from ..inbox.receipts_api import check_after_intake as check_after_intake
from .environments import source_contexts as source_contexts
from .history_archive import rotate as rotate
from .lifecycle import archive_record as archive_record
from .lifecycle import delete_record as delete_record
from .lifecycle import find_references as find_references
from .lifecycle import merge_people as merge_people
from .lifecycle import promote_to_project as promote_to_project
from .lifecycle import rename_record as rename_record
from .lifecycle.attribution import correct_promotion_author as correct_promotion_author
from .lifecycle.attribution import link_promotion_copy as link_promotion_copy
from .ops_cascade import close_with_cascade as close_with_cascade
from .ops_recovery import OpLogOutcomeUnknownError as OpLogOutcomeUnknownError
from .ops_recovery import OpLogStorageUnavailableError as OpLogStorageUnavailableError
from .ops_recovery import OpLogVisibilityError as OpLogVisibilityError
from .ops_recovery import ops_recover as ops_recover
from .ops_undo import ops_detach as ops_detach
from .ops_undo import ops_gc as ops_gc
from .ops_undo import ops_list as ops_list
from .ops_undo import ops_show as ops_show
from .ops_undo import ops_undo as ops_undo
from .ops_visibility import VaultVisibilityPolicy as VaultVisibilityPolicy
from .refresh import refresh_all as refresh_all
from .skills_install import install_skills as install_skills
from .vault_check import check_vault as check_vault
from .workspace import Workspace as Workspace

__all__ = [
    "OpLogOutcomeUnknownError",
    "OpLogStorageUnavailableError",
    "OpLogVisibilityError",
    "VaultVisibilityPolicy",
    "Workspace",
    "history_operation",
    "archive_record",
    "check_after_intake",
    "check_vault",
    "close_with_cascade",
    "correct_promotion_author",
    "delete_record",
    "find_references",
    "install_skills",
    "link_promotion_copy",
    "merge_people",
    "ops_detach",
    "ops_gc",
    "ops_list",
    "ops_recover",
    "ops_show",
    "ops_undo",
    "overview_attention",
    "promote_to_project",
    "refresh_all",
    "rename_record",
    "rotate",
    "source_contexts",
]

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
from .refresh import refresh_all as refresh_all
from .skills_install import install_skills as install_skills
from .vault_check import check_vault as check_vault
from .workspace import Workspace as Workspace

__all__ = [
    "Workspace",
    "history_operation",
    "archive_record",
    "check_after_intake",
    "check_vault",
    "correct_promotion_author",
    "delete_record",
    "find_references",
    "install_skills",
    "link_promotion_copy",
    "merge_people",
    "overview_attention",
    "promote_to_project",
    "refresh_all",
    "rename_record",
    "rotate",
    "source_contexts",
]

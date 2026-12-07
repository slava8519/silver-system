"""Safe lifecycle operations for managed vault cards and canonical people records."""

from __future__ import annotations

from .archive_delete import archive_record, delete_record
from .people_merge import merge_people
from .promote import promote_to_project
from .references import find_references
from .rename_move import rename_record


__all__ = [
    "archive_record",
    "delete_record",
    "find_references",
    "merge_people",
    "promote_to_project",
    "rename_record",
]

"""Private excerpts in manual receipts and the journal of a running review."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from ..people.visibility_api import private_fact_lines
from ..core.receipts import (
    private_excerpts as private_excerpts, quotes_overlap as quotes_overlap, require_public_quote as require_public_quote,
)
from . import inbox_core


def private_receipt_lines(root: Path, source_id: str) -> set[int]:
    """Return original line numbers only, including pending and legacy private excerpts."""
    if not isinstance(source_id, str) or not re.fullmatch(r"[a-f0-9]{64}", source_id):
        raise ValueError("Укажите ID оригинала.")
    raw = inbox_core.receipt_bytes(inbox_core.receipt_path(root, source_id), source_id)
    jobs, _ = inbox_core.read_journal(raw, source_id, root=root)
    return set(private_excerpts(raw, jobs))


def private_source_lines(root: Path, source_id: str, *, cache: dict[Path, Any] | None = None) -> set[int]:
    """Receipt visibility and current facts may differ after an interrupted import."""
    protected = private_receipt_lines(root, source_id)
    protected.update(private_fact_lines(root, source_id, cache=cache))
    return protected


def response_mask(root: Path, source_id: str) -> set[int] | None:
    """A read failure after a commit must hide quotes without turning success into a retry."""
    try:
        return private_source_lines(root, source_id)
    except (ValueError, OSError):
        return None


def visible_step(step: dict[str, Any], protected: set[int] | None) -> dict[str, Any]:
    """Keep replay identifiers and coordinates without publishing personal text."""
    if protected is not None and step["line"] not in protected:
        return step
    fields = ("quote", "value", "reason", "clarification")
    return {**step, **{key: "[…]" for key in fields if key in step}, "redacted": True}

"""Public guard for writers linking original excerpts to shared records."""

from __future__ import annotations

from pathlib import Path
import sqlite3
from typing import Any, Mapping, Sequence

from ..catalog import api as catalog
from ..core import evidence, receipts, storage
from .people import People


def indexed_private_refs(db: sqlite3.Connection) -> dict[str, set[int]]:
    masked: dict[str, set[int]] = {}
    for row in db.execute("SELECT source_id, line FROM private_source_refs"):
        masked.setdefault(row[0], set()).add(row[1])
    return masked


def _person_refs(root: Path) -> dict[str, set[int]]:
    with catalog.optional(root) as db:
        if db is not None and not db.execute("SELECT 1 FROM documents WHERE person_warning=1 LIMIT 1").fetchone():
            return indexed_private_refs(db)
    masked: dict[str, set[int]] = {}
    for _, _, facts in People(root).fact_cards():
        for fact in facts:
            if fact["visibility"] == "personal":
                masked.setdefault(fact["sourceId"], set()).add(fact["line"])
    return masked


def private_fact_lines(root: Path, source_id: str, *, cache: dict[Path, Any] | None = None) -> set[int]:
    """Get private coordinates from current facts without returning the text."""
    key = root / "\0private-source-refs"
    refs = cache.get(key) if cache is not None else None
    if refs is None:
        refs = _person_refs(root)
        if cache is not None:
            cache[key] = refs
    return set(refs.get(source_id, ()))


def protect_fact_excerpts(root: Path, source_id: str, protected: dict[int, list[str]]) -> None:
    """Include facts from a manual card edit or a write interrupted before saving its receipt."""
    _collect_excerpts(root, {source_id: protected})


def _collect_excerpts(root: Path, protected: dict[str, dict[int, list[str]]]) -> None:
    for _, _, facts in People(root).fact_cards():
        for fact in facts:
            if fact["visibility"] == "personal" and fact["sourceId"] in protected:
                lines = protected[fact["sourceId"]]
                lines.setdefault(fact["line"], []).append(storage.markdown_label(fact["quote"]))


def require_shared_sources(root: Path, sources: Sequence[Mapping[str, Any]]) -> None:
    """Check current fact visibility even if a receipt is missing or predates a manual edit."""
    originals = [ref for ref in sources if evidence.is_original_path(ref["path"])]
    if not originals:
        return
    protected: dict[str, dict[int, list[str]]] = {ref["id"]: {} for ref in originals}
    _collect_excerpts(root, protected)
    cache: dict[Path, Any] = {}
    for ref in originals:
        if ref["line"] in protected.get(ref["id"], {}):
            # Recheck the exact bytes before allowing disjoint excerpts on a mixed line.
            source, text = evidence.verify_source_line(root, dict(ref), allow_originals=True, records=cache)
            receipts.require_public_quote(protected[source["id"]], source["line"], source["quote"], text)

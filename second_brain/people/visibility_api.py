"""Public guard for writers linking original excerpts to shared records."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
import sqlite3
from typing import Any, Iterator, Mapping, Sequence

from ..catalog import api as catalog
from ..core import evidence, receipts, storage
from ..core.types import EvidenceRef
from .people import People


@dataclass
class StagedSources:
    """Keep rehearsal evidence in memory, separate from the public staging directory."""

    root: Path
    stage: Path
    checked: dict[tuple[str, int, str], Mapping[str, Any]] = field(default_factory=dict, repr=False)
    excerpts: dict[str, dict[int, list[str]]] | None = field(default=None, repr=False)

    def recheck(self) -> None:
        """Check again immediately before publication, including any external edits."""
        require_shared_sources(self.root, list(self.checked.values()))


_staged: ContextVar[StagedSources | None] = ContextVar("staged_sources", default=None)


@contextmanager
def staged_visibility(root: Path, stage: Path) -> Iterator[StagedSources]:
    """Route nested writers' visibility checks to the live vault for this rehearsal only."""
    review = StagedSources(root, stage)
    token = _staged.set(review)
    try:
        yield review
    finally:
        _staged.reset(token)
        review.excerpts = None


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


def resolve_event_source(
    root: Path, reference: Mapping[str, Any], *, records: dict[Path, Any] | None = None, bind_section: bool = True,
) -> EvidenceRef:
    """Check current access before displaying a saved event or observation."""
    item = evidence.resolve_source(root, reference, records=records, allow_originals=True, bind_section=bind_section)
    if (evidence.is_original_path(item["path"])
            and item["line"] in private_fact_lines(root, item["id"], cache=records)):
        require_shared_sources(root, [item])
    return item


def protect_fact_excerpts(root: Path, source_id: str, protected: dict[int, list[str]]) -> None:
    """Include facts from a manual card edit or a write interrupted before saving its receipt."""
    _collect_excerpts(root, {source_id: protected})


def _collect_excerpts(root: Path, protected: dict[str, dict[int, list[str]]], *, all_sources: bool = False) -> None:
    for _, _, facts in People(root).fact_cards():
        for fact in facts:
            if fact["visibility"] == "personal" and (all_sources or fact["sourceId"] in protected):
                lines = protected.setdefault(fact["sourceId"], {})
                lines.setdefault(fact["line"], []).append(storage.markdown_label(fact["quote"]))


def require_shared_sources(root: Path, sources: Sequence[Mapping[str, Any]]) -> None:
    """Check current fact visibility even if a receipt is missing or predates a manual edit."""
    originals = [ref for ref in sources if evidence.is_original_path(ref["path"])]
    if not originals:
        return
    protected: dict[str, dict[int, list[str]]] = {ref["id"]: {} for ref in originals}
    review = _staged.get()
    if review is not None and review.stage != root:
        review = None
    if review is None:
        _collect_excerpts(root, protected)
    else:
        # A rehearsal may check hundreds of linked cards. Scan the live facts once.
        if review.excerpts is None:
            _collect_excerpts(review.root, protected, all_sources=True)
            review.excerpts = protected
        protected = review.excerpts
    cache: dict[Path, Any] = {}
    for ref in originals:
        if ref["line"] in protected.get(ref["id"], {}):
            # Recheck the exact bytes before allowing disjoint excerpts on a mixed line.
            source, text = evidence.verify_source_line(root, dict(ref), allow_originals=True, records=cache)
            receipts.require_public_quote(protected[source["id"]], source["line"], source["quote"], text)
    if review is not None:
        for ref in originals:
            review.checked[ref["id"], ref["line"], ref["quote"]] = dict(ref)

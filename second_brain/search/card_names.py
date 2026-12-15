"""Separate catalogue name matches from matching lines for interactive search."""

from __future__ import annotations

from heapq import nsmallest
import json
from pathlib import Path
import re
import sqlite3
from typing import Any, Iterator
import unicodedata

from ..core import state_store, storage
from ..core.api import NOTE_MARKERS
from ..core.text_utils import WORD_RE, normalize
from . import query_parser


def _candidate_terms(parsed: query_parser.ParsedQuery, literal: str) -> tuple[str, ...]:
    """One required substring per OR branch, without scanning repeated FTS lines."""
    terms = []
    for branch in parsed.branches:
        words = [word for phrase in branch.phrases for word in phrase]
        terms.append(max((*branch.stems, *words), key=len))
    return tuple(dict.fromkeys(terms)) or (literal,)


def _literal_pattern(term: str) -> re.Pattern[str]:
    # Keep infix name matches ("этап 2" in "Подэтап 2"), but never match
    # part of a number. Internal numeric tokens already have separators.
    words = WORD_RE.findall(term)
    left = r"(?<![^\W_])" if term[0].isdigit() and words[0].isdigit() else ""
    right = r"(?![^\W_])" if term[-1].isdigit() and words[-1].isdigit() else ""
    return re.compile(left + re.escape(term) + right)


def _matches(name: str, literal: re.Pattern[str], parsed: query_parser.ParsedQuery) -> bool:
    """Match one normalized name, preserving literal substrings and FTS token prefixes."""
    if literal.search(name):
        return True
    tokens = WORD_RE.findall(name)
    padded = " " + " ".join(tokens) + " "
    for branch in parsed.branches:
        if not all(" " + " ".join(phrase) + " " in padded for phrase in branch.phrases):
            continue
        if all(stem in tokens if stem.isdigit() else any(token.startswith(stem) for token in tokens)
               for stem in branch.stems):
            return True
    return False


def matching_cards(
    db: sqlite3.Connection, query: str, types: tuple[str, ...], limit: int, *,
    parsed: query_parser.ParsedQuery,
    directions: tuple[str, ...] | None = None, path: str | None = None, prefix: str | None = None,
) -> list[dict[str, Any]]:
    """Read only public card metadata in the full-text search transaction."""
    term = normalize(query.strip())
    allowed = tuple(kind for kind in types if kind in storage.KINDS)
    if not term or not allowed:
        return []
    rank_term = term[1:-1] if term.count('"') == 2 and term.startswith('"') and term.endswith('"') else term
    terms = _candidate_terms(parsed, term)
    literal = _literal_pattern(term)
    criteria = " OR ".join("instr(fold(d.title), ?) OR instr(d.alias_terms, ?)" for _ in terms)
    rows = db.execute(f"""
        SELECT d.path, d.id, d.type, d.title, d.aliases, d.direction,
               (SELECT CASE WHEN count(*)=1 THEN max(a.title) END FROM documents a
                WHERE a.type='direction' AND a.id=d.direction) AS directionTitle
        FROM documents d
        WHERE d.type IN ({",".join("?" for _ in allowed)})
          AND ({criteria})
          AND NOT EXISTS (
              SELECT 1 FROM documents other WHERE other.id=d.id AND other.key != d.key
                AND other.type IN ('note','direction','project'))
    """, (*allowed, *(value for value in terms for _ in range(2))))

    def candidates() -> Iterator[tuple[int, str, dict[str, Any]]]:
        for row in rows:
            scope = row["id"] if row["type"] == "direction" else row["direction"]
            if directions is not None and scope not in directions:
                continue
            relative = unicodedata.normalize("NFC", row["path"])
            if ((path is not None and relative != path)
                    or (prefix is not None and not relative.startswith(prefix + "/"))):
                continue
            # A match cannot straddle two aliases concatenated in the FTS column.
            aliases = json.loads(row["aliases"])
            matches = [a for a in aliases if _matches(normalize(a), literal, parsed)]
            title = normalize(row["title"])
            if not matches and not _matches(title, literal, parsed):
                continue
            exact = next((a for a in matches if rank_term == normalize(a)), None)
            markers = [a for a in aliases if a in NOTE_MARKERS]
            names = list(dict.fromkeys(markers + ([exact] if exact else matches[:1])))
            prefix_match = title.startswith(rank_term) or any(normalize(a).startswith(rank_term) for a in matches)
            rank = 0 if title == rank_term else 1 if exact else 2 if prefix_match else 3
            yield rank, relative, {**row, "aliases": names}

    return [card for _, _, card in nsmallest(limit, candidates(), key=lambda item: item[:2])]


def add_hit_revisions(root: Path, db: sqlite3.Connection, hits: list[dict[str, Any]]) -> None:
    """Use the indexed Markdown hash and the same state-aware revision as the card reader."""
    cards = [hit for hit in hits if hit["type"] in storage.KINDS and hit["id"]]
    if not cards:
        return
    paths = {hit["path"] for hit in cards}
    rows = db.execute(f"SELECT path, revision FROM documents WHERE path IN ({','.join('?' for _ in paths)})",
                      tuple(paths))
    revisions = dict(rows)
    for hit in cards:
        hit["revision"] = state_store.effective_revision(root, hit["type"], hit["id"], revisions[hit["path"]])

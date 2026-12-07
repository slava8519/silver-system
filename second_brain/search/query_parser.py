"""Structured FTS5 query parser supporting OR-groups, quoted phrases, and atomic dates."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable

from ..core.text_utils import WORD_RE, normalize, word_stems

_MAX_QUERY_LEN = 1000
_QUOTED_RE = re.compile(r'"([^"]+)"')
_DATE_RE = re.compile(
    r"(?<!\d)(?:\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{2,4})(?!\d)"
)
_OR_SPLIT_RE = re.compile(r"\s+OR\s+")


@dataclass(frozen=True)
class QueryBranch:
    """One conjunctive branch (all atoms required for a strict branch hit)."""

    atoms: tuple[str, ...]        # FTS5 expressions (e.g. '"черн"*' or '"23 07 26"')
    stems: frozenset[str]         # Stemmed tokens for exact-hit scoring
    phrases: tuple[tuple[str, ...], ...]  # Ordered token sequences (dates & quoted phrases)

    @property
    def and_expr(self) -> str:
        if len(self.atoms) == 1:
            return self.atoms[0]
        return "(" + " AND ".join(self.atoms) + ")"

    @property
    def weight(self) -> int:
        return len(self.stems) + len(self.phrases)


@dataclass(frozen=True)
class ParsedQuery:
    """Compiled FTS5 query with branch-aware strict expression and safe fallback."""

    branches: tuple[QueryBranch, ...]
    all_terms: tuple[str, ...]
    all_atoms: tuple[str, ...]
    has_or: bool
    strict_expr: str
    fallback_expr: str
    multi_term: bool


def _split_or_outside_quotes(query: str) -> list[str]:
    """Split on uppercase ' OR ' separators that are not inside double quotes."""
    parts: list[str] = []
    buf: list[str] = []
    in_quotes = False
    idx = 0
    length = len(query)
    while idx < length:
        ch = query[idx]
        if ch == '"':
            in_quotes = not in_quotes
            buf.append(ch)
            idx += 1
            continue
        if not in_quotes:
            match = _OR_SPLIT_RE.match(query, idx)
            if match:
                segment = "".join(buf).strip()
                if segment:
                    parts.append(segment)
                buf = []
                idx = match.end()
                continue
        buf.append(ch)
        idx += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _atom_for_stem(stem: str) -> str:
    """Use exact FTS5 match for pure numbers so '2' does not explode into '2026'/'250'."""
    if stem.isdigit():
        return f'"{stem}"'
    return f'"{stem}"*'


def _parse_branch(segment: str) -> QueryBranch | None:
    atoms: list[str] = []
    stems: list[str] = []
    phrases: list[tuple[str, ...]] = []

    def consume_quoted(match: re.Match[str]) -> str:
        inner = match.group(1)
        words = WORD_RE.findall(normalize(inner))
        if len(words) >= 2:
            phrases.append(tuple(words))
            atoms.append('"' + " ".join(words) + '"')
        elif len(words) == 1:
            for stem in word_stems(words[0]):
                stems.append(stem)
                atoms.append(_atom_for_stem(stem))
        return " "

    remainder = _QUOTED_RE.sub(consume_quoted, segment)

    def consume_date(match: re.Match[str]) -> str:
        digits = tuple(WORD_RE.findall(match.group(0)))
        if len(digits) >= 2:
            phrases.append(digits)
            atoms.append('"' + " ".join(digits) + '"')
        return " "

    remainder = _DATE_RE.sub(consume_date, remainder)
    for stem in word_stems(remainder):
        stems.append(stem)
        atoms.append(_atom_for_stem(stem))

    unique_atoms = tuple(dict.fromkeys(atoms))
    if not unique_atoms:
        return None
    return QueryBranch(
        atoms=unique_atoms,
        stems=frozenset(stems),
        phrases=tuple(dict.fromkeys(phrases)),
    )


def parse_query(query: str) -> ParsedQuery:
    """Parse user query into branch-aware strict and fallback FTS5 MATCH expressions."""
    if len(query) > _MAX_QUERY_LEN:
        raise ValueError("Сократите запрос до 1000 символов.")
    raw_segments = _split_or_outside_quotes(query)
    branches: list[QueryBranch] = []
    for seg in raw_segments:
        branch = _parse_branch(seg)
        if branch is not None:
            branches.append(branch)
    if not branches:
        return ParsedQuery(
            branches=(),
            all_terms=(),
            all_atoms=(),
            has_or=False,
            strict_expr="",
            fallback_expr="",
            multi_term=False,
        )
    all_terms = tuple(dict.fromkeys(word_stems(query)))
    all_atoms = tuple(dict.fromkeys(atom for br in branches for atom in br.atoms))
    has_or = len(branches) > 1
    if has_or:
        strict_expr = " OR ".join(br.and_expr for br in branches)
    else:
        br = branches[0]
        strict_expr = " AND ".join(br.atoms)
    fallback_expr = " OR ".join(all_atoms)
    multi_term = strict_expr != fallback_expr
    return ParsedQuery(
        branches=tuple(branches),
        all_terms=all_terms,
        all_atoms=all_atoms,
        has_or=has_or,
        strict_expr=strict_expr,
        fallback_expr=fallback_expr,
        multi_term=multi_term,
    )


def _contains_phrase(tokens: list[str], phrase: tuple[str, ...]) -> bool:
    plen = len(phrase)
    if plen == 0 or len(tokens) < plen:
        return False
    first = phrase[0]
    limit = len(tokens) - plen + 1
    for i in range(limit):
        if tokens[i] == first and tuple(tokens[i : i + plen]) == phrase:
            return True
    return False


def score_branch_hits(parsed: ParsedQuery, texts: Iterable[str | None]) -> tuple[int, bool]:
    """Return (best_branch_hit_count, any_full_branch_matched) across supplied text fields."""
    if not parsed.branches:
        return 0, False
    needed_stems: set[str] = set()
    need_tokens = False
    for br in parsed.branches:
        needed_stems.update(br.stems)
        if br.phrases:
            need_tokens = True

    found_stems: set[str] = set()
    token_lists: list[list[str]] = []
    for text in texts:
        if not text:
            continue
        if needed_stems:
            for stem in word_stems(text):
                if stem in needed_stems:
                    found_stems.add(stem)
        if need_tokens:
            token_lists.append(WORD_RE.findall(normalize(text)))

    best_hits = 0
    any_full = False
    for br in parsed.branches:
        stem_hits = sum(1 for s in br.stems if s in found_stems)
        phrase_hits = 0
        if br.phrases:
            for ph in br.phrases:
                if any(_contains_phrase(toks, ph) for toks in token_lists):
                    phrase_hits += 1
        hits = stem_hits + phrase_hits
        if hits > best_hits:
            best_hits = hits
        if br.weight > 0 and hits >= br.weight:
            any_full = True
    return best_hits, any_full

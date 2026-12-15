"""Structured FTS5 query parser supporting OR-groups, quoted phrases, and atomic dates."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from functools import lru_cache
import re
from typing import Callable, Iterable

from ..core.text_utils import STOP_WORDS, WORD_RE, normalize, stem_normalized_word, word_stems

_MAX_QUERY_LEN = 1000
_QUOTED_RE = re.compile(r'"([^"]+)"')
_DATE_RE = re.compile(
    r"(?<!\d)(?:\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{2,4})(?!\d)"
)
_OR_SPLIT_RE = re.compile(r"\s+OR\s+")
_SOURCE_WORD = re.compile(r"(?:[^\W_]|[\u0300-\u036f])+")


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


def snippet_match(text: str, query: str) -> tuple[int, int]:
    """Locate a phrase/date or a matching token in the untouched source line."""
    parsed = parse_query(query)
    stems = {stem for branch in parsed.branches for stem in branch.stems}
    numbers = {stem for stem in stems if stem.isdigit()}
    prefixes = tuple(stems - numbers)
    endings: dict[str, list[tuple[str, ...]]] = {}
    width = 0
    for branch in parsed.branches:
        for phrase in branch.phrases:
            endings.setdefault(phrase[-1], []).append(phrase)
            width = max(width, len(phrase))
    if not stems and not endings:
        return (0, 0)
    # Keep offsets before case folding or compatibility normalization changes
    # character counts. Match only a bounded suffix of tokens for each phrase.
    recent: deque[tuple[str, int]] = deque(maxlen=width)
    first = None
    for match in _SOURCE_WORD.finditer(text):
        for word in WORD_RE.findall(normalize(match[0])):
            if first is None and (word in numbers or word.startswith(prefixes)):
                first = match.span()
                if not endings:
                    return first
            if endings:
                recent.append((word, match.start()))
                for phrase in endings.get(word, ()):
                    if len(recent) >= len(phrase) and all(
                        token == previous for token, (previous, _) in zip(reversed(phrase), reversed(recent))
                    ):
                        return recent[-len(phrase)][1], match.end()
    return first or (0, 0)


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


def compile_scorer(parsed: ParsedQuery) -> Callable[[Iterable[str | None]], tuple[int, bool]]:
    """Compile bounded caches scoped to one query. No card text survives the request.

    Each term or phrase has one bit. OR across fields counts a hit once and
    phrase matching stays within each field, even when titles/headings repeat.
    """
    stems = dict.fromkeys(s for branch in parsed.branches for s in branch.stems)
    phrases = dict.fromkeys(p for branch in parsed.branches for p in branch.phrases)
    stem_bits = {s: 1 << i for i, s in enumerate(stems)}
    phrase_bits = {p: 1 << i for i, p in enumerate(phrases, len(stems))}
    masks = tuple(
        sum(stem_bits[s] for s in branch.stems) + sum(phrase_bits[p] for p in branch.phrases)
        for branch in parsed.branches
    )

    @lru_cache(maxsize=16384)
    def token_bit(word: str) -> int:
        return 0 if word in STOP_WORDS else stem_bits.get(stem_normalized_word(word), 0)

    def match_field(text: str) -> int:
        tokens = WORD_RE.findall(normalize(text))
        bits = 0
        if stem_bits:
            for word in tokens:
                if len(word) <= 64:
                    bits |= token_bit(word)
                else:
                    bits |= stem_bits.get(stem_normalized_word(word), 0)
        for phrase, mask in phrase_bits.items():
            if _contains_phrase(tokens, phrase):
                bits |= mask
        return bits

    cached_field = lru_cache(maxsize=4096)(match_field)

    def score(texts: Iterable[str | None]) -> tuple[int, bool]:
        found = 0
        for text in texts:
            if text:
                found |= cached_field(text) if len(text) <= 384 else match_field(text)
        if not found:
            return 0, False
        # bin().count() also supports Python 3.9 (before int.bit_count).
        if len(masks) == 1:
            return bin(found).count("1"), found == masks[0]
        best, full = 0, False
        for mask in masks:
            hits = found & mask
            best = max(best, bin(hits).count("1"))
            full |= hits == mask
        return best, full

    return score


def score_branch_hits(parsed: ParsedQuery, texts: Iterable[str | None]) -> tuple[int, bool]:
    """Return (best_branch_hit_count, any_full_branch_matched) for one standalone record."""
    return compile_scorer(parsed)(texts)

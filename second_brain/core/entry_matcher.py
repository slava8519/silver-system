"""Pure Layer-0 deterministic 3-pass matcher for pure-CommonMark editable feeds (§9.2.В).

Zero imports from other second_brain modules so it sits safely at Layer 0.
"""

from __future__ import annotations

import hashlib
import posixpath
import re
from typing import Any, NamedTuple
from urllib.parse import unquote, urlsplit


_INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)")
_MD_LINK = re.compile(
    r"""(?<!\\)\[(?:\\.|[^\[\]\\])*\]\(\s*(?:<([^<>\n]+)>|([^\s()]+|[^()\n]+?(?=\s+(?:"[^"\n]*"|'[^'\n]*')\s*\)|\s*\))))(?:\s+(?:"[^"\n]*"|'[^'\n]*'))?\s*\)"""
)
_DATE_PREFIX = re.compile(
    r"^\s*(?:[-*+]\s+)?(?:\*\*)?(\d{4}-\d{2}-\d{2})(?:\*\*)?(?:\s*[·:—–-]\s*|\s+)"
)
_WORD = re.compile(r"[a-zа-яё0-9]{3,}", re.I)
_RU_ENDINGS = (
    "иями", "ями", "ами", "иях", "овать", "евать", "ться", "ого", "его", "ому", "ему",
    "ыми", "ими", "ать", "ять", "ить", "еть", "ной", "ная", "ное", "ные", "ных",
    "ия", "ие", "ий", "ой", "ая", "ое", "ые", "ых", "их", "ов", "ев", "ам", "ям",
    "ах", "ях", "ом", "ем", "ой", "ей", "ую", "юю", "а", "я", "ы", "и", "о", "е", "у", "ю",
)
_STOPWORDS = frozenset((
    "для", "при", "под", "над", "без", "про", "или", "что", "как", "это", "все", "всё",
    "его", "её", "они", "она", "оно", "был", "была", "были", "было", "будет", "есть",
    "нет", "уже", "еще", "ещё", "так", "там", "тут", "где", "чем", "после", "перед",
    "через", "между", "the", "and", "for", "with", "from", "that", "this", "are", "was",
    "источник", "строка", "основания", "основание",
))


def normalize_text(text: str) -> str:
    """Normalize line endings and outer whitespace deterministically."""
    if not isinstance(text, str):
        return ""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    return "\n".join(line.rstrip() for line in lines).strip()


def legacy_digest(text: str, footer: str = "") -> str:
    """Compatibility SHA-256 digest matching historical project_layout/gantt_core digests."""
    return hashlib.sha256(f"{text}\0{footer}".encode("utf-8")).hexdigest()


def text_digest(text: str, footer: str = "") -> str:
    """Canonical SHA-256 digest of normalized visible text and optional footer."""
    norm_text = normalize_text(text)
    norm_footer = normalize_text(footer)
    return hashlib.sha256(f"{norm_text}\0{norm_footer}".encode("utf-8")).hexdigest()


def extract_footer_links(text: str, *, base_dir: str | None = None) -> list[str]:
    """Extract sorted, normalized Markdown link destinations from a visible entry/footer."""
    if not isinstance(text, str) or "](" not in text:
        return []
    stripped = _INLINE_CODE.sub("", text)
    found: set[str] = set()
    for match in _MD_LINK.finditer(stripped):
        raw_url = (match.group(1) or match.group(2) or "").strip()
        if not raw_url:
            continue
        try:
            parsed = urlsplit(raw_url)
        except ValueError:
            continue
        if parsed.scheme or parsed.netloc:
            found.add(raw_url)
            continue
        try:
            decoded = unquote(parsed.path, errors="strict")
        except (ValueError, UnicodeDecodeError):
            decoded = parsed.path
        if not decoded:
            continue
        if base_dir is not None and not decoded.startswith("/"):
            joined = decoded if base_dir in ("", ".") else posixpath.join(base_dir, decoded)
            norm = posixpath.normpath(joined)
        else:
            norm = posixpath.normpath(decoded)
        if parsed.fragment:
            norm = f"{norm}#{parsed.fragment}"
        found.add(norm)
    return sorted(found)


def extract_date_prefix(text: str) -> str | None:
    """Extract a leading YYYY-MM-DD date prefix from a visible bullet/event line."""
    if not isinstance(text, str):
        return None
    match = _DATE_PREFIX.match(text)
    return match.group(1) if match else None


def _stem_word(word: str) -> str:
    w = word.lower().replace("ё", "е")
    if len(w) >= 5 and "а" <= w[0] <= "я":
        for suffix in _RU_ENDINGS:
            if w.endswith(suffix) and len(w) - len(suffix) >= 3:
                return w[:-len(suffix)]
        return w
    if len(w) >= 5 and "a" <= w[0] <= "z":
        for suffix in ("ing", "ed", "es", "s"):
            if w.endswith(suffix) and len(w) - len(suffix) >= 3:
                return w[:-len(suffix)]
    return w


def stems_of(text: str) -> set[str]:
    """Extract semantic word stems from visible Markdown prose (ignoring link URLs & markup)."""
    if not isinstance(text, str) or not text.strip():
        return set()
    # Replace Markdown links [label](url) with just label so URL paths don't dominate similarity.
    plain = _MD_LINK.sub(lambda m: m.group(0).split("](", 1)[0][1:], text)
    plain = _DATE_PREFIX.sub("", plain)
    stems: set[str] = set()
    for token in _WORD.findall(plain):
        low = token.lower().replace("ё", "е")
        if low in _STOPWORDS or low.isdigit():
            continue
        stems.add(_stem_word(low))
    return stems


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def _stored_digests(stored: dict[str, Any]) -> set[str]:
    digests = set()
    for key in ("textDigest", "digest"):
        val = stored.get(key)
        if isinstance(val, str) and val:
            digests.add(val)
    snap = stored.get("textSnapshot")
    foot = stored.get("footer", "")
    if isinstance(snap, str) and snap:
        digests.add(text_digest(snap, foot))
        digests.add(legacy_digest(snap, foot))
    return digests


def _stored_links(stored: dict[str, Any]) -> tuple[str, ...]:
    links = stored.get("footerLinks")
    if isinstance(links, list):
        return tuple(sorted(str(x) for x in links if x))
    foot = stored.get("footer", "")
    if isinstance(foot, str) and foot:
        return tuple(extract_footer_links(foot))
    snap = stored.get("textSnapshot", "")
    if isinstance(snap, str) and snap:
        return tuple(extract_footer_links(snap))
    return ()


class _EntryMeta(NamedTuple):
    field: str | None
    date: str | None
    links: tuple[str, ...]
    digests: set[str]
    text: str


def _build_vis_meta(visible_items: list[dict[str, Any]]) -> list[_EntryMeta]:
    vis_meta: list[_EntryMeta] = []
    for item in visible_items:
        field = item.get("field")
        text = item.get("text", "")
        footer = item.get("footer", "") or ""
        date = item.get("date") if "date" in item else extract_date_prefix(text)
        links = (
            tuple(sorted(item["footerLinks"]))
            if isinstance(item.get("footerLinks"), list)
            else tuple(extract_footer_links(f"{text}\n{footer}"))
        )
        digests = {text_digest(text, footer), legacy_digest(text, footer)}
        if item.get("digest"):
            digests.add(item["digest"])
        if item.get("textDigest"):
            digests.add(item["textDigest"])
        vis_meta.append(_EntryMeta(field, date, links, digests, text))
    return vis_meta


def _build_sto_meta(stored_entries: list[dict[str, Any]]) -> list[_EntryMeta]:
    return [
        _EntryMeta(
            sto.get("field"),
            sto.get("date"),
            _stored_links(sto),
            _stored_digests(sto),
            sto.get("textSnapshot") or "",
        )
        for sto in stored_entries
    ]


def _match_by_digest(
    vis_meta: list[_EntryMeta],
    sto_meta: list[_EntryMeta],
    matched_vis: dict[int, tuple[int, bool]],
    used_sto: set[int],
) -> None:
    """Pass 1: exact textDigest / digest within the same field (manual=False)."""
    by_field_digest: dict[tuple[str | None, str], list[int]] = {}
    for s_idx, (s_field, _, _, s_digests, _) in enumerate(sto_meta):
        for digest in s_digests:
            by_field_digest.setdefault((s_field, digest), []).append(s_idx)

    for v_idx, (v_field, _, _, v_digests, _) in enumerate(vis_meta):
        hit = None
        for digest in v_digests:
            candidates = by_field_digest.get((v_field, digest))
            if not candidates:
                continue
            for s_idx in candidates:
                if s_idx not in used_sto:
                    hit = s_idx
                    break
            if hit is not None:
                break
        if hit is not None:
            matched_vis[v_idx] = (hit, False)
            used_sto.add(hit)


def _match_unique_by_links(
    vis_meta: list[_EntryMeta],
    sto_meta: list[_EntryMeta],
    matched_vis: dict[int, tuple[int, bool]],
    used_sto: set[int],
    *,
    include_date: bool,
) -> None:
    """Pass 2a / 2b: unique (field[, date], sorted(footerLinks)) among remaining items (manual=True)."""
    vis_by_key: dict[tuple[Any, ...], list[int]] = {}
    sto_by_key: dict[tuple[Any, ...], list[int]] = {}
    for v_idx, (v_field, v_date, v_links, _, _) in enumerate(vis_meta):
        if v_idx in matched_vis or not v_links:
            continue
        key = (v_field, v_date, v_links) if include_date else (v_field, v_links)
        vis_by_key.setdefault(key, []).append(v_idx)
    for s_idx, (s_field, s_date, s_links, _, _) in enumerate(sto_meta):
        if s_idx in used_sto or not s_links:
            continue
        key = (s_field, s_date, s_links) if include_date else (s_field, s_links)
        sto_by_key.setdefault(key, []).append(s_idx)

    for key, v_list in vis_by_key.items():
        s_list = sto_by_key.get(key)
        if s_list and len(v_list) == 1 and len(s_list) == 1:
            v_idx, s_idx = v_list[0], s_list[0]
            matched_vis[v_idx] = (s_idx, True)
            used_sto.add(s_idx)


def _match_by_jaccard(
    vis_meta: list[_EntryMeta],
    sto_meta: list[_EntryMeta],
    matched_vis: dict[int, tuple[int, bool]],
    used_sto: set[int],
    jaccard_threshold: float,
) -> None:
    """Pass 3: Jaccard >= threshold on stems within same (field, date) (manual=True)."""
    scored_pairs: list[tuple[float, int, int]] = []
    vis_stems_cache: dict[int, set[str]] = {}
    sto_stems_cache: dict[int, set[str]] = {}
    for v_idx, (v_field, v_date, _, _, v_text) in enumerate(vis_meta):
        if v_idx in matched_vis:
            continue
        for s_idx, (s_field, s_date, _, _, s_text) in enumerate(sto_meta):
            if s_idx in used_sto or v_field != s_field or v_date != s_date or not s_text:
                continue
            if v_idx not in vis_stems_cache:
                vis_stems_cache[v_idx] = stems_of(v_text)
            if s_idx not in sto_stems_cache:
                sto_stems_cache[s_idx] = stems_of(s_text)
            score = jaccard(vis_stems_cache[v_idx], sto_stems_cache[s_idx])
            if score >= jaccard_threshold:
                scored_pairs.append((score, v_idx, s_idx))

    scored_pairs.sort(key=lambda pair: (-pair[0], pair[1], pair[2]))
    for _, v_idx, s_idx in scored_pairs:
        if v_idx in matched_vis or s_idx in used_sto:
            continue
        matched_vis[v_idx] = (s_idx, True)
        used_sto.add(s_idx)


def match_visible_entries(
    visible_items: list[dict[str, Any]],
    stored_entries: list[dict[str, Any]],
    *,
    jaccard_threshold: float = 0.6,
) -> tuple[list[tuple[int, dict[str, Any] | None, bool]], list[dict[str, Any]]]:
    """Deterministic greedy 3-pass 1-to-1 matcher between visible Markdown items and Settings/State entries.

    Each visible item should provide:
      - field: str ("brief" | "desk" | "event" | "latest" | "shared" | "personal" | ...)
      - text: str
      - footer: str (optional, default "")
      - date: str | None (optional; extracted from text if omitted)
      - footerLinks: list[str] (optional; extracted from text + footer if omitted)
      - digest / textDigest: str (optional; computed if omitted)

    Returns:
      (matches, disappeared_stored)
      where matches[i] = (i, matched_stored_dict_or_None, manually_edited_bool)
    """
    matched_vis: dict[int, tuple[int, bool]] = {}  # vis_idx -> (sto_idx, manually_edited)
    used_sto: set[int] = set()

    vis_meta = _build_vis_meta(visible_items)
    sto_meta = _build_sto_meta(stored_entries)

    _match_by_digest(vis_meta, sto_meta, matched_vis, used_sto)
    _match_unique_by_links(vis_meta, sto_meta, matched_vis, used_sto, include_date=True)
    _match_unique_by_links(vis_meta, sto_meta, matched_vis, used_sto, include_date=False)
    _match_by_jaccard(vis_meta, sto_meta, matched_vis, used_sto, jaccard_threshold)

    matches: list[tuple[int, dict[str, Any] | None, bool]] = []
    for v_idx in range(len(visible_items)):
        if v_idx in matched_vis:
            s_idx, edited = matched_vis[v_idx]
            matches.append((v_idx, stored_entries[s_idx], edited))
        else:
            matches.append((v_idx, None, False))

    disappeared = [stored_entries[s_idx] for s_idx in range(len(stored_entries)) if s_idx not in used_sto]
    return matches, disappeared

"""Pure Layer-0 deterministic 2-pass matcher for pure-CommonMark editable feeds.

Zero imports from other second_brain modules so it sits safely at Layer 0.
"""

from __future__ import annotations

import hashlib
import posixpath
import re
from typing import Any, NamedTuple
from urllib.parse import unquote, urlsplit


INLINE_CODE_RE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)")
MD_LINK_RE = re.compile(
    r"""(?<!\\)\[(?:\\.|[^\[\]\\])*\]\(\s*(?:<([^<>\n]+)>|([^\s()]+|[^()\n]+?(?=\s+(?:"[^"\n]*"|'[^'\n]*')\s*\)|\s*\))))(?:\s+(?:"[^"\n]*"|'[^'\n]*'))?\s*\)"""
)
_DATE_PREFIX = re.compile(
    r"^\s*(?:[-*+]\s+)?(?:\*\*)?(\d{4}-\d{2}-\d{2})(?:\*\*)?(?:\s*[·:—–-]\s*|\s+)"
)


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
    stripped = INLINE_CODE_RE.sub("", text)
    found: set[str] = set()
    for match in MD_LINK_RE.finditer(stripped):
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
    item_id: str | None


def _explicit_item_id(item: dict[str, Any]) -> str | None:
    for key in ("entryId", "factId", "_entryId", "_fid", "id"):
        val = item.get(key)
        if isinstance(val, str) and val:
            return val
    return None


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
        vis_meta.append(_EntryMeta(field, date, links, digests, text, _explicit_item_id(item)))
    return vis_meta


def _build_sto_meta(stored_entries: list[dict[str, Any]]) -> list[_EntryMeta]:
    return [
        _EntryMeta(
            sto.get("field"),
            sto.get("date"),
            _stored_links(sto),
            _stored_digests(sto),
            sto.get("textSnapshot") or "",
            _explicit_item_id(sto),
        )
        for sto in stored_entries
    ]


def _match_by_id(
    vis_meta: list[_EntryMeta],
    sto_meta: list[_EntryMeta],
    matched_vis: dict[int, tuple[int, bool]],
    used_sto: set[int],
    diagnostics: list[dict[str, Any]] | None,
) -> None:
    """Pass 1a: explicit entryId / factId match within the same field when unambiguous."""
    vis_by_key: dict[tuple[str | None, str], list[int]] = {}
    sto_by_key: dict[tuple[str | None, str], list[int]] = {}
    for v_idx, meta in enumerate(vis_meta):
        if meta.item_id is not None:
            vis_by_key.setdefault((meta.field, meta.item_id), []).append(v_idx)
    for s_idx, meta in enumerate(sto_meta):
        if meta.item_id is not None:
            sto_by_key.setdefault((meta.field, meta.item_id), []).append(s_idx)

    for key, v_list in vis_by_key.items():
        s_list = sto_by_key.get(key)
        if not s_list:
            continue
        if len(v_list) == 1 and len(s_list) == 1:
            v_idx, s_idx = v_list[0], s_list[0]
            edited = not bool(vis_meta[v_idx].digests & sto_meta[s_idx].digests)
            matched_vis[v_idx] = (s_idx, edited)
            used_sto.add(s_idx)
        elif diagnostics is not None:
            diagnostics.append({
                "code": "ambiguous_entry_id",
                "field": key[0],
                "id": key[1],
                "visibleIndices": list(v_list),
                "storedCount": len(s_list),
            })


def _match_by_digest(
    vis_meta: list[_EntryMeta],
    sto_meta: list[_EntryMeta],
    matched_vis: dict[int, tuple[int, bool]],
    used_sto: set[int],
) -> None:
    """Pass 1b: exact textDigest / digest within the same field (manual=False)."""
    by_field_digest: dict[tuple[str | None, str], list[int]] = {}
    for s_idx, meta in enumerate(sto_meta):
        if s_idx in used_sto:
            continue
        for digest in meta.digests:
            by_field_digest.setdefault((meta.field, digest), []).append(s_idx)

    for v_idx, meta in enumerate(vis_meta):
        if v_idx in matched_vis:
            continue
        hit = None
        for digest in meta.digests:
            candidates = by_field_digest.get((meta.field, digest))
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
    """Pass 2a / 2b: strictly 1-to-1 (field[, date], sorted(footerLinks)) among remaining items (manual=True)."""
    vis_by_key: dict[tuple[Any, ...], list[int]] = {}
    sto_by_key: dict[tuple[Any, ...], list[int]] = {}
    for v_idx, meta in enumerate(vis_meta):
        if v_idx in matched_vis or not meta.links:
            continue
        key = (meta.field, meta.date, meta.links) if include_date else (meta.field, meta.links)
        vis_by_key.setdefault(key, []).append(v_idx)
    for s_idx, meta in enumerate(sto_meta):
        if s_idx in used_sto or not meta.links:
            continue
        key = (meta.field, meta.date, meta.links) if include_date else (meta.field, meta.links)
        sto_by_key.setdefault(key, []).append(s_idx)

    for key, v_list in vis_by_key.items():
        s_list = sto_by_key.get(key)
        if s_list and len(v_list) == 1 and len(s_list) == 1:
            v_idx, s_idx = v_list[0], s_list[0]
            matched_vis[v_idx] = (s_idx, True)
            used_sto.add(s_idx)


def _collect_link_ambiguities(
    vis_meta: list[_EntryMeta],
    sto_meta: list[_EntryMeta],
    matched_vis: dict[int, tuple[int, bool]],
    used_sto: set[int],
    diagnostics: list[dict[str, Any]],
) -> None:
    """Record structured diagnostics for remaining entries sharing (field, footerLinks)."""
    vis_by_key: dict[tuple[str | None, tuple[str, ...]], list[int]] = {}
    sto_by_key: dict[tuple[str | None, tuple[str, ...]], list[int]] = {}
    for v_idx, meta in enumerate(vis_meta):
        if v_idx in matched_vis or not meta.links:
            continue
        vis_by_key.setdefault((meta.field, meta.links), []).append(v_idx)
    for s_idx, meta in enumerate(sto_meta):
        if s_idx in used_sto or not meta.links:
            continue
        sto_by_key.setdefault((meta.field, meta.links), []).append(s_idx)

    for (field, links), v_list in vis_by_key.items():
        s_list = sto_by_key.get((field, links))
        if s_list:
            diagnostics.append({
                "code": "ambiguous_entry_match",
                "field": field,
                "footerLinks": list(links),
                "visibleIndices": list(v_list),
                "storedCount": len(s_list),
            })


def match_visible_entries(
    visible_items: list[dict[str, Any]],
    stored_entries: list[dict[str, Any]],
    *,
    diagnostics: list[dict[str, Any]] | None = None,
) -> tuple[list[tuple[int, dict[str, Any] | None, bool]], list[dict[str, Any]]]:
    """Deterministic 2-pass 1-to-1 matcher between visible Markdown items and Settings/State entries.

    Pass 1 matches by explicit entryId/factId or exact textDigest within the same field.
    Pass 2 matches strictly unambiguous 1-to-1 (field[, date], sorted(footerLinks)) with non-empty links.
    Ambiguous entries are left unmatched (keeping text and old history separate) and logged in diagnostics.
    """
    matched_vis: dict[int, tuple[int, bool]] = {}  # vis_idx -> (sto_idx, manually_edited)
    used_sto: set[int] = set()

    vis_meta = _build_vis_meta(visible_items)
    sto_meta = _build_sto_meta(stored_entries)

    _match_by_id(vis_meta, sto_meta, matched_vis, used_sto, diagnostics)
    _match_by_digest(vis_meta, sto_meta, matched_vis, used_sto)
    _match_unique_by_links(vis_meta, sto_meta, matched_vis, used_sto, include_date=True)
    _match_unique_by_links(vis_meta, sto_meta, matched_vis, used_sto, include_date=False)
    if diagnostics is not None:
        _collect_link_ambiguities(vis_meta, sto_meta, matched_vis, used_sto, diagnostics)

    matches: list[tuple[int, dict[str, Any] | None, bool]] = []
    for v_idx in range(len(visible_items)):
        if v_idx in matched_vis:
            s_idx, edited = matched_vis[v_idx]
            matches.append((v_idx, stored_entries[s_idx], edited))
        else:
            matches.append((v_idx, None, False))

    disappeared = [stored_entries[s_idx] for s_idx in range(len(stored_entries)) if s_idx not in used_sto]
    return matches, disappeared


def match_visible_entries_with_diagnostics(
    visible_items: list[dict[str, Any]],
    stored_entries: list[dict[str, Any]],
) -> tuple[list[tuple[int, dict[str, Any] | None, bool]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Run match_visible_entries and return (matches, disappeared, diagnostics)."""
    diagnostics: list[dict[str, Any]] = []
    matches, disappeared = match_visible_entries(visible_items, stored_entries, diagnostics=diagnostics)
    return matches, disappeared, diagnostics

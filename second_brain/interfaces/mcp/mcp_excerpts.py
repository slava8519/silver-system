"""Compact MCP payload transformers to reduce response size and avoid tool-output spilling."""

from __future__ import annotations

from typing import Any

from ...search.api import snippet_match


SEARCH_SNIPPET_LEN = 300
DEFAULT_TEXT_LEN = 320


def clip_text(value: Any, max_len: int = DEFAULT_TEXT_LEN) -> Any:
    """Clip plain prose string to max_len characters with an ellipsis when truncated."""
    if not isinstance(value, str) or len(value) <= max_len:
        return value
    cut = value[: max_len - 1].rstrip(" ,;:-")
    return cut + "…"


def clip_search_snippet(text: str, query: str = "", max_len: int = SEARCH_SNIPPET_LEN) -> str:
    """Keep the search match in view, including when a small byte budget forces another cut."""
    if not isinstance(text, str) or len(text) <= max_len:
        return text
    pos, stop = snippet_match(text, query or "")
    if pos == 0 or (pos < max_len - 80 and stop < max_len):
        cut = text[: max_len - 1].rstrip(" ,;:-")
        return cut + "…"
    budget = max_len - 2  # room for leading/trailing ellipses
    leading = min(60, budget // 3, max(0, budget - (stop - pos)))
    start = max(0, pos - leading)
    end = start + budget
    if end >= len(text):
        end = len(text)
        start = max(0, end - budget)
    # Snap start slightly forward to a whitespace boundary if close
    if start > 0:
        space = text.find(" ", start, min(len(text), start + 24))
        if space != -1 and space < pos:
            start = space + 1
    snippet = text[start:end].strip()
    if start > 0:
        snippet = "…" + snippet
    if end < len(text):
        snippet = snippet.rstrip(" ,;:-") + "…"
    return snippet


def compact_search_hits(
    hits: list[dict[str, Any]], query: str = "", *, max_len: int = SEARCH_SNIPPET_LEN,
) -> list[dict[str, Any]]:
    """Return search hit dicts with clipped query-centered snippets."""
    out = []
    for hit in hits:
        item = dict(hit)
        if "title" in item:
            item["title"] = clip_text(item["title"], 160)
        if "text" in item:
            item["text"] = clip_search_snippet(item["text"], query, max_len=max_len)
        out.append(item)
    return out


def compact_source(src: dict[str, Any]) -> dict[str, Any]:
    """Keep path citations directly reusable with verify_citations."""
    if not isinstance(src, dict):
        return src
    out = {}
    for key in ("path", "line"):
        if key in src and src[key] is not None:
            out[key] = src[key]
    if src.get("available") is False:
        out["available"] = False
    if src.get("unavailable") is True:
        out["unavailable"] = True
    state = src.get("sectionState")
    if state and state != "ok":
        out["sectionState"] = state
    return out


def compact_sources(
    sources: list[dict[str, Any]], *, include_identity: bool = False, preserve_indices: bool = False,
) -> list[dict[str, Any]]:
    """Deduplicate compact citations unless the caller references them by index."""
    if not isinstance(sources, list):
        return sources
    seen = set()
    out = []
    for src in sources:
        item = compact_source(src)
        if isinstance(item, dict):
            # id selects the mutually exclusive card + ref form in verify_citations.
            if include_identity and src.get("id") is not None:
                item["sourceId"] = src["id"]
            # Equal coordinates can refer to distinct sources or a failed verification.
            key = (item.get("path"), item.get("line"), item.get("sourceId"), item.get("available"),
                   item.get("unavailable"), item.get("sectionState"))
            if not preserve_indices and key[:2] != (None, None):
                if key in seen:
                    continue
                seen.add(key)
        out.append(item)
    return out

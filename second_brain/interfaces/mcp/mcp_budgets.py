"""Byte-budgeted MCP payload shaping for vault_search, read_lines, and org_sync."""

from __future__ import annotations

from typing import Any

from ...core import api as core
from ..record_access import (
    DEFAULT_COMPACT_RECORD_MAX_CHARS,
    MAX_BUDGET_CHARS as MAX_BUDGET_CHARS,
    MIN_BUDGET_CHARS as MIN_BUDGET_CHARS,
)
from . import mcp_compact

DEFAULT_SEARCH_MAX_CHARS = 8500
DEFAULT_READ_LINES_MAX_CHARS = DEFAULT_COMPACT_RECORD_MAX_CHARS
_ORG_SYNC_LIST_KEYS = (
    "createUnits",
    "updateUnits",
    "createPeople",
    "updatePeople",
    "moveMemberships",
    "markInactive",
)


def json_utf8_bytes(payload: Any) -> int:
    """Measure exact UTF-8 byte length matching mcp_server compact JSON serialization."""
    return core.json_utf8_bytes(payload, allow_nan=True)


def _adaptive_snippet_len(hit_count: int) -> int:
    if hit_count <= 8:
        return 260
    if hit_count <= 15:
        return 200
    return 140


def _compact_hit(hit: dict[str, Any], query: str, *, max_len: int) -> dict[str, Any]:
    item: dict[str, Any] = {
        "path": hit["path"],
        "type": hit["type"],
    }
    if hit.get("id") is not None:
        item["id"] = hit["id"]
    if "title" in hit and hit["title"] is not None:
        item["title"] = mcp_compact.clip_text(hit["title"], 90)
    if hit.get("direction") is not None:
        item["direction"] = hit["direction"]
    item["start"] = hit["start"]
    item["end"] = hit["end"]
    if "text" in hit:
        item["text"] = mcp_compact.clip_search_snippet(hit["text"], query, max_len=max_len)
    if "score" in hit and hit["score"] is not None:
        item["score"] = round(float(hit["score"]), 2)
    return item


def compact_search_response(
    page: dict[str, Any],
    query: str,
    *,
    compact: bool = False,
    max_chars: int | None = None,
    warnings: list[Any] | None = None,
    owner_context_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Shape a unified_search_page response to stay under MCP inline size thresholds."""
    raw_items: list[dict[str, Any]] = list(page.get("items") or ())
    offset = int(page.get("offset") or 0)
    total_matching = int(page.get("totalMatching") or len(raw_items))
    page_truncated = bool(page.get("truncated"))

    if compact:
        snip_len = _adaptive_snippet_len(len(raw_items))
        shaped = [_compact_hit(hit, query, max_len=snip_len) for hit in raw_items]
    else:
        shaped = [dict(hit) for hit in raw_items]

    budget = max_chars if max_chars is not None else (DEFAULT_SEARCH_MAX_CHARS if compact else None)
    if not raw_items and (page_truncated or offset < total_matching):
        raise ValueError("Incomplete search page: results remain but the cursor did not advance.")

    def envelope(count: int) -> dict[str, Any]:
        partial = count < len(shaped)
        more = partial or page_truncated or offset + count < total_matching
        result: dict[str, Any] = {
            "items": [], "total": count, "totalMatching": total_matching,
            "offset": offset, "truncated": more,
        }
        if more:
            result["nextOffset"] = offset + count
        if partial:
            result["budgetTruncated"] = True
        if warnings:
            result["warnings"] = warnings
        if owner_context_payload is not None:
            result["ownerContext"] = owner_context_payload
        return result

    count = len(shaped)
    if budget is not None:
        sizes = [json_utf8_bytes(item) for item in shaped]
        used = sum(sizes)
        while count and json_utf8_bytes(envelope(count)) + used + count - 1 > budget:
            count -= 1
            used -= sizes[count]
        if not count and shaped:
            # Search paths and coordinates cannot be cut. In compact mode try
            # shorter query-centred snippets before requesting a larger budget.
            if compact:
                for length in (180, 120, 80):
                    candidate = _compact_hit(raw_items[0], query, max_len=length)
                    if json_utf8_bytes(envelope(1)) + json_utf8_bytes(candidate) <= budget:
                        shaped[0] = candidate
                        count = 1
                        break
            if not count:
                raise ValueError("max_chars is too small for one search hit. Increase it or use compact=true.")
    result = envelope(count)
    result["items"] = shaped[:count]
    if budget is not None and json_utf8_bytes(result) > budget:
        raise ValueError("max_chars is too small for search metadata. Increase it or omit owner context.")
    return result


_READ_BUDGET_ERROR = "max_chars is too small for one read result and its cursor. Increase it or shorten the batch."


def _partial(item: dict[str, Any], text: str, end: int, *, split: bool) -> dict[str, Any]:
    result = {**item, "text": text, "end": end, "truncated": True, "nextStart": end + 1}
    if split:
        # Count Unicode code points in the rendered line (including the optional
        # line number). Do not append ellipses or strip actual source characters.
        result.update(lineTruncated=True, nextStart=end, nextCharOffset=item.get("charOffset", 0) + len(text))
    return result


def _fit_excerpt(item: dict[str, Any], budget: int, size: int) -> dict[str, Any]:
    if size <= budget:
        return item
    if "error" in item or not item["text"]:
        raise ValueError(_READ_BUDGET_ERROR)
    start = int(item["start"])
    text: str = item["text"]
    # Prefer whole lines. Include JSON escaping of tabs, quotes, backslashes,
    # and newlines as well as the actual width of the final cursor values.
    used = 0
    kept = 0
    for i, line in enumerate(text.split("\n")[:-1]):
        if len(line) > budget:
            break
        used += json_utf8_bytes(line) - 2 + (2 if i else 0)
        if used + json_utf8_bytes(_partial(item, "", start + i, split=False)) > budget:
            break
        kept += 1
    if kept:
        return _partial(item, "\n".join(text.split("\n", kept)[:kept]), start + kept - 1, split=False)

    # A single large line needs its own cursor. Binary search the actual
    # serialized size, which is monotone in the number of characters.
    first = text.partition("\n")[0]
    lo, hi = 0, min(len(first) - 1, budget)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if json_utf8_bytes(_partial(item, first[:mid], start, split=True)) <= budget:
            lo = mid
        else:
            hi = mid - 1
    if not lo:
        raise ValueError(_READ_BUDGET_ERROR)
    return _partial(item, first[:lo], start, split=True)


def _minimum_size(item: dict[str, Any], size: int) -> int:
    if "error" in item or not item["text"]:
        return size
    text: str = item["text"]
    first = text.partition("\n")[0]
    start = int(item["start"])
    if len(first) > 1:
        return min(size, json_utf8_bytes(_partial(item, first[:1], start, split=True)))
    return min(size, json_utf8_bytes(_partial(item, first, start, split=False)))


def _batch_page(items: list[dict[str, Any]], offset: int, budget: int) -> dict[str, Any]:
    sizes = [json_utf8_bytes(item) for item in items]
    minimum = [_minimum_size(item, size) for item, size in zip(items, sizes)]
    for count in range(len(items), 0, -1):
        result: dict[str, Any] = {
            "items": [], "total": count,
            "errors": sum("error" in item for item in items[:count]), "truncated": True,
        }
        if offset:
            result["offset"] = offset
        if count < len(items):
            result["nextOffset"] = offset + count
        remaining = budget - json_utf8_bytes(result) - (count - 1) - sum(minimum[:count])
        if remaining < 0:
            continue
        # Reserve a useful fragment per item first, then redistribute spare
        # space from small items. Never skip an item in favour of a later one.
        assigned = minimum[:count]
        pending = sorted(range(count), key=lambda i: sizes[i] - assigned[i])
        for pos, index in enumerate(pending):
            extra = min(sizes[index] - assigned[index], remaining // (count - pos))
            assigned[index] += extra
            remaining -= extra
        result["items"] = [_fit_excerpt(items[i], assigned[i], sizes[i]) for i in range(count)]
        if json_utf8_bytes(result) <= budget:
            return result
    raise ValueError(_READ_BUDGET_ERROR)


def apply_read_lines_budget(
    payload: dict[str, Any],
    *,
    max_chars: int | None = None,
    is_batch: bool = False,
    offset: int = 0,
) -> dict[str, Any]:
    """Bound serialized structuredContent and preserve a progressing continuation for every cut."""
    budget = DEFAULT_READ_LINES_MAX_CHARS if max_chars is None else max_chars
    if is_batch and offset:
        payload = {**payload, "offset": offset}
    size = json_utf8_bytes(payload)
    if size <= budget:
        return payload
    if not is_batch:
        return _fit_excerpt(payload, budget, size)
    return _batch_page(payload["items"], offset, budget)


def compact_org_sync_response(
    payload: dict[str, Any],
    *,
    compact: bool = False,
    max_items: int = 12,
    max_chars: int = DEFAULT_READ_LINES_MAX_CHARS,
) -> dict[str, Any]:
    """Keep large org_sync responses inline while preserving planHash, summary, ambiguous, and cycles."""
    if not compact or json_utf8_bytes(payload) <= max_chars:
        return payload
    out = dict(payload)
    trimmed = False
    for key in _ORG_SYNC_LIST_KEYS:
        entries = payload.get(key)
        if isinstance(entries, list) and len(entries) > max_items:
            out[key] = entries[:max_items]
            trimmed = True
    if trimmed:
        out["previewTruncated"] = True
        out["previewLimit"] = max_items
    if json_utf8_bytes(out) > max_chars:
        # Shrink preview entries to minimal identifiers if still above budget.
        for key in _ORG_SYNC_LIST_KEYS:
            entries = out.get(key)
            if isinstance(entries, list) and entries:
                out[key] = [
                    {k: v for k, v in row.items() if k in ("id", "personId", "name", "fields", "addedUnits", "removedUnits")}
                    if isinstance(row, dict)
                    else row
                    for row in entries[:8]
                ]
        out["previewTruncated"] = True
    return out

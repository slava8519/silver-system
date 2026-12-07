"""Byte-budgeted MCP payload shaping for vault_search, read_lines, and org_sync."""

from __future__ import annotations

import json
from typing import Any

from . import mcp_compact

DEFAULT_SEARCH_MAX_CHARS = 8500
DEFAULT_READ_LINES_MAX_CHARS = 9000
MIN_BUDGET_CHARS = 1000
MAX_BUDGET_CHARS = 40000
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
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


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
    compact: bool = True,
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
    envelope_base: dict[str, Any] = {
        "items": [],
        "total": 0,
        "totalMatching": total_matching,
        "offset": offset,
        "truncated": True,
        "nextOffset": offset + len(shaped),
        "budgetTruncated": True,
    }
    if warnings:
        envelope_base["warnings"] = warnings
    if owner_context_payload is not None:
        envelope_base["ownerContext"] = owner_context_payload

    kept: list[dict[str, Any]] = []
    budget_truncated = False
    if budget is None:
        kept = shaped
    else:
        used = json_utf8_bytes(envelope_base)
        for idx, item in enumerate(shaped):
            item_bytes = json_utf8_bytes(item) + (1 if idx > 0 else 0)
            if kept and used + item_bytes > budget:
                budget_truncated = True
                break
            kept.append(item)
            used += item_bytes

    truncated = page_truncated or budget_truncated or (offset + len(kept)) < total_matching
    result: dict[str, Any] = {
        "items": kept,
        "total": len(kept),
        "totalMatching": total_matching,
        "offset": offset,
        "truncated": truncated,
    }
    if truncated:
        result["nextOffset"] = offset + len(kept)
    if budget_truncated:
        result["budgetTruncated"] = True
    if warnings:
        result["warnings"] = warnings
    if owner_context_payload is not None:
        result["ownerContext"] = owner_context_payload
    return result


def _clip_utf8(text: str, max_bytes: int) -> str:
    if max_bytes <= 4:
        return "…"
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    cut = raw[: max_bytes - 3].decode("utf-8", errors="ignore").rstrip(" ,;:-")
    return cut + "…"


def _trim_read_item(item: dict[str, Any], budget_bytes: int) -> tuple[dict[str, Any], bool]:
    if "error" in item or not item.get("text"):
        return dict(item), False
    if json_utf8_bytes(item) <= budget_bytes:
        return dict(item), False
    lines = str(item["text"]).split("\n")
    start = int(item["start"])
    shell = {k: v for k, v in item.items() if k != "text"}
    shell["text"] = ""
    shell["truncated"] = True
    shell["nextStart"] = start
    overhead = json_utf8_bytes(shell)
    avail = budget_bytes - overhead
    if avail < 64:
        return {
            "path": item["path"],
            "start": start,
            "end": start - 1,
            "totalLines": item["totalLines"],
            "text": "",
            "truncated": True,
            "nextStart": start,
        }, True

    kept: list[str] = []
    used = 0
    line_truncated = False
    for line in lines:
        chunk_bytes = json_utf8_bytes(line) - 2 + (2 if kept else 0)  # quotes stripped, \n -> 2 chars in JSON
        if kept and used + chunk_bytes > avail:
            break
        if not kept and chunk_bytes > avail:
            # Reserve 24 bytes for `"lineTruncated":true,` so total stays <= budget_bytes.
            kept.append(_clip_utf8(line, max(32, avail - 32)))
            line_truncated = True
            break
        kept.append(line)
        used += chunk_bytes

    actual_end = start + len(kept) - 1
    out: dict[str, Any] = {
        "path": item["path"],
        "start": start,
        "end": actual_end,
        "totalLines": item["totalLines"],
        "text": "\n".join(kept),
        "truncated": True,
        "nextStart": actual_end + 1,
    }
    if line_truncated:
        out["lineTruncated"] = True
    return out, True


def apply_read_lines_budget(
    payload: dict[str, Any],
    *,
    max_chars: int | None = None,
    is_batch: bool = False,
) -> dict[str, Any]:
    """Enforce a UTF-8 byte budget on single or batch read_lines responses without silent cuts."""
    budget = DEFAULT_READ_LINES_MAX_CHARS if max_chars is None else max_chars
    if json_utf8_bytes(payload) <= budget:
        return payload
    if not is_batch:
        trimmed, _ = _trim_read_item(payload, budget)
        return trimmed

    items: list[dict[str, Any]] = list(payload.get("items") or ())
    envelope_overhead = 96
    usable = max(512, budget - envelope_overhead)
    sizes = [json_utf8_bytes(it) for it in items]

    # Water-filling allocation: small items and errors keep full budget; remaining space splits across large items.
    allocated = [0] * len(items)
    remaining = usable
    unresolved = list(range(len(items)))
    while unresolved:
        share = max(200, remaining // len(unresolved))
        settled = [i for i in unresolved if sizes[i] <= share or "error" in items[i]]
        if not settled:
            for i in unresolved:
                allocated[i] = max(200, remaining // len(unresolved))
            break
        for i in settled:
            allocated[i] = sizes[i]
            remaining = max(0, remaining - sizes[i])
        unresolved = [i for i in unresolved if i not in settled]

    out_items: list[dict[str, Any]] = []
    any_truncated = False
    for item, item_budget in zip(items, allocated):
        trimmed_item, did_trim = _trim_read_item(item, item_budget)
        if did_trim:
            any_truncated = True
        out_items.append(trimmed_item)
    out: dict[str, Any] = {
        "items": out_items,
        "total": payload["total"],
        "errors": payload["errors"],
    }
    if any_truncated:
        out["truncated"] = True
    return out


def compact_org_sync_response(
    payload: dict[str, Any],
    *,
    compact: bool = True,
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

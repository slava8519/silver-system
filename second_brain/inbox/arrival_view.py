"""Compact evidence pages over an already verified, scoped register."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from typing import Any, Mapping, Sequence


_Row = Mapping[str, Any]
_MAX_BYTES = 8500


def _missing(row: _Row) -> list[str]:
    fields = ["receivedAt"] if not row.get("receivedAt") else []
    if row["kind"] == "meeting" and not row.get("meetingDate"):
        fields.append("meetingDate")
    return fields


def _evidence(row: _Row) -> dict[str, Any]:
    item = dict(row)
    if item.get("dateSource") == f"Sources/Arrivals/{row['sourceId']}.md":
        del item["dateSource"]  # The template in the page header applies only to these receipts.
    missing = _missing(row)
    if missing:
        item["missing"] = missing
    return item


def _header(summary: _Row) -> dict[str, Any]:
    return {
        **{k: summary[k] for k in ("scope", "coverage", "undatedCount", "vaultArchive", "asOf") if k in summary},
        "receiptPath": "Sources/Arrivals/{sourceId}.md",
        "limits": "Registered materials only. Coverage precedes date filters. Archive counts are global. "
                  "For receivedAt use dateSource or receiptPath. Receipt proves neither knowledge nor a complete day.",
    }


def _size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def _page(
    header: dict[str, Any], rows: Sequence[_Row], unknown: Sequence[_Row], offset: int, limit: int,
) -> dict[str, Any]:
    """Keep the offset in the concatenation of exact and uncertain rows, in that order."""
    total = len(rows) + len(unknown)
    header.update(offset=offset, items=[], truncated=False)
    if "selection" in header:
        header["unknownItems"] = []
    # Reserve both cursor fields. No text path, quote or ID is cut to fit.
    size = _size(dict(header, nextOffset=total, budgetTruncated=True))
    end = offset
    while end < min(total, offset + limit):
        exact = end < len(rows)
        item = _evidence(rows[end] if exact else unknown[end - len(rows)])
        size += _size(item) + 1
        if size > _MAX_BYTES:
            if end == offset:
                raise ValueError("Полная строка реестра превышает размер ответа.")
            header["budgetTruncated"] = True
            break
        header["items" if exact else "unknownItems"].append(item)
        end += 1
    if end < total:
        header.update(truncated=True, nextOffset=end)
    return header


def table_page(
    summary: _Row, selected: Sequence[_Row], unknown: Sequence[_Row], offset: int, limit: int,
) -> dict[str, Any]:
    """Show why each undecidable material is outside the exact count."""
    header = _header(summary)
    header.update(arrivalView="table", selection=summary["selection"])
    return _page(header, selected, unknown, offset, limit)


def _calendar(rows: Sequence[_Row]) -> dict[str, Any]:
    """Only internal gaps in known meeting dates, never an assertion of missing files."""
    days = sorted({date.fromisoformat(r["meetingDate"]) for r in rows if r.get("meetingDate")})
    gaps: list[list[str]] = []
    count = 0
    for left, right in zip(days, days[1:]):
        if (right - left).days > 1:
            count += 1
            if len(gaps) < 8:
                gaps.append([(left + timedelta(days=1)).isoformat(), (right - timedelta(days=1)).isoformat()])
    return {
        "firstDay": days[0].isoformat() if days else None,
        "lastDay": days[-1].isoformat() if days else None,
        "dayCount": len(days), "gaps": gaps, "gapCount": count, "gapsTruncated": count > len(gaps),
    }


def boundary_page(
    summary: _Row, rows: Sequence[_Row], stamps: Mapping[str, datetime], offset: int, limit: int,
) -> dict[str, Any]:
    """Include every tied maximum and date omission in one distinct-ID stream."""
    latest = summary["resume"]["ifUnverified"]
    receipt = max(stamps.values(), default=None)
    anchors = []
    gaps = []
    for row in rows:
        meeting = bool(latest and row.get("meetingDate") == latest)
        arrival = receipt is not None and stamps.get(row["sourceId"]) == receipt
        if meeting or arrival:
            anchors.append(dict(row, latestMeeting=meeting, latestArrival=arrival))
        elif _missing(row):
            gaps.append(row)
    header = _header(summary)
    header.update(
        arrivalView="boundary", resume=summary["resume"], meetingCalendar=_calendar(rows),
        latestMeetingsTotal=summary["latestMeetingsTotal"], latestArrivalsTotal=summary["latestArrivalsTotal"],
        total=len(anchors) + len(gaps),
    )
    return _page(header, [*anchors, *gaps], [], offset, limit)

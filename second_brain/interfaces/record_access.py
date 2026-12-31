"""Shared projections for full card reads and verification of quoted source lines."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from ..core import api as core
from ..projects import api as projects
from ..search import api as search
from ..search.api import WorkspaceQuery


def full_record(root: Path, identifier: str) -> dict[str, Any]:
    """Read the same Markdown and state revision that a subsequent edit will check."""
    with core.vault_lock(root, write=False):
        path = core.find_record(root, identifier)
        record = core.read_record(path)
        core.apply_revision(root, record)
        out: dict[str, Any] = {**projects.redact_card(root, record), "path": path.relative_to(root).as_posix()}
        if record["type"] == "project":
            out["projectStart"] = record.get("project_start")
        return out


MIN_BUDGET_CHARS = 1000
MAX_BUDGET_CHARS = 40000
DEFAULT_COMPACT_RECORD_MAX_CHARS = 9000
MAX_SECTION_LEN = 200


def validate_section_query(query: str) -> str:
    """Validate non-empty section heading query within MAX_SECTION_LEN."""
    needle = query.strip()
    if not needle or len(query) > MAX_SECTION_LEN:
        raise ValueError(f"Parameter 'section' must be 1..{MAX_SECTION_LEN} non-empty characters.")
    return needle


def _section_at(sections: Sequence[Mapping[str, Any]], line_num: int) -> str | None:
    for sec in sections:
        if int(sec["start"]) <= line_num <= int(sec["end"]):
            return str(sec["title"])
    return None


def _match_section(sections: Sequence[Mapping[str, Any]], query: str) -> Mapping[str, Any]:
    needle = validate_section_query(query)
    for sec in sections:
        if str(sec["title"]) == query or str(sec["title"]).strip() == needle:
            return sec
    folded = needle.casefold()
    for sec in sections:
        if str(sec["title"]).strip().casefold() == folded:
            return sec
    raise ValueError(f"Section '{query}' not found in record.")


def sliced_record(
    root: Path,
    identifier: str,
    *,
    compact: bool = False,
    max_chars: int | None = None,
    line_start: int | None = None,
    line_end: int | None = None,
    section: str | None = None,
) -> dict[str, Any]:
    """Read a card via full_record and return compact metadata, section outline, and a bounded body slice."""
    if section is not None and (line_start is not None or line_end is not None):
        raise ValueError("Parameters 'section' and 'line_start'/'line_end' are mutually exclusive.")
    if line_end is not None and line_start is None:
        raise ValueError("Parameter 'line_end' requires 'line_start'.")
    if line_start is not None and line_end is not None and line_end < line_start:
        raise ValueError("Parameter 'line_end' must be >= 'line_start'.")

    record = full_record(root, identifier)
    body = str(record.get("body") or "")
    body_start = int(record.get("body_start", 1))
    body_lines = body.splitlines()
    total_file_lines = body_start + len(body_lines) - 1 if body_lines else body_start - 1

    sorted_headings = sorted(core.headings(body_lines).items())
    sections: list[dict[str, Any]] = []
    for pos, (idx, (level, title, _)) in enumerate(sorted_headings):
        sec_start = body_start + idx
        sec_end = (
            body_start + sorted_headings[pos + 1][0] - 1
            if pos + 1 < len(sorted_headings)
            else total_file_lines
        )
        sections.append({"title": title, "level": level, "start": sec_start, "end": sec_end})

    if section is not None:
        matched = _match_section(sections, section)
        slice_start = int(matched["start"])
        slice_end = int(matched["end"])
    elif line_start is not None:
        if not body_lines or line_start > total_file_lines:
            raise ValueError(f"Parameter 'line_start' ({line_start}) exceeds file line range ({total_file_lines}).")
        slice_start = max(line_start, body_start)
        slice_end = min(line_end, total_file_lines) if line_end is not None else total_file_lines
    else:
        slice_start = body_start
        slice_end = total_file_lines

    slice_lines = (
        body_lines[slice_start - body_start : slice_end - body_start + 1]
        if body_lines and slice_end >= slice_start
        else []
    )
    out: dict[str, Any] = {
        "id": record["id"],
        "type": record["type"],
        "title": record["title"],
        "direction": record.get("direction"),
        "path": record["path"],
        "revision": record["revision"],
        "status": record.get("status"),
        "due": record.get("due"),
        "aliases": list(record.get("aliases", ())),
        "body_start": body_start,
        "sections": sections,
    }
    if record.get("restricted"):
        out["restricted"] = True

    budget = max_chars if max_chars is not None else (DEFAULT_COMPACT_RECORD_MAX_CHARS if compact else None)
    base_cursor = {
        "body": "\n".join(slice_lines),
        "truncated": False,
        "lineStart": slice_start if slice_lines else None,
        "lineEnd": slice_end if slice_lines else None,
        "nextStart": None,
        "nextSection": None,
    }
    if budget is None:
        return {**out, **base_cursor}

    meta_probe = {**out, **base_cursor, "body": ""}
    if core.json_utf8_bytes(meta_probe) > budget:
        raise ValueError("max_chars is too small for record metadata and sections.")
    if not slice_lines:
        return meta_probe
    full_candidate = {**out, **base_cursor}
    if core.json_utf8_bytes(full_candidate) <= budget:
        return full_candidate

    lo, hi, best = 1, len(slice_lines) - 1, 0
    best_payload: dict[str, Any] | None = None
    while lo <= hi:
        mid = (lo + hi) // 2
        next_start = slice_start + mid
        cand = {
            **out,
            "body": "\n".join(slice_lines[:mid]),
            "truncated": True,
            "lineStart": slice_start,
            "lineEnd": slice_start + mid - 1,
            "nextStart": next_start,
            "nextSection": _section_at(sections, next_start),
        }
        if core.json_utf8_bytes(cand) <= budget:
            best = mid
            best_payload = cand
            lo = mid + 1
        else:
            hi = mid - 1
    if best == 0 or best_payload is None:
        raise ValueError("max_chars is too small for the first line of the requested slice.")
    return best_payload


def _quote(raw: dict[str, Any]) -> str | None:
    quote = raw.get("quote")
    if quote is not None and not isinstance(quote, str):
        raise ValueError("Parameter 'quote' must be a string.")
    return quote


def _message(exc: Exception, lang: str) -> str:
    text = str(exc) or exc.__class__.__name__
    if lang == "en":
        from .web.web_language import english_message

        return english_message(text)
    return text


def _check_quote(item: dict[str, Any], quote: str, actual: str, lang: str) -> None:
    normalized = " ".join(quote.split())
    matched = bool(normalized) and normalized in " ".join(actual.split())
    item["quoteMatched"] = matched
    if not matched:
        item["available"] = False
        item["error"] = (
            "Saved quotation does not match the current line text."
            if lang == "en"
            else "Сохранённая цитата не совпадает с текущим текстом строки."
        )


def verify_card_citation(reader: Any, index: int, raw: dict[str, Any], *, lang: str) -> dict[str, Any]:
    try:
        record, source = reader.open_citation(raw)
        item: dict[str, Any] = {
            "index": index,
            "available": True,
            "kind": "card",
            "id": record["id"],
            "title": record["title"],
            "path": source["path"],
            "start": source["start"],
            "end": source.get("end", source["start"]),
            "lines": source["lines"],
        }
        if "evidence" in source:
            item["evidence"] = source["evidence"]
        quote = _quote(raw)
        if quote is not None:
            # A card fragment also contains neighboring lines. Only the line
            # resolved by the fingerprint may substantiate the quotation.
            actual = next((row["text"] for row in source["lines"] if row["n"] == source["start"]), "")
            _check_quote(item, quote, actual, lang)
        return item
    except (ValueError, FileNotFoundError, OSError, UnicodeError) as exc:
        return {
            "index": index,
            "available": False,
            "kind": "card",
            "id": raw.get("id"),
            "line": raw.get("line"),
            "error": _message(exc, lang),
        }


def verify_path_citation(root: Path, index: int, raw: dict[str, Any], *, lang: str) -> dict[str, Any]:
    try:
        rel_path = raw["path"]
        if not isinstance(rel_path, str) or not rel_path.strip():
            raise ValueError("Missing or invalid string parameter 'path'.")
        line = raw.get("line")
        if type(line) is not int or line < 1:
            raise ValueError("Parameter 'line' must be a positive integer.")
        quote_text = _quote(raw)
        excerpt = search.read_lines(root, rel_path, line, line)
        actual = excerpt["text"]
        item: dict[str, Any] = {
            "index": index,
            "available": True,
            "kind": "path",
            "path": excerpt["path"],
            "line": excerpt["start"],
            "text": actual,
        }
        if quote_text is not None:
            _check_quote(item, quote_text, actual, lang)
        return item
    except (ValueError, FileNotFoundError, OSError, UnicodeError) as exc:
        return {
            "index": index,
            "available": False,
            "kind": "path",
            "path": raw.get("path"),
            "line": raw.get("line"),
            "error": _message(exc, lang),
        }


def verify_citations(root: Path, citations: Any, *, lang: str) -> dict[str, Any]:
    if not isinstance(citations, list) or not 1 <= len(citations) <= 20:
        raise ValueError("Parameter 'citations' must be a list of 1 to 20 citation objects.")
    reader = None
    results: list[dict[str, Any]] = []
    verified = 0
    failed = 0
    for index, raw in enumerate(citations):
        if not isinstance(raw, dict):
            failed += 1
            results.append({"index": index, "available": False, "error": "Citation entry must be an object."})
            continue
        has_card = raw.get("id") is not None or raw.get("ref") is not None
        has_path = raw.get("path") is not None
        if has_card and has_path:
            failed += 1
            results.append({
                "index": index,
                "available": False,
                "error": "Provide either ('id', 'line', 'ref') or ('path', 'line', optional 'quote'), not both.",
            })
            continue
        if has_card:
            if reader is None:
                reader = WorkspaceQuery(root)
            item = verify_card_citation(reader, index, raw, lang=lang)
        elif has_path:
            item = verify_path_citation(root, index, raw, lang=lang)
        else:
            failed += 1
            results.append({
                "index": index,
                "available": False,
                "error": "Citation must specify either ('id', 'line', 'ref') or ('path', 'line').",
            })
            continue
        if item["available"]:
            verified += 1
        else:
            failed += 1
        results.append(item)
    return {
        "items": results,
        "total": len(results),
        "verified": verified,
        "failed": failed,
        "allVerified": failed == 0,
    }

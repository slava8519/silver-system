"""Shared projections for full card reads and verification of quoted source lines."""

from __future__ import annotations

from pathlib import Path
from typing import Any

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

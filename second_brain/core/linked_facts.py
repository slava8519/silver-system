"""Identify a projection only while its managed entry still matches the reviewed evidence."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from . import evidence, state_store, storage


def marker(event: Mapping[str, Any]) -> dict[str, Any]:
    # Renames and shifted line numbers preserve the stable ID and passage fingerprint.
    refs = [[source.get(k) for k in ("id", "ref", "quote", "section")] for source in event["sources"]]
    data = [event["text"], event.get("date"), event.get("author"), refs]
    if event.get("dateEvidence"):
        data.append(event["dateEvidence"])
    if event.get("reportedOn"):
        data.extend((event["reportedOn"], event.get("reportedEvidence")))
    return {"entry": event.get("entryId") or event.get("id"), "digest": hashlib.sha256(json.dumps(data).encode()).hexdigest()}


def closed_binding(event: Mapping[str, Any], fact: str) -> dict[str, str]:
    """Seal only the historical fields common to live events and restored journal versions."""
    refs = [[*evidence.source_identity(s), s.get("section")] for s in event["sources"]]
    data = [event["text"], event["date"], refs]
    return {"factId": fact, "date": event["date"], "digest": hashlib.sha256(json.dumps(data).encode()).hexdigest()}


def bindings(root: Path, kind: str, identifier: str) -> dict[str, Any]:
    """Require one distinct local entry per fact before editing or diagnosing a card."""
    present, links = state_store.get_domain(root, kind, identifier, "linkedFacts")
    return validate_bindings(links) if present else {}


def validate_bindings(links: object) -> dict[str, Any]:
    """Check persisted mappings, including old records with a reused entry ID."""
    if not isinstance(links, dict) or not all(
        isinstance(value, dict) and isinstance(value.get("entry"), str) and value["entry"]
        and isinstance(value.get("digest"), str) and value["digest"]
        for value in links.values()
    ):
        raise storage.ConflictError("Проверьте соответствие фактов событиям карточки.")
    if len({link["entry"] for link in links.values()}) != len(links):
        raise storage.ConflictError("С одной записью связано несколько фактов. Сверьте историю с оригиналом.")
    return links


def fact_id(root: Path, kind: str, identifier: str, event: Mapping[str, Any]) -> str | None:
    """Never infer identity from coincident dates, wording, or even a shared document."""
    if (event.get("manual") or event.get("protected") or event.get("deleted") or event.get("splitParts")
            or event.get("author") != "ai" or not event.get("sources")
            or any(s.get("unavailable") or not s.get("available", True) for s in event["sources"])):
        return None
    present, links = state_store.get_domain(root, kind, identifier, "linkedFacts")
    if not present or not isinstance(links, dict):
        return None
    current = marker(event)
    matches = [key for key, link in links.items() if isinstance(link, dict) and link.get("entry") == current["entry"]]
    if len(matches) == 1 and current["entry"] and links[matches[0]] == current:
        return str(matches[0])
    return None

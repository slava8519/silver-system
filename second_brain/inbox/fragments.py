"""Revisit an unused part of a reviewed line without reopening its original decisions."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from ..core import state_store, storage
from .event_sources import event_sources, fragment_key, fragment_log, validate_fragment
from .inbox import Inbox
from .intake_history import intake_fact_id, project_fact, required, validated_targets
from .recovery_store import Row
from .routing import Routing


def fragment_rows(root: Path, source: str) -> Iterator[Row]:
    """Expose the review identity and destinations alongside the immutable initial journal."""
    for saved in fragment_log(root, source).values():
        if "factId" in saved:
            yield {"kind": "fragment", **{k: saved[k] for k in (
                "line", "direction", "factId", "targets", "initialDate", "initialReportedOn",
            ) if k in saved}}
        for ref in saved.get("references", []):
            yield {"kind": "fragment_reference", "line": saved["line"], "direction": saved["direction"],
                   "cardId": ref["cardId"], "entryId": ref["entryId"]}


def register_fragment_refs(
    root: Path, record: Mapping[str, Any], sources: Sequence[Mapping[str, Any]], entry_id: str,
) -> None:
    """Audit the accepted citations on the same staged copy as their event correction."""
    for ref in sources:
        if ref.get("reviewed_fragment") is not True:
            continue
        direction = record["id"] if record["type"] == "direction" else record["direction"]
        source, line, quote = ref["source_id"], ref["line"], ref["quote"]
        log = fragment_log(root, source)
        key = fragment_key(line, quote)
        saved = log.setdefault(key, {"line": line, "quote": quote, "direction": direction,
                                     "reason": ref["review_reason"]})
        if saved["direction"] != direction:
            raise storage.ConflictError("У проверенной цитаты уже есть другое направление.")
        references = saved.setdefault("references", [])
        prior = next((r for r in references if r["cardId"] == record["id"] and r["entryId"] == entry_id), None)
        if prior:
            if prior["reason"] != ref["review_reason"]:
                raise storage.ConflictError("Причина повторной сверки цитаты отличается от сохранённой.")
            continue
        references.append({"cardId": record["id"], "entryId": entry_id, "reason": ref["review_reason"]})
        state_store.write_domain(root, "receipt", source, "reviewedFragments", log)


def recover_fragment(root: Path, action: Row) -> Row:
    """Project a verified, independent excerpt on a staged copy using current permissions."""
    allowed = {"kind", "reason", "source_id", "direction", "line", "quote", "text", "targets", "sources",
               "fact_key", "date", "date_basis", "reported_on", "reported_basis", "visibility"}
    if action.get("kind") != "fragment" or set(action) - allowed or action.get("visibility", "shared") != "shared":
        raise ValueError("Для нового фрагмента нужен независимый общий факт без переопределения решений.")
    source, direction = required(action, "source_id"), required(action, "direction")
    quote, reason = required(action, "quote"), required(action, "reason")
    if not any(ch.isalpha() for ch in reason) or reason.splitlines() != [reason] or len(reason) > 600:
        raise ValueError("Кратко опишите причину повторной сверки фрагмента.")
    if "fact_key" in action:
        required(action, "fact_key")
    line = action.get("line")
    if type(line) is not int or line < 1:
        raise ValueError("Укажите строку проверенного оригинала.")
    targets = validated_targets(action)
    if not targets:
        raise ValueError("Укажите адресатов повторно разобранного фрагмента.")
    routing = Routing(root)
    rule = routing.rule(routing.direction(direction))
    if rule.get("error") or not any("event" in rule[k] for k in ("project_fields", "direction_fields")):
        raise ValueError("Правило направления не разрешает добавление событий.")
    validate_fragment(Inbox(root), source, line, quote, direction)
    refs, info = event_sources(root, {"id": source}, action)
    fact_id = intake_fact_id(source, action)
    text = required(action, "text") if "text" in action else quote
    log = fragment_log(root, source)
    key = fragment_key(line, quote)
    prior = log.get(key)
    identity = {"line": line, "quote": quote, "direction": direction, "reason": reason, "factId": fact_id, "text": text}
    if prior and any(prior.get(k) != v for k, v in identity.items()):
        raise storage.ConflictError("Фрагмент уже разобран. Сверьте текст, основание и ключ ранее принятого факта.")
    result = project_fact(root, {
        "fact_id": fact_id, "text": text, "direction": direction, "targets": targets,
        "date": info.get("date"), "date_basis": info.get("dateEvidence"),
        "reported_on": info.get("reportedOn"), "reported_basis": info.get("reportedEvidence"),
        "sources": refs, "recovering": True,
    })
    if any(row["history"] in ("closed", "not_permitted") for row in result["items"]):
        raise storage.ConflictError("Для нового фрагмента проверьте разрешения и открытые планы адресатов.")
    if not any(row["history"] == "needs_review" or row["summary"] == "needs_review" for row in result["items"]):
        saved = prior or {**identity, "targets": [], "initialDate": info.get("date"),
                          "initialReportedOn": info.get("reportedOn")}
        for item in result["items"]:
            target = {k: item[k] for k in ("kind", "id", "plan_id", "entry_id") if k in item}
            if target not in saved["targets"]:
                saved["targets"].append(target)
        state_store.write_domain(root, "receipt", source, "reviewedFragments", {**log, key: saved})
    return {**result, "sourceId": source, "line": line, **info}

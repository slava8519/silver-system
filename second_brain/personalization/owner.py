"""Owner-only projection and simulation. The web server binds this to a one-use review."""
from __future__ import annotations

from .model import OPTIONAL, RULE, Row, context, fields, slot, validate_id, validate_rule
from .repository import MODES, Book, card_path, edited_fields
from .selection import resolve
from .transitions import (activate, create, decide, fresh, prune, reconcile, record_signal, same_slot,
                          support)


def view(book: Book) -> Row:
    public = {k: book.control[k] for k in MODES | {"cleaned_at"}}
    items = []
    observations = []
    if not book.fatal:
        for i in book.items.values():
            status = book.status(i)
            row = {k: i[k] for k in ("id", "origin", "channel", "created_at", "approved_at", "replaces",
                                      "contract", "signal_count", "derived_from") if k in i}
            row.update(i["rule"], revision=book.revisions[i["id"]], status=status,
                       events=[dict(action=e["action"], at=e["at"]) for e in i["events"]])
            if i["origin"] == "feedback" and status == "proposed":
                count = support(book, i["rule"])
                if count < 2:
                    continue
                row["signal_count"] = count
            if i["id"] in book.review:
                raw = book.raw.get(card_path(book.root, i["id"], i["rule"]))
                if raw:
                    row["edited"] = edited_fields(raw)
            items.append(row)
        recent = [s for s in book.control["signals"] if fresh(book, s["at"])]
        choices: dict[tuple[str, ...], set[str]] = {}
        for signal in recent:
            rule = signal["rule"]
            choices.setdefault(slot(rule), set()).add(rule["value"])
        for signal in recent:
            rule = signal["rule"]
            observations.append(dict(rule, conflict=len(choices[slot(rule)]) > 1, event_id=signal["event_id"],
                                     task_id=signal["task_id"], at=signal["at"]))
    return dict(public, vault=book.root.name, revision=book.revision(), issues=sorted(book.issues),
                directions=[dict(id=k, title=v) for k, v in book.catalog.directions.items()],
                projects=[dict(id=k, title=v["title"], direction_id=v["direction_id"])
                          for k, v in book.catalog.projects.items() if v["direction_id"] in book.catalog.directions],
                items=sorted(items, key=lambda x: x["created_at"], reverse=True), signals=observations)


def _settings(book: Book, data: Row, action: str) -> Row:
    if action == "configure":
        fields(data, MODES)
        if any(type(x) is not bool for x in data.values()):
            raise ValueError("invalid_fields")
        book.control.update(data)
        return {"status": "configured"}
    if action == "clear_signals":
        fields(data, set(), {"event_id"})
        if "event_id" in data:
            validate_id(data["event_id"])
        book.control["signals"] = [s for s in book.control["signals"]
                                   if "event_id" in data and s["event_id"] != data["event_id"]]
        reconcile(book)
        return {"status": "cleared"}
    fields(data, RULE | {"task_id", "event_id"}, {"scope_id"})
    event, task = data.pop("event_id"), data.pop("task_id")
    validate_id(event)
    validate_id(task)
    validate_rule(data, basic=True)
    return record_signal(book, data, event, task)


def _change(book: Book, data: Row, action: str) -> Row:
    if action in ("configure", "signal", "clear_signals"):
        return _settings(book, data, action)
    if action != "save":
        fields(data, {"id"})
    item = None
    if "id" in data:
        identifier = data.pop("id")
        validate_id(identifier)
        item = book.items.get(identifier)
        if not item:
            raise ValueError("missing")
    if action == "save":
        fields(data, RULE, OPTIONAL | {"term", "steps"})
        validate_rule(data)
    if action != "save" and item is None:
        raise ValueError("missing")
    rule = data if action == "save" or not item else item["rule"]
    request = context(rule)
    result: Row = {"before": resolve(book, request)}
    if not book.control["enabled"] and (action in ("accept", "resume", "restore")
                                        or action == "save" and book.control["members"]):
        raise ValueError("disabled")
    if action in ("save", "accept"):
        book.control["enabled"] = True
        activated = activate(book, rule, item, accept=action == "accept")
        result.update(status="active", id=activated["id"], replaces=activated["replaces"])
    elif action == "restore" and item:
        if book.status(item) not in ("revoked", "rejected", "expired", "superseded"):
            raise ValueError("invalid_transition")
        restored = dict(rule)
        restored.pop("valid_until", None)
        if same_slot(book, restored, ("proposed",)):
            raise ValueError("duplicate")
        proposal = create(book, restored, "owner_entry", "proposed", source=item["id"])
        result.update(status="proposed", id=proposal["id"])
    elif item:
        decide(book, action, item)
        result.update(status="forgotten" if action == "forget" else item["status"], id=item["id"])
    if item and item["origin"] == "feedback" and action in ("accept", "save", "reject"):
        book.control["signals"] = [s for s in book.control["signals"] if slot(s["rule"]) != slot(item["rule"])]
    result["after"] = resolve(book, request)
    return result


def simulate(book: Book, payload: Row) -> Row:
    if book.fatal:
        raise ValueError("damaged")
    if not isinstance(payload, dict) or not isinstance(payload.get("action"), str):
        raise ValueError("invalid_fields")
    data = dict(payload)
    action = data.pop("action")
    revision = book.revision()
    before = dict(book.revisions)
    prune(book)
    reconcile(book)
    signal_count = len(book.control["signals"])
    result = _change(book, data, action)
    result["affected_signals"] = max(0, signal_count - len(book.control["signals"]))
    result["affected"] = sorted(k for k in before if before[k] != book.revisions.get(k))
    result["revision"] = revision
    return result

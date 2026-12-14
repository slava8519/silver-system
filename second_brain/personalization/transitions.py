"""Owner and proposal transitions on a temporary Book. Only the facade publishes."""
from __future__ import annotations

from datetime import timedelta
import uuid

from .model import CONTRACT, Row, digest, slot, utc, validate_rule
from .repository import Book, card_path

WINDOW = timedelta(days=30)


def fresh(book: Book, at: str) -> bool:
    return utc(book.now) - WINDOW < utc(at) <= utc(book.now)


def valid(book: Book, rule: Row) -> str | None:
    validate_rule(rule)
    if "valid_until" in rule and utc(rule["valid_until"]) <= utc(book.now):
        raise ValueError("invalid_date")
    return book.catalog.binding(rule)


def transition(book: Book, item: Row, status: str, action: str) -> None:
    if item["id"] in book.review and status in ("superseded", "revoked"):
        content = book.raw.get(card_path(book.root, item["id"], item["rule"]))
        if content is not None:
            item["reviewed_digest"] = digest(content)
    item["status"] = status
    item["events"].append(dict(action=action, at=book.now))
    if status == "active":
        item.update(approved_at=book.now, approved_via="owner_web", approved_digest=item["digest"])
    book.note(item)


def create(book: Book, rule: Row, origin: str, status: str, *, channel: str = "owner_web",
           request_id: str | None = None, replaces: str | None = None, source: str | None = None,
           signal_count: int | None = None) -> Row:
    direction = valid(book, rule)
    event = {"action": "save" if status == "active" else "propose", "at": book.now}
    if request_id:
        event["request_id"] = request_id
    item: Row = dict(id=str(uuid.uuid4()), rule=rule, status=status, created_at=book.now,
                     origin=origin, channel=channel, events=[event], replaces=replaces, direction_id=direction)
    if status == "active":
        item.update(approved_at=book.now, approved_via="owner_web")
    if source:
        item["derived_from"] = source
    if signal_count:
        item["signal_count"] = signal_count
    if rule["operation"] == "workflow":
        item["contract"] = CONTRACT
    book.note(item, new=True)
    return item


def same_slot(book: Book, rule: Row, statuses: tuple[str, ...]) -> list[Row]:
    return [i for i in book.items.values() if slot(i["rule"]) == slot(rule) and book.status(i) in statuses]


def forget(book: Book, item: Row) -> None:
    # Follow the full lineage, including edits that changed scope. An unreviewed
    # proposal alone must never delete the unrelated rule it could have replaced.
    ids = {item["id"]}
    slots = {slot(item["rule"])}
    while True:
        before = len(ids), len(slots)
        for key, candidate in book.items.items():
            parents = {v for v in (candidate.get("replaces"), candidate.get("derived_from")) if v}
            if (key in ids or ids & parents or slot(candidate["rule"]) in slots
                    and candidate["status"] in ("proposed", "rejected")):
                ids.update({key} | parents)
                slots.add(slot(candidate["rule"]))
        if (len(ids), len(slots)) == before:
            break
    for key in ids:
        book.remove(key)
    receipts = book.control["receipts"]
    for request_id in list(receipts):
        if receipts[request_id]["id"] in ids:
            del receipts[request_id]
            book.control["gone"][request_id] = book.now
    book.control["signals"] = [s for s in book.control["signals"] if slot(s["rule"]) not in slots]


def prune(book: Book) -> None:
    ctrl = book.control
    ctrl["gone"] = {k: at for k, at in ctrl["gone"].items() if fresh(book, at)}
    ctrl["signals"] = [s for s in ctrl["signals"] if fresh(book, s["at"])]
    ctrl["cleaned_at"] = book.now


def signals(book: Book, rule: Row) -> list[Row]:
    result = []
    for s in book.control["signals"]:
        if slot(s["rule"]) == slot(rule) and fresh(book, s["at"]):
            try:
                if s["direction_id"] == book.catalog.binding(s["rule"]):
                    result.append(s)
            except ValueError:
                continue
    return result


def support(book: Book, rule: Row) -> int:
    votes = signals(book, rule)
    if any(v["rule"]["value"] != rule["value"] for v in votes):
        return 0
    return len({v["task_id"] for v in votes})


def reconcile(book: Book) -> None:
    for item in list(book.items.values()):
        if item["origin"] != "feedback" or item["status"] != "proposed" or item["id"] in book.review:
            continue
        count = support(book, item["rule"])
        if count < 2:
            book.remove(item["id"])
        elif count != item["signal_count"]:
            item["signal_count"] = count
            book.note(item)


def record_signal(book: Book, rule: Row, event_id: str, task_id: str) -> Row:
    if not book.control["enabled"] or not book.control["learning"]:
        raise ValueError("disabled")
    direction = valid(book, rule)
    entries = book.control["signals"]
    for entry in entries:
        if entry["event_id"] == event_id:
            if entry["task_id"] != task_id or entry["rule"] != rule:
                raise ValueError("conflict")
            return {"status": "duplicate"}
    if len(entries) >= 1000:
        raise ValueError("queue_full")
    entries.append(dict(at=book.now, event_id=event_id, task_id=task_id, rule=rule, direction_id=direction))
    reconcile(book)
    count = support(book, rule)
    result: Row = {"status": "recorded", "count": count}
    if (count < 2 or same_slot(book, rule, ("proposed", "needs_review"))
            or any(i["rule"]["value"] == rule["value"] for i in same_slot(book, rule, ("active", "paused")))
            or any(i["rule"]["value"] == rule["value"] and fresh(book, i["events"][-1]["at"])
                   for i in same_slot(book, rule, ("rejected",)))
            or sum(i["origin"] == "feedback" and i["status"] == "proposed" for i in book.items.values()) >= 5):
        return result
    item = create(book, rule, "feedback", "proposed", signal_count=count)
    return dict(status="proposed", id=item["id"], count=count)


def decide(book: Book, action: str, item: Row) -> None:
    status = book.status(item)
    if action == "forget":
        forget(book, item)
    elif action == "reject" and status == "proposed":
        transition(book, item, "rejected", action)
    elif action == "pause" and status == "active":
        transition(book, item, "paused", action)
    elif action == "resume" and status == "paused":
        valid(book, item["rule"])
        if same_slot(book, item["rule"], ("active", "needs_review")):
            raise ValueError("conflict")
        transition(book, item, "active", action)
    elif action == "revoke" and status in ("active", "paused", "needs_review"):
        transition(book, item, "revoked", action)
    else:
        raise ValueError("invalid_transition")


def activate(book: Book, rule: Row, previous: Row | None, *, accept: bool) -> Row:
    valid(book, rule)
    if previous:
        allowed = ("proposed",) if accept else ("active", "paused", "needs_review", "proposed", "expired")
        if book.status(previous) not in allowed:
            raise ValueError("invalid_transition")
    targets = [i for i in same_slot(book, rule, ("active", "paused", "needs_review")) if i is not previous]
    if len(targets) > 1 or any(book.status(i) == "needs_review" for i in targets):
        raise ValueError("conflict")
    if previous and targets and previous["status"] != "proposed":
        raise ValueError("conflict")
    target = targets[0] if targets else None
    if target:
        transition(book, target, "superseded", "replace")
    replaces = target["id"] if target else None
    if previous and accept:
        previous["replaces"] = replaces
        transition(book, previous, "active", "accept")
        return previous
    source = None
    if previous:
        transition(book, previous, "superseded", "replace")
        if target:
            source = previous["id"]
        else:
            replaces = previous["id"]
    return create(book, rule, "owner_entry", "active", replaces=replaces, source=source)

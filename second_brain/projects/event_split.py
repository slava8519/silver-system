"""Decompose a verified Inbox entry on a recovery stage, retaining its original identity."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from ..core import evidence, state_store, storage
from ..core.event_calendar import remap_event_basis
from ..core.project_layout import parse_layout
from ..core.text_utils import require_line
from ..inbox import api as intake
from ..project_records import api as records

Row = dict[str, Any]
_FIELDS = {"fact_key", "line", "quote", "sources", "targets"}
_NEW_FIELDS = {"text", "date", "date_basis", "reported_on", "reported_basis"}


def _key(source: Mapping[str, Any]) -> tuple[Any, ...]:
    return tuple(source.get(k) for k in ("id", "line", "quote"))


def _events(root: Path, card: Mapping[str, Any]) -> dict[str, Row]:
    _, rows, _ = parse_layout(card, root=root, strict=True)
    return {entry["entryId"]: entry for entry, _, _ in rows
            if entry["field"] == "event" and entry.get("entryId")}


def _editable(root: Path, events: dict[str, Row], identifier: str) -> Row:
    event = events.get(identifier)
    if (not event or not event.get("sources") or event["author"] != "ai"
            or event.get("manual") or event.get("protected") or event.get("acceptedByOwner")):
        raise storage.ConflictError("Проверьте рабочую запись, её основания и ручные решения перед разделением.")
    for ref in event["sources"]:
        records.verify_source(root, ref)
    intake.verify_event_visibility(root, event["sources"])
    return event


def _verified_lines(root: Path, card_id: str, direction: str, parent: Row) -> dict[int, list[str]]:
    """Bind the parent to a completed decision and any other lines to reviewed context."""
    ref = parent["sources"][0]
    source = ref["id"]
    if not evidence.is_original_path(ref["path"]) or len(Path(ref["path"]).parts) != 3:
        raise ValueError("Разделить можно событие из проверенного оригинала Входящих.")
    routes = intake.receipt_routes(root, source)
    jobs = intake.journal(root, source)
    found = []
    context: set[int] = set()
    reserved: set[int] = set()
    for action, step in intake.completed_steps(jobs):
        line = action["line"]
        if (step["kind"] == "context" and "same_as" not in action and not action.get("personal")
                and not action.get("skip") and action.get("visibility", "shared") == "shared"):
            context.add(line)
            continue
        reserved.add(line)
        if step["kind"] not in ("direction_event", "project_event"):
            continue
        route = routes.get(step["eventId"], {})
        target = route.get("cardId", action.get("project") or action["direction"])
        if (target == card_id and route.get("direction", action["direction"]) == direction
                and (line, action["quote"]) == (ref["line"], ref["quote"])
                and (action.get("text") or action["quote"]) == parent["text"]):
            found.append(action)
    if len(found) != 1:
        raise storage.ConflictError("Не удалось однозначно сверить событие с квитанцией разбора.")
    blocked: dict[int, list[str]] = {line: [] for line in context - reserved}
    blocked[ref["line"]] = []
    for job in jobs.values():
        for action in job["actions"]:
            if action is found[0]:
                continue
            line = action["line"]
            if line in blocked and (action["kind"] != "context" or "same_as" in action
                                    or action.get("personal") or action.get("skip") or not job["done"]):
                blocked[line].append(action["quote"])
            refs = action.get("sources")
            for other in refs if isinstance(refs, list) else ():
                if (isinstance(other, dict) and type(other.get("line")) is int
                        and other["line"] in blocked and other.get("source_id", source) == source
                        and other.get("path", ref["path"]) == ref["path"]):
                    quote = other.get("quote")
                    blocked[other["line"]].append(quote if isinstance(quote, str) else "")
    for item in intake.fragment_log(root, source).values():
        if any(r["cardId"] == card_id and r["entryId"] in parent.get("splitParts", [])
               for r in item.get("references", [])):
            continue
        if item["line"] in blocked:
            blocked[item["line"]].append(item["quote"])
    return blocked


def _inherit_message(root: Path, parent: Row, refs: list[Row], info: Row) -> None:
    """Append only the parent's message proof, preserving the child's citation indices."""
    day = parent.get("reportedOn")
    if day is None:
        return
    if info.get("reportedOn"):
        if info["reportedOn"] != day:
            raise storage.ConflictError("У частей сообщения не может быть разных дат сообщения.")
        return
    previous = parent["sources"]
    basis = parent.get("reportedEvidence")
    if basis:
        positions = [basis[k] for k in ("source", "anchor_source") if k in basis]
    else:
        positions = [i for i, ref in enumerate(previous)
                     if ref["id"] == previous[0]["id"] and evidence.dated_quote(day, [ref])][:1]
    if not positions or any(type(i) is not int or not 0 <= i < len(previous) for i in positions):
        raise storage.ConflictError("Нет подтверждения даты исходного сообщения.")
    for i in positions:
        if not any(_key(r) == _key(previous[i]) for r in refs):
            refs.append(previous[i])
    if len(refs) > 8:
        raise ValueError("У части события может быть не более восьми источников.")
    if basis:
        basis = remap_event_basis(basis, previous, refs)
    basis = intake.confirmed_message_basis(root, day, refs, basis)
    info["reportedOn"] = day
    if basis:
        info["reportedEvidence"] = basis


def _part(
    root: Path, part: Row, parent: Row, direction: str, allowed: dict[int, list[str]], events: dict[str, Row],
) -> Row:
    existing = "existing_entry_id" in part
    if set(part) - _FIELDS - ({"existing_entry_id"} if existing else _NEW_FIELDS):
        raise ValueError("Для новой части укажите её текст и основания. Для прежней записи сохраните её содержание.")
    primary = parent["sources"][0]
    line = part.get("line", primary["line"])
    key = require_line(part.get("fact_key"), "fact_key")
    if type(line) is not int or line not in allowed or len(key) > 128:
        raise ValueError("Проверьте ключ части и строку исходной записи или свободного контекста.")
    quote = intake.history_field(part, "quote")
    if len(quote) > 600 or not any(c.isalnum() for c in quote):
        raise ValueError("Укажите цитату части длиной до 600 символов.")
    full = intake.Inbox(root).evidence(primary["id"], line)["text"]
    start = full.find(quote)
    if (start < 0 or start != full.rfind(quote)
            or start and full[start - 1].isalnum() and quote[0].isalnum()
            or full[start + len(quote):start + len(quote) + 1].isalnum() and quote[-1].isalnum()
            or any(intake.quotes_overlap(full, quote, other) for other in allowed[line])):
        raise storage.ConflictError("Нужна однозначная цитата без пересечения с другим решением.")
    allowed[line].append(quote)
    selected = dict(part, line=line, quote=quote, direction=direction, kind="project_event")
    refs, info = intake.event_sources(root, {"id": primary["id"]}, selected)
    refs = [dict(records.verify_source(root, ref)) for ref in refs]
    targets = intake.validated_targets(part)
    out: Row = {"factKey": key, "line": line, "quote": quote, "targets": targets, "reused": existing}
    if existing:
        identifier = intake.history_field(part, "existing_entry_id")
        row = _editable(root, events, identifier)
        if (identifier == parent["entryId"] or row.get("splitParts") or row.get("splitFrom") not in
                (None, parent["entryId"]) or not any(_key(ref) == _key(row["sources"][0]) for ref in refs[1:])):
            raise storage.ConflictError("Сверьте основную цитату и ID существующего факта в этой же карточке.")
        out.update(entryId=identifier, text=row["text"], sources=row["sources"], date=row.get("date"),
                   dateEvidence=row.get("dateEvidence"), reportedOn=row.get("reportedOn"),
                   reportedEvidence=row.get("reportedEvidence"))
    else:
        _inherit_message(root, parent, refs, info)
        text = records.validate_entry_text(part.get("text"))
        out.update(text=text, sources=refs, date=info.get("date"), dateEvidence=info.get("dateEvidence"),
                   reportedOn=info.get("reportedOn"), reportedEvidence=info.get("reportedEvidence"))
    return out


def _parts(
    root: Path, raw: Any, card_id: str, direction: str, parent: Row, events: dict[str, Row],
) -> list[Row]:
    if not isinstance(raw, list) or not 2 <= len(raw) <= 12 or not all(isinstance(p, dict) for p in raw):
        raise ValueError("Укажите от двух до двенадцати самостоятельных фактов.")
    allowed = _verified_lines(root, card_id, direction, parent)
    primary = parent["sources"][0]
    # A formerly free context line may already have been recovered in this card.
    # Older context corrections did not add decisions to the original Inbox journal.
    for event in events.values():
        if event.get("entryId") in parent.get("splitParts", []) or not event.get("sources"):
            continue
        ref = event["sources"][0]
        if ref["id"] == primary["id"] and ref["line"] != primary["line"] and ref["line"] in allowed:
            allowed[ref["line"]].append(ref["quote"])
    parts = [_part(root, p, parent, direction, allowed, events) for p in raw]
    original = intake.Inbox(root).evidence(primary["id"], primary["line"])["text"]
    if not any(p["line"] == primary["line"] and intake.quotes_overlap(original, p["quote"], primary["quote"])
               for p in parts):
        raise ValueError("Сохраните хотя бы одну часть исходной цитаты.")
    if (len({p["factKey"] for p in parts}) != len(parts)
            or len({" ".join(p["text"].casefold().split()) for p in [parent, *parts]}) != len(parts) + 1):
        raise ValueError("У каждой части должны быть собственные ключ, формулировка и цитата.")
    if parent.get("date") and not any(p["date"] == parent["date"] for p in parts):
        raise storage.ConflictError("Укажите исходную подтверждённую дату для соответствующего факта.")
    for p in parts:
        stable = intake.recovery_store.encode(["split", card_id, parent["entryId"], p["factKey"]])
        p["factId"] = intake.recovery_store.digest(stable)
        p.setdefault("entryId", "ev_" + p["factId"][:12])
    if len({p["entryId"] for p in parts}) != len(parts):
        raise storage.ConflictError("У одного факта не может быть двух мест в составе записи.")
    return parts


def _register_extensions(root: Path, card: Mapping[str, Any], parent: Row, parts: list[Row], reason: str) -> None:
    """Reserve reviewed excerpts outside the old quotation against an independent fragment replay."""
    primary = parent["sources"][0]
    for part in parts:
        if part["line"] == primary["line"] and part["quote"] in primary["quote"]:
            continue
        ref = dict(reviewed_fragment=True, review_reason=reason, source_id=primary["id"],
                   line=part["line"], quote=part["quote"])
        intake.register_fragment_refs(root, card, [ref], part["entryId"])


def _verify_split(root: Path, card_id: str, entry_id: str, parts: list[Row]) -> None:
    _, _, card, _ = records.load_stream_card(root, card_id)
    events = _events(root, card)
    parent = _editable(root, events, entry_id)
    if parent.get("splitParts") != [p["entryId"] for p in parts]:
        raise storage.ConflictError("Состав разделённого события изменился.")
    for part in parts:
        row = _editable(root, events, part["entryId"])
        if (row.get("splitFrom") != entry_id or row.get("splitKey") != part["factKey"] or row["text"] != part["text"]
                or any(part[k] is not None and row.get(k) != part[k]
                       for k in ("date", "dateEvidence", "reportedOn", "reportedEvidence"))
                or list(map(_key, row["sources"]))[:len(part["sources"])] != list(map(_key, part["sources"]))):
            raise storage.ConflictError("Изменены основания, состав или текст части события.")
        # A later reviewed correction may have dated a previously undated child.
        # Recheck that proof and project the current fact when replaying its links.
        if row.get("date"):
            intake.confirmed_date_basis(root, row["date"], row["sources"], row.get("dateEvidence"))
        if row.get("reportedOn"):
            intake.confirmed_message_basis(root, row["reportedOn"], row["sources"], row.get("reportedEvidence"))
        for key in ("date", "dateEvidence", "reportedOn", "reportedEvidence", "sources"):
            part[key] = row.get(key)


def _write_parts(
    root: Path, card_id: str, parent: Row, parts: list[Row], signature: str, events: dict[str, Row],
) -> None:
    _, _, card, _ = records.load_stream_card(root, card_id)
    entries = records.load_entries_state(root, card)
    replaced: dict[str, str] = {}
    for part in parts:
        if part["reused"]:
            if events[part["entryId"]].get("splitFrom"):
                raise storage.ConflictError("Существующий факт уже относится к составной записи.")
            continue
        if part["entryId"] in entries or any(
            row["text"] == part["text"] and any(_key(ref) == _key(part["sources"][0]) for ref in row["sources"])
            for row in events.values()
        ):
            raise storage.ConflictError("Факт уже записан. Сверьте его ID перед разделением.")
        records.write_update(root, card_id, field="event", text=part["text"], revision=card["revision"],
                             sources=part["sources"], date=part["date"], date_basis=part["dateEvidence"],
                             reported_on=part["reportedOn"], reported_basis=part["reportedEvidence"])
        _, _, card, _ = records.load_stream_card(root, card_id)
        saved = records.load_entries_state(root, card)
        added = saved.keys() - entries.keys()
        if len(added) != 1 or entries.keys() - saved.keys():
            raise storage.ConflictError("Не удалось сохранить отдельный факт без дублирования.")
        replaced[added.pop()] = part["entryId"]
        entries = saved
    # Fresh clean Markdown entries do not embed IDs. Assign stable IDs before
    # publishing or linking so preview, apply and compensation all agree.
    for generated, stable in replaced.items():
        entries[stable] = entries.pop(generated)
    for part in parts:
        entries[part["entryId"]].update(splitFrom=parent["entryId"], splitKey=part["factKey"])
    entries[parent["entryId"]].update(splitParts=[p["entryId"] for p in parts], splitDigest=signature)
    state_store.write_domain(root, card["type"], card_id, "entries", entries)


def _links(root: Path, card_id: str, direction: str, parts: list[Row]) -> list[Row]:
    items: list[Row] = []
    for p in parts:
        if not p["targets"]:
            continue
        result = intake.sync_fact(root, dict(
            fact_id=p["factId"], direction=direction, text=p["text"], sources=p["sources"], date=p["date"],
            date_basis=p["dateEvidence"], reported_on=p["reportedOn"], reported_basis=p["reportedEvidence"],
            origin_id=card_id, origin_entry_id=p["entryId"], recovering=True, targets=p["targets"],
        ))
        if any(row["history"] in ("closed", "not_permitted") for row in result["items"]):
            raise storage.ConflictError("Проверьте разрешения и открытые планы адресатов этой части события.")
        items.extend(dict(r, factKey=p["factKey"]) for r in result["items"])
    return items


def split_event(root: Path, action: dict[str, Any]) -> dict[str, Any]:
    """Stage a lossless, repeatable split. The recovery group owns publication and undo."""
    if action.get("kind") != "split" or set(action) - {"kind", "reason", "card_id", "entry_id", "parts"}:
        raise ValueError("Для разделения укажите исходную карточку, запись, части и основание.")
    reason = require_line(action.get("reason"), "reason")
    card_id = intake.history_field(action, "card_id")
    entry_id = intake.history_field(action, "entry_id")
    path, _, card, _ = records.load_stream_card(root, card_id)
    direction = card_id if card["type"] == "direction" else card.get("direction")
    if not direction:
        raise ValueError("Проверьте направление исходной записи.")
    routing = intake.Routing(root)
    rule = routing.rule(routing.direction(direction))
    if rule.get("error") or "event" not in rule[card["type"] + "_fields"]:
        raise storage.ConflictError("Правило направления не разрешает разделение событий.")
    events = _events(root, card)
    parent = _editable(root, events, entry_id)
    if parent.get("splitFrom"):
        raise storage.ConflictError("Проверьте исходную запись перед повторным разделением.")
    parts = _parts(root, action.get("parts"), card_id, direction, parent, events)
    signature = intake.recovery_store.digest(intake.recovery_store.encode(
        [{k: v for k, v in p.items() if k != "targets"} for p in action["parts"]]))
    existing = records.load_entries_state(root, card)[entry_id]
    if existing.get("splitParts"):
        if existing.get("splitDigest") != signature:
            raise storage.ConflictError("Запись уже разделена иначе. Сверьте прежнее решение.")
    else:
        _write_parts(root, card_id, parent, parts, signature, events)
        _register_extensions(root, card, parent, parts, reason)
    _verify_split(root, card_id, entry_id, parts)
    linked = _links(root, card_id, direction, parts)
    changed = not existing.get("splitParts") or any(
        item.get("history") == "added" or item.get("summary") == "updated"
        or item.get("sources_added") or item.get("date_restored") or item.get("reported_on_restored") for item in linked)
    return {"id": card_id, "entryId": entry_id, "path": path.relative_to(root).as_posix(), "changed": changed,
            "parts": [{k: v for k, v in p.items() if k not in ("targets", "sources") and (v is not None or k == "date")}
                      for p in parts], "items": linked}

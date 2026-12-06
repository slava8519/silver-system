"""Small CLI views over the same records and citations used by the browser."""

import argparse

from . import storage


DEFAULT_LIMIT = 5
MAX_LIMIT = 100
EXCERPT_LENGTH = 600


def result_limit(value):
    size = int(value)
    if not 1 <= size <= MAX_LIMIT:
        raise argparse.ArgumentTypeError(f"Число результатов должно быть от 1 до {MAX_LIMIT}.")
    return size


def offset(value):
    skip = int(value)
    if skip < 0:
        raise argparse.ArgumentTypeError("Смещение должно быть неотрицательным.")
    return skip


def page(rows, limit, skip=0):
    items = []
    total = 0
    for row in rows:
        if total >= skip and len(items) < limit:
            items.append(row)
        total += 1
    return {"items": items, "total": total, "truncated": total > skip + len(items)}


def clip_fields(item, fields):
    for field in fields:
        value = item[field]
        if isinstance(value, str) and len(value) > EXCERPT_LENGTH:
            item[field] = value[:EXCERPT_LENGTH]
            item.setdefault("truncatedFields", []).append(field)


def named_card(card):
    result = dict(card)
    clip_fields(result, ("name",))
    return result


def owner_context(context):
    result = dict(context)
    for key in ("owner", "team"):
        if result[key] is not None:
            result[key] = named_card(result[key])
    if "manager" in result and result["manager"] is not None:
        result["manager"] = named_card(result["manager"])
    if "orgPath" in result and isinstance(result["orgPath"], list):
        result["orgPath"] = [
            {
                **named_card(node),
                **({"leads": [named_card(lead) for lead in node["leads"]]} if isinstance(node.get("leads"), list) else {}),
            }
            for node in result["orgPath"]
        ]
    if "subTeams" in result and isinstance(result["subTeams"], list):
        result["subTeams"] = [
            {
                **named_card(st),
                **({"leads": [named_card(lead) for lead in st["leads"]]} if isinstance(st.get("leads"), list) else {}),
            }
            for st in result["subTeams"]
        ]
    if "members" in result:
        result["members"] = [named_card(member) for member in result["members"]]
    return result


def overview(full, direction_id):
    counts = dict.fromkeys(storage.KINDS, 0)
    result = {"name": full["name"], "counts": counts}
    if full.get("warnings"):
        result.update(warnings=full["warnings"], warningTotal=full["warningTotal"])
    if direction_id is None and full["peopleCount"]:
        result["peopleCount"] = full["peopleCount"]
    for record in full["records"]:
        if direction_id is not None:
            if record["id"] == direction_id and record["type"] == "direction":
                result["direction"] = {key: record[key] for key in ("id", "title", "path")}
                clip_fields(result["direction"], ("title",))
            elif record["direction"] != direction_id:
                continue
        counts[record["type"]] += 1
    if direction_id is not None and "direction" not in result:
        raise ValueError("Для --direction требуется ID существующего направления.")
    return result


def record(detail):
    result = {key: detail[key] for key in ("id", "type", "title", "direction", "path", "revision",
                                            "status", "due", "nextStep")}
    if detail["type"] == "project":
        result["projectStart"] = detail["projectStart"]
    if detail["type"] in ("project", "direction") and "projectUpdates" in detail:
        updates = detail["projectUpdates"]
        result["projectUpdates"] = {
            "brief": project_entry(updates["brief"]) if updates["brief"] else None,
            "desk": [project_entry(item) for item in updates.get("desk", ())],
            "deskTotal": updates.get("deskTotal", 0),
            "events": [project_entry(event) for event in updates["events"]],
            "total": updates["total"],
        }
        if updates.get("warnings"):
            result["projectUpdates"]["warnings"] = updates["warnings"]
    clip_fields(result, (key for key in ("title", "status", "projectStart", "due", "nextStep") if key in result))
    aliases = detail["aliases"]
    result["aliases"] = [name[:EXCERPT_LENGTH] for name in aliases[:DEFAULT_LIMIT]]
    if result["aliases"] != aliases:
        result.setdefault("truncatedFields", []).append("aliases")
    result["fieldSources"] = {key: detail["fieldSources"][key]
                              for key in ("title", "aliases", "direction", "status", "projectStart", "due", "nextStep")
                              if key in detail["fieldSources"]}
    return result


def project_entry(entry):
    result = {key: entry[key] for key in ("text", "date", "line", "author", "entryId") if entry.get(key) is not None}
    if entry["end"] != entry["line"]:
        result["end"] = entry["end"]
    clip_fields(result, ("text",))
    if entry.get("sources"):
        origin = next((s for s in entry["sources"] if s["available"]), entry["sources"][0])
        result["origin"] = origin_location(origin)
    return result


def origin_location(source):
    result = {key: source[key] for key in ("path", "line")}
    if source.get("sectionState"):
        result["sectionState"] = source["sectionState"]
    if source.get("available") is False:
        result["available"] = False
    return result

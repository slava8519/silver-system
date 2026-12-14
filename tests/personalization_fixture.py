"""Generate disposable, isolated snapshots from the independently specified oracle."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import uuid

from second_brain.core import storage
from second_brain.personalization.model import utc
from second_brain.personalization.repository import FOLDERS, load
from second_brain.personalization.transitions import create

BASE = Path(__file__).resolve().parents[1]
BANK = json.loads((BASE / "docs/personalization-cases.json").read_text(encoding="utf-8"))


def examples(root):
    areas = json.loads((BASE / "examples/scenarios.json").read_text(encoding="utf-8"))
    ids = {}
    projects = iter(BANK["projects"])
    for key, scenario in zip(BANK["directions"], areas):
        path = storage.create(root, "direction", scenario["direction"], scenario["description"], request_id=key)
        ids[key] = storage.read_record(path)["id"]
        for source in scenario["records"]:
            name = next(projects) if source["type"] == "project" else source["title"]
            path = storage.create(root, source["type"], source["title"], source["body"], source["aliases"],
                                  direction=ids[key], request_id=name)
            ids[name] = storage.read_record(path)["id"]
    return ids


def cases(root, *, fixed=False):
    """For process tests, widen the one-second boundary while preserving its side."""
    root = Path(root).resolve()
    ids = examples(root)
    base = utc(BANK["now"])

    def adjusted(value):
        if fixed:
            return value
        diff = utc(value) - base
        return (datetime.now(timezone.utc) + timedelta(days=1 if diff > timedelta() else -1)
                ).strftime("%Y-%m-%dT%H:%M:%SZ")

    for case in BANK["cases"]:
        for folder in FOLDERS:
            if (root / folder).exists():
                shutil.rmtree(root / folder)
        mode = case.get("mode")
        records = {}
        edited = []
        if mode != "empty":
            with storage.write_lock(root):
                book = load(root)
                book.control.update(enabled=mode != "paused", proposals=mode != "use_only")
                for row in BANK["rules"] + case.get("extra", []):
                    data = {**BANK["rule_defaults"], **row, **case.get("patch", {}).get(row["id"], {})}
                    spec = {k: data[k] for k in ("operation", "key", "scope", "value")}
                    if "scope_id" in data:
                        spec["scope_id"] = ids[data["scope_id"]]
                    book.now = adjusted(data["valid_from"])
                    if "valid_until" in data:
                        spec["valid_until"] = adjusted(data["valid_until"])
                        if not fixed:
                            book.now = "2001-01-01T00:00:00Z"
                    item = create(book, spec, "owner_entry", "active" if data["status"] == "paused" else data["status"])
                    if item["status"] == "active":
                        item["status"] = data["status"]
                        item["approved_at"] = adjusted(data["approved_at"])
                        book.note(item)
                    records[row["id"]] = item
                    if not data["verified"]:
                        edited.append(item["id"])
                book.publish()
            for identifier in edited:
                with (root / "Settings/Preferences" / f"{identifier}.md").open("a") as output:
                    output.write("\nManual edit\n")
        payload = {"action": "resolve", **BANK["request_defaults"], **case["request"]}
        for field in ("direction_id", "project_id"):
            if field in payload:
                payload[field] = ids.get(payload[field], str(uuid.uuid4()))
        expected = case["expect"]
        yield case["id"], payload, {**expected, "selected": [records[k]["id"] for k in expected["selected"]],
                                     "values": {records[k]["rule"]["key"]: records[k]["rule"]["value"]
                                                for k in expected["selected"]}}


def assert_case(test, result, expected):
    test.assertEqual(result["status"], expected["status"])
    test.assertCountEqual([e["id"] for e in result["selected"]], expected["selected"])
    test.assertEqual({e["key"]: e["value"] for e in result["selected"]}, expected["values"])
    test.assertCountEqual([e["key"] for e in result["omitted"] if e["reason"] != "current_request"],
                          expected.get("blocked", []))
    if expected["status"] == "partial":
        test.assertFalse(result["complete"])
    test.assertLessEqual(len(json.dumps(result, ensure_ascii=False).encode()), 2048)

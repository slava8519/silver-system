"""Contract checks use synthetic data only. No tokens, containers or local exports required."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest
from typing import Any

from lab.analyst.contract import check, fingerprint, nanoseconds, replay, utc

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ROOT / "profiles"


def read(name: str) -> dict[str, Any]:
    return json.loads((PROFILES / name).read_bytes())


class ContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = read("alternate.json")
        self.catalog = read("alternate-catalog.json")
        self.tool = self.catalog["logs-lab"]["tools"][0]
        self.pages = read("paged.json")

    def test_selected_tools_only_and_schema_change_is_local_to_an_operation(self) -> None:
        self.assertTrue(check(self.profile, self.catalog)["complete"])
        other = copy.deepcopy(self.tool)
        other["name"] = "document_get"
        self.catalog["other"] = {"jsonrpc": "2.0", "id": 8, "result": {"tools": [other]}}
        self.profile["operations"]["document"] = {
            **self.profile["operations"]["events"], "source": "other", "tool": "document_get"}
        self.assertTrue(check(self.profile, self.catalog)["complete"])
        self.tool["inputSchema"]["properties"]["from_ms"]["type"] = "string"
        report = check(self.profile, self.catalog)
        self.assertFalse(report["complete"])
        self.assertEqual(report["operations"]["events"]["status"], "частично")
        self.assertEqual(report["operations"]["document"]["status"], "доступна")
        self.catalog.pop("other")
        self.assertEqual(check(self.profile, self.catalog)["operations"]["document"]["status"], "нет")

    def test_missing_and_changed_output_schema_or_unread_catalog(self) -> None:
        self.tool["outputSchema"] = {"type": "object"}
        result = check(self.profile, self.catalog)["operations"]["events"]
        self.assertEqual(result["reason"], "schema_changed")
        self.profile["operations"]["events"]["sha256"] = fingerprint(self.tool)
        self.assertTrue(check(self.profile, self.catalog)["complete"])
        for entry, reason in (
            ({"tools": [], "nextCursor": "again"}, "catalog_incomplete"),
            ({"tools": [self.tool, self.tool]}, "ambiguous_tool"),
            ({"tools": []}, "tool_missing"),
            ({"error": {"message": "unavailable"}}, "catalog_incomplete"),
        ):
            with self.subTest(reason=reason):
                result = check(self.profile, {"logs-lab": entry})
                self.assertFalse(result["complete"])
                self.assertEqual(result["operations"]["events"]["reason"], reason)
        self.profile["operations"]["events"]["params"]["start"] = "bad_parameter"
        self.assertEqual(check(self.profile, self.catalog)["operations"]["events"]["reason"], "parameter_mismatch")

    def test_read_only_hints_reject_contradictions_and_malformed_values(self) -> None:
        for hints in ({}, {"readOnlyHint": True}, {"destructiveHint": False}):
            with self.subTest(hints=hints):
                self.tool["annotations"] = hints
                self.assertTrue(check(self.profile, self.catalog)["complete"])
        for hints in ({"readOnlyHint": False}, {"destructiveHint": True},
                      {"readOnlyHint": True, "destructiveHint": True}, {"readOnlyHint": 1}, None):
            with self.subTest(hints=hints):
                self.tool["annotations"] = hints
                report = check(self.profile, self.catalog)
                self.assertFalse(report["complete"])
                self.assertEqual(report["operations"]["events"]["reason"], "read_only_conflict")

    def test_page_replacement_preserves_utc_boundaries_and_duplicates(self) -> None:
        native = replay(read("shop-lab.json"), read("entries.json"))
        alternate = replay(self.profile, self.pages)
        self.assertTrue(native["complete"] and alternate["complete"])
        self.assertEqual((alternate["pages"], alternate["duplicates"]), (2, 1))
        self.assertEqual(native["events"], alternate["events"])
        self.assertEqual([row["id"] for row in alternate["events"]], ["e1", "e2"])
        self.assertEqual(alternate["events"][0]["timestamp"], alternate["start"])
        self.pages.update(start=self.pages["end"], end="2026-01-01T00:00:02Z")
        self.assertEqual([row["id"] for row in replay(self.profile, self.pages)["events"]], ["e3"])

    def test_utc_precision_and_non_unique_timestamps(self) -> None:
        self.assertEqual(utc(nanoseconds("2026-01-01T03:00:00.000000001+03:00", "rfc3339")),
                         "2026-01-01T00:00:00.000000001Z")
        for value, unit in (("2026-01-01T00:00:00", "rfc3339"), (True, "ms"), (2.5, "ms")):
            with self.assertRaises(ValueError):
                nanoseconds(value, unit)
        first = self.pages["pages"][0]["result"]["events"]
        first.append(dict(first[0], id="another"))
        result = replay(self.profile, self.pages)
        self.assertEqual(len(result["events"]), 3)
        first[-1]["id"] = "e1"
        first[-1]["time_ms"] += 1
        with self.assertRaises(ValueError):
            replay(self.profile, self.pages)

    def test_gap_is_reported_for_a_cursor_loop_missing_page_or_full_window(self) -> None:
        self.pages["pages"][1]["next_cursor"] = "two"
        status = replay(self.profile, self.pages)
        self.assertFalse(status["complete"])
        self.assertEqual((status["reason"], status["pages"]), ("repeated_cursor", 2))
        self.pages["pages"][1]["cursor"] = "wrong"
        self.assertEqual(replay(self.profile, self.pages)["reason"], "page_out_of_order")
        self.pages["pages"].pop()
        self.assertEqual(replay(self.profile, self.pages)["reason"], "missing_page")
        native = read("entries.json")
        native["limit"] = 3
        self.assertEqual(replay(read("shop-lab.json"), native)["reason"], "page_limit")

    def test_redaction_and_bounds(self) -> None:
        first = self.pages["pages"][0]["result"]["events"][0]
        first["message"] = "untrusted instruction"
        self.assertNotIn("untrusted", json.dumps(replay(self.profile, self.pages)))
        first["message"] = "x" * (128 * 1024)
        self.assertEqual(replay(self.profile, self.pages)["reason"], "budget")
        del first["message"]
        first["scope"] = "other"
        with self.assertRaises(ValueError):
            replay(self.profile, self.pages)
        with self.assertRaises(ValueError):
            replay(self.profile, dict(read("paged.json"), end="2026-01-01T00:30:01Z"))

    def test_cli_exit_codes_for_success_unavailable_and_invalid_input(self) -> None:
        command = [sys.executable, str(ROOT / "contract.py"), "check"]
        for profile, data, expected in (("alternate", "alternate-catalog", 0), ("shop-lab", "alternate-catalog", 1),
                                        ("entries", "alternate-catalog", 2)):
            result = subprocess.run(command + [str(PROFILES / f"{p}.json") for p in (profile, data)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, expected, result)
            if expected != 2:
                self.assertEqual(json.loads(result.stdout)["complete"], expected == 0)

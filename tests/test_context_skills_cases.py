"""CS0.3 cases integrity oracle and CS0.2 fixture smoke checks."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Any, Mapping
import unicodedata
import unittest
import uuid

from second_brain.core import api as core_api
from second_brain.okr import api as okr_api
from second_brain.people import api as people_api
from second_brain.planning import api as planning_api
from second_brain.reports import api as reports_api
from second_brain.vault import api as vault_api
from second_brain.vault.check_records import check_records

if __package__:
    from .context_skills_fixture import (
        BINDING_UUIDS,
        FIXED_NOW,
        SKILL_UUIDS,
        build_context_skills_vault,
        build_dual_colliding_vaults,
    )
else:
    from context_skills_fixture import (
        BINDING_UUIDS,
        FIXED_NOW,
        SKILL_UUIDS,
        build_context_skills_vault,
        build_dual_colliding_vaults,
    )


CASES_PATH = Path(__file__).resolve().parents[1] / "docs/context-skills-cases.json"
ALLOWED_OPERATIONS = ("analyze", "answer", "change", "create", "intake", "prepare", "report")
ALLOWED_COVERAGE = ("self", "subtree")
ALLOWED_PURPOSES = ("owner", "deliverable")
ALLOWED_MATCH = ("always", "when")
ALLOWED_VOTES = ("yes", "no", "unclear")
UUIDV4_LOWER_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
UUIDV4_ANY_RE = re.compile(UUIDV4_LOWER_RE.pattern, re.IGNORECASE)
UTC_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")


def load_json_no_duplicates(raw_text: str) -> Any:
    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON key: {key!r}")
            result[key] = value
        return result

    return json.loads(raw_text, object_pairs_hook=reject_duplicates)


def _applicable_bindings(
    targets: Mapping[str, list[str]],
    bindings: Mapping[str, Mapping[str, Any]],
    *,
    target: str,
    operation: str,
    purpose: str,
) -> list[tuple[str, Mapping[str, Any], int]]:
    chain = targets[target]
    depth_by_node = {node: index for index, node in enumerate(chain)}
    applicable: list[tuple[str, Mapping[str, Any], int]] = []
    for binding_id, binding in bindings.items():
        scope = binding["scope"]
        if scope not in depth_by_node:
            continue
        depth = depth_by_node[scope]
        if depth > 0 and binding["coverage"] != "subtree":
            continue
        if binding["purpose"] != purpose:
            continue
        ops = binding["operations"]
        if ops != ["*"] and operation not in ops:
            continue
        applicable.append((binding_id, binding, depth))
    applicable.sort(key=lambda row: (row[2], row[1]["order"], row[0]))
    return applicable


def _group_key(binding: Mapping[str, Any]) -> tuple[str, str]:
    group = binding.get("group")
    if isinstance(group, str):
        collapsed = unicodedata.normalize("NFKC", " ".join(group.split())).casefold()
        return ("group", collapsed)
    return ("skill", str(binding["skill"]))


def _oracle_resolve(
    targets: Mapping[str, list[str]],
    bindings: Mapping[str, Mapping[str, Any]],
    case: Mapping[str, Any],
) -> tuple[list[str], list[str], str]:
    applicable = _applicable_bindings(
        targets,
        bindings,
        target=case["target"],
        operation=case["operation"],
        purpose=case["purpose"],
    )
    candidates = [binding_id for binding_id, _, _ in applicable]
    if not applicable:
        return [], [], "none"

    votes = case["votes"]
    if any(votes[binding_id] == "unclear" for binding_id, binding, _ in applicable if binding["match"] == "when"):
        return candidates, [], "uncertain"

    matched = [
        (binding_id, binding, depth)
        for binding_id, binding, depth in applicable
        if binding["match"] == "always" or votes[binding_id] == "yes"
    ]
    if not matched:
        return candidates, [], "none"

    by_group: dict[tuple[str, str], list[tuple[str, Mapping[str, Any], int]]] = defaultdict(list)
    for row in matched:
        by_group[_group_key(row[1])].append(row)

    winner_ids: set[str] = set()
    for rows in by_group.values():
        min_depth = min(depth for _, _, depth in rows)
        at_min = [(binding_id, binding) for binding_id, binding, depth in rows if depth == min_depth]
        if len({binding["skill"] for _, binding in at_min}) > 1:
            return candidates, [], "conflict"
        winner_ids.add(at_min[0][0])

    selected: list[str] = []
    seen_skills: set[str] = set()
    for binding_id, binding, _ in matched:
        if binding_id not in winner_ids:
            continue
        skill = binding["skill"]
        if skill in seen_skills:
            continue
        seen_skills.add(skill)
        selected.append(skill)

    return candidates, selected, ("ok" if selected else "none")


class _RecordsReport:
    def __init__(self) -> None:
        self.issues: list[tuple[str, Path, int, str]] = []
        self.unavailable: list[tuple[str, Path, int, str]] = []
        self.facts: list[tuple[Path, Any]] = []
        self.records: set[tuple[str, str]] = set()

    def add(self, code: str, path: Path, line: int, message: str) -> None:
        self.issues.append((code, path, line, message))

    def unreadable(self, code: str, path: Path, line: int, message: str) -> None:
        self.unavailable.append((code, path, line, message))

    def fact_source(self, path: Path, fact: Any) -> None:
        self.facts.append((path, fact))

    def record_id(self, kind: str, identifier: str) -> None:
        self.records.add((kind, identifier))


class ContextSkillsCasesIntegrityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.raw_text = CASES_PATH.read_text(encoding="utf-8")
        cls.data = load_json_no_duplicates(cls.raw_text)

    def test_duplicate_json_key_hook_rejects_top_level_and_nested_duplicates(self) -> None:
        for bad in ('{"a": 1, "a": 2}', '{"outer": {"k": 1, "k": 2}}'):
            with self.subTest(payload=bad), self.assertRaises(ValueError):
                load_json_no_duplicates(bad)
        self.assertIsInstance(self.data, dict)
        self.assertEqual(set(self.data.keys()), {"schema_version", "targets", "bindings", "cases"})

    def test_schema_version_and_target_chains(self) -> None:
        self.assertIs(type(self.data["schema_version"]), int)
        self.assertEqual(self.data["schema_version"], 1)

        targets = self.data["targets"]
        self.assertIsInstance(targets, dict)
        self.assertIn("V", targets)
        self.assertEqual(targets["V"], ["V"])

        edges: dict[str, set[str]] = defaultdict(set)
        for key, chain in targets.items():
            with self.subTest(target=key):
                self.assertIsInstance(key, str)
                self.assertTrue(key)
                self.assertIsInstance(chain, list)
                self.assertGreaterEqual(len(chain), 1)
                self.assertTrue(all(isinstance(node, str) and bool(node) for node in chain))
                self.assertEqual(chain[0], key)
                self.assertEqual(chain[-1], "V")
                self.assertEqual(len(chain), len(set(chain)))
                for idx, node in enumerate(chain):
                    self.assertIn(node, targets)
                    if idx + 1 < len(chain):
                        parent = chain[idx + 1]
                        edges[node].add(parent)
                        self.assertEqual(targets[parent], chain[idx + 1 :])

        # Verify global parent graph is acyclic via 3-color DFS.
        color: dict[str, int] = {}

        def visit(node: str) -> None:
            state = color.get(node, 0)
            if state == 1:
                self.fail(f"Cycle detected in targets graph at {node!r}")
            if state == 2:
                return
            color[node] = 1
            for nxt in edges.get(node, ()):
                visit(nxt)
            color[node] = 2

        for target_node in targets:
            visit(target_node)

    def test_bindings_b01_through_b16_constraints(self) -> None:
        targets = self.data["targets"]
        bindings = self.data["bindings"]
        self.assertIsInstance(bindings, dict)
        expected_ids = [f"b{idx:02d}" for idx in range(1, 17)]
        self.assertEqual(list(bindings.keys()), expected_ids)

        allowed_fields = {"scope", "skill", "operations", "match", "condition", "coverage", "purpose", "group", "order"}
        required_fields = {"scope", "skill", "operations", "match", "coverage", "purpose", "order"}

        for binding_id, binding in bindings.items():
            with self.subTest(binding=binding_id):
                self.assertIsInstance(binding, dict)
                self.assertTrue(required_fields <= set(binding.keys()))
                self.assertTrue(set(binding.keys()) <= allowed_fields)
                self.assertIn(binding["scope"], targets)

                skill = binding["skill"]
                self.assertIsInstance(skill, str)
                self.assertTrue(skill.strip())

                operations = binding["operations"]
                self.assertIsInstance(operations, list)
                self.assertTrue(operations)
                self.assertTrue(all(isinstance(op, str) for op in operations))
                if operations != ["*"]:
                    self.assertEqual(len(operations), len(set(operations)))
                    self.assertEqual(operations, sorted(operations))
                    self.assertTrue(set(operations) <= set(ALLOWED_OPERATIONS))

                self.assertIn(binding["coverage"], ALLOWED_COVERAGE)
                self.assertIn(binding["purpose"], ALLOWED_PURPOSES)
                self.assertIn(binding["match"], ALLOWED_MATCH)

                if binding["match"] == "when":
                    self.assertIn("condition", binding)
                    cond = binding["condition"]
                    self.assertIsInstance(cond, str)
                    self.assertTrue(cond.strip())
                    self.assertLessEqual(len(cond), 240)
                    self.assertIsNone(CONTROL_CHARS_RE.search(cond))
                else:
                    self.assertNotIn("condition", binding)

                order = binding["order"]
                self.assertIs(type(order), int)
                self.assertGreaterEqual(order, 0)
                self.assertLessEqual(order, 999)

                if "group" in binding:
                    group = binding["group"]
                    self.assertIsInstance(group, str)
                    self.assertIsNone(CONTROL_CHARS_RE.search(group))
                    collapsed = unicodedata.normalize("NFKC", " ".join(group.split()))
                    self.assertTrue(1 <= len(collapsed) <= 64)
                    self.assertIsNone(UUIDV4_ANY_RE.fullmatch(group.strip()))

    def test_cases_c01_through_c22_votes_and_independent_oracle(self) -> None:
        targets = self.data["targets"]
        bindings = self.data["bindings"]
        cases = self.data["cases"]
        self.assertIsInstance(cases, list)
        self.assertEqual(len(cases), 22)
        self.assertEqual([case["id"] for case in cases], [f"C{idx:02d}" for idx in range(1, 23)])

        required_case_keys = {"id", "target", "operation", "purpose", "question", "votes", "expect"}
        required_expect_keys = {"candidates", "selected", "status"}

        for case in cases:
            with self.subTest(case=case["id"]):
                self.assertEqual(set(case.keys()), required_case_keys)
                self.assertIn(case["target"], targets)
                self.assertIn(case["operation"], ALLOWED_OPERATIONS)
                self.assertIn(case["purpose"], ALLOWED_PURPOSES)
                self.assertIsInstance(case["question"], str)
                self.assertTrue(case["question"].strip())

                applicable = _applicable_bindings(
                    targets,
                    bindings,
                    target=case["target"],
                    operation=case["operation"],
                    purpose=case["purpose"],
                )
                expected_vote_keys = {b_id for b_id, b, _ in applicable if b["match"] == "when"}
                votes = case["votes"]
                self.assertIsInstance(votes, dict)
                self.assertEqual(set(votes.keys()), expected_vote_keys)
                for vote in votes.values():
                    self.assertIn(vote, ALLOWED_VOTES)

                expect = case["expect"]
                self.assertIsInstance(expect, dict)
                self.assertEqual(set(expect.keys()), required_expect_keys)

                candidates, selected, status = _oracle_resolve(targets, bindings, case)
                self.assertEqual(candidates, expect["candidates"])
                self.assertEqual(selected, expect["selected"])
                self.assertEqual(status, expect["status"])

    def test_c01_input_and_chain_explicitly(self) -> None:
        c01 = next(case for case in self.data["cases"] if case["id"] == "C01")
        self.assertEqual(self.data["targets"]["P"], ["P", "IT", "V"])
        self.assertEqual(c01["target"], "P")
        self.assertEqual(c01["operation"], "analyze")
        self.assertEqual(c01["purpose"], "owner")
        self.assertEqual(c01["votes"], {"b03": "yes", "b02": "yes", "b01": "yes"})
        self.assertEqual(
            c01["expect"],
            {"candidates": ["b03", "b02", "b01"], "selected": ["release", "dependencies"], "status": "ok"},
        )


class ContextSkillsFixtureSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cases_data = load_json_no_duplicates(CASES_PATH.read_text(encoding="utf-8"))

    def _assert_lowercase_uuidv4(self, value: object) -> None:
        self.assertIsInstance(value, str)
        assert isinstance(value, str)
        self.assertRegex(value, UUIDV4_LOWER_RE)
        parsed = uuid.UUID(value)
        self.assertEqual(parsed.version, 4)
        self.assertEqual(value, str(parsed))

    def _assert_clean_vault(self, root: Path) -> _RecordsReport:
        self.assertFalse((root / "Settings/Workflows/Context").exists())
        self.assertFalse((root / "Settings/State/preferences/context").exists())

        checked = vault_api.check_vault(root)
        self.assertEqual(checked["status"], "ok", checked)
        self.assertEqual(checked["issues"]["total"], 0, checked["issues"])

        report = _RecordsReport()
        count = check_records(root, report)
        self.assertGreater(count, 0)
        self.assertEqual(report.issues, [])
        self.assertEqual(report.unavailable, [])

        self.assertFalse((root / "Settings/Workflows/Context").exists())
        self.assertFalse((root / "Settings/State/preferences/context").exists())
        return report

    def _extract_pair_roots(self, result: object) -> tuple[Path, Path]:
        if isinstance(result, (tuple, list)):
            items = list(result)
        elif isinstance(result, dict):
            items = list(result.values())
        else:
            self.fail(f"Unexpected build_dual_colliding_vaults return value: {result!r}")
        self.assertEqual(len(items), 2)
        roots: list[Path] = []
        for item in items:
            if isinstance(item, (str, Path)):
                roots.append(Path(item))
            elif isinstance(item, dict) and "root" in item:
                roots.append(Path(item["root"]))
            elif hasattr(item, "root"):
                roots.append(Path(item.root))
            else:
                self.fail(f"Cannot extract vault root from {item!r}")
        return roots[0], roots[1]

    def test_fixed_now_and_uuid_tables(self) -> None:
        if isinstance(FIXED_NOW, str):
            self.assertRegex(FIXED_NOW, UTC_TS_RE)
            datetime.strptime(FIXED_NOW, "%Y-%m-%dT%H:%M:%SZ")
        elif isinstance(FIXED_NOW, datetime):
            self.assertEqual(FIXED_NOW.tzinfo, timezone.utc)
        else:
            self.fail(f"Unexpected FIXED_NOW type: {type(FIXED_NOW)!r}")

        expected_bindings = [f"b{idx:02d}" for idx in range(1, 17)]
        self.assertEqual(list(BINDING_UUIDS.keys()), expected_bindings)
        ordered_uuids = [BINDING_UUIDS[key] for key in expected_bindings]
        for value in ordered_uuids:
            self._assert_lowercase_uuidv4(value)
        self.assertEqual(len(set(ordered_uuids)), 16)
        self.assertTrue(
            all(left < right for left, right in zip(ordered_uuids, ordered_uuids[1:])),
            "BINDING_UUIDS must preserve strictly increasing lexicographical order b01..b16",
        )

        expected_skills = {binding["skill"] for binding in self.cases_data["bindings"].values()}
        self.assertTrue(expected_skills <= set(SKILL_UUIDS.keys()))
        for value in SKILL_UUIDS.values():
            self._assert_lowercase_uuidv4(value)
        self.assertEqual(len(set(SKILL_UUIDS.values())), len(SKILL_UUIDS))
        self.assertTrue(set(SKILL_UUIDS.values()).isdisjoint(set(ordered_uuids)))

    def test_build_context_skills_vault_creates_required_entities_cleanly(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "ContextVault"
            build_context_skills_vault(root)
            report = self._assert_clean_vault(root)

            directions = [identifier for kind, identifier in report.records if kind == "direction"]
            self.assertEqual(len(directions), 3)

            projects_by_direction: dict[str, list[str]] = defaultdict(list)
            metrics_envs: list[str] = []
            for _, record in core_api.iter_records(root):
                if record["type"] == "project" and record.get("direction"):
                    projects_by_direction[record["direction"]].append(record["id"])
                if core_api.note_role(record) == "environment":
                    parsed = core_api.parse_note("environment", record["body"], body_start=record["body_start"])
                    if "metrics" in parsed.sources.keys:
                        metrics_envs.append(record["id"])

            self.assertTrue(any(len(ids) >= 2 for ids in projects_by_direction.values()))
            self.assertGreaterEqual(len(set(metrics_envs)), 2)

            planning = planning_api.Planning(root)
            tasks = planning.tasks()
            self.assertTrue(any(len(planning.plans_for_task(task["id"])) >= 2 for task in tasks))
            self.assertTrue(any(task["project"] is None and task["kind"] == "task" for task in tasks))
            self.assertTrue(any(task["kind"] == "milestone" for task in tasks))

            closed_plans = planning_api.plan_list(root, status="closed")
            self.assertGreaterEqual(len(closed_plans), 1)
            closed_view = planning.view(closed_plans[0]["id"])
            self.assertEqual(closed_view["status"], "closed")
            self.assertTrue(closed_plans[0].get("closedAt"))

            # People/ must only be inspected through people.api, never directly from disk.
            self.assertGreaterEqual(people_api.list_people(root, status="all")["total"], 1)
            self.assertGreaterEqual(people_api.Teams(root).list()["total"], 1)

            krs = okr_api.KeyResults(root).list()
            self.assertTrue(any(kr.get("objectiveId") is None for kr in krs))

            self.assertGreaterEqual(reports_api.list_series(root)["total"], 1)
            templates = reports_api.list_templates(root, limit=100)["items"]
            self.assertTrue(
                any(len(reports_api.get_template(root, item["id"])["history"]) >= 2 for item in templates)
            )
            self.assertTrue(
                any(reports_api.get_template(root, bid, 1)["path"] is None for bid in reports_api.BUILTIN_TEMPLATES)
            )

    def test_build_dual_colliding_vaults_creates_isolated_vaults_with_colliding_ids(self) -> None:
        with TemporaryDirectory() as tmp:
            parent_dir = Path(tmp) / "DualVaults"
            root_a, root_b = self._extract_pair_roots(build_dual_colliding_vaults(parent_dir))
            self.assertTrue(root_a.is_dir())
            self.assertTrue(root_b.is_dir())
            self.assertNotEqual(root_a.resolve(), root_b.resolve())

            report_a = self._assert_clean_vault(root_a)
            report_b = self._assert_clean_vault(root_b)

            ids_a = {identifier for _, identifier in report_a.records}
            ids_b = {identifier for _, identifier in report_b.records}
            self.assertTrue(ids_a & ids_b, "Dual colliding vaults must share at least one record ID")


if __name__ == "__main__":
    unittest.main()

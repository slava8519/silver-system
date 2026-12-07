"""Unit tests for Layer-0 type contracts in second_brain.types on Python 3.9+."""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path
import tempfile
from typing import Any, get_args
import unittest

from second_brain.core import (
    citations,
    evidence,
    state_store,
    storage,
    types,
)
from second_brain.planning import api as planning, cycle_snapshots, cycles
from second_brain.projects import api as project_updates
from second_brain.inbox import api as routing
from second_brain.okr import okr, okr_core
from second_brain.people import people, teams
from second_brain.search import api as search


class TypesContractTests(unittest.TestCase):
    def _assert_matches_typed_dict(
        self,
        actual: dict[str, Any],
        td_cls: Any,
        *,
        expected_types: dict[str, tuple[type[Any], ...]] | None = None,
    ) -> None:
        required = td_cls.__required_keys__
        allowed = required | td_cls.__optional_keys__
        missing = required - actual.keys()
        extra = set(actual.keys()) - allowed
        self.assertFalse(missing, f"Missing required keys for {td_cls.__name__}: {sorted(missing)}")
        self.assertFalse(extra, f"Undeclared keys for {td_cls.__name__}: {sorted(extra)}")
        if expected_types:
            for field, allowed_types in expected_types.items():
                if field in actual:
                    self.assertIsInstance(
                        actual[field],
                        allowed_types,
                        f"{td_cls.__name__}.{field}: expected {allowed_types}, got {type(actual[field])}",
                    )

    def test_types_module_is_layer_zero_and_exposes_all_contracts(self) -> None:
        expected_names = (
            "Resolution",
            "PrivacyMode",
            "HistoryMode",
            "SearchScope",
            "LegacySearchHit",
            "SearchHit",
            "CitationLine",
            "UnlinkedCitation",
            "Citation",
            "EvidenceRef",
            "Record",
            "DirectionRecord",
            "ProjectRecord",
            "TaskRecord",
            "StateDocument",
            "PlanRow",
        )
        for name in expected_names:
            self.assertTrue(hasattr(types, name), f"Missing contract: {name}")

        types_path = Path(types.__file__)
        tree = ast.parse(types_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "second_brain.types must not use relative imports")
                self.assertFalse(
                    (node.module or "").startswith("second_brain"),
                    f"second_brain.types must not import {node.module}",
                )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(
                        alias.name.startswith("second_brain"),
                        f"second_brain.types must not import {alias.name}",
                    )

    def test_literal_contracts(self) -> None:
        self.assertEqual(get_args(types.Resolution), ("measured", "accepted_by_stakeholder", "cancelled"))
        self.assertEqual(get_args(types.PrivacyMode), ("shared", "personal"))
        self.assertEqual(get_args(types.HistoryMode), ("exclude", "include", "only"))
        self.assertEqual(get_args(types.SearchScope), search.UNIFIED_SCOPES)

    def test_typed_dict_required_and_optional_keys_python39_safe(self) -> None:
        self.assertEqual(
            types.Record.__required_keys__,
            frozenset({
                "id", "type", "schema_version", "title", "aliases",
                "direction", "field_lines", "body_start", "body", "revision", "_path",
            }),
        )
        self.assertTrue(types.Record.__required_keys__.issubset(types.DirectionRecord.__required_keys__))
        self.assertTrue(types.Record.__required_keys__.issubset(types.ProjectRecord.__required_keys__))
        self.assertTrue(types.Record.__required_keys__.issubset(types.TaskRecord.__required_keys__))
        self.assertIn("unit", types.Record.__optional_keys__)
        self.assertTrue({"project_start", "resolution", "owner"}.issubset(types.ProjectRecord.__optional_keys__))
        self.assertTrue(
            {"project", "task_kind", "start", "baseline", "forecast", "completed", "gantt_reviewed", "resolution"}
            .issubset(types.TaskRecord.__optional_keys__)
        )

        self.assertEqual(types.CitationLine.__required_keys__, frozenset({"n", "text"}))
        self.assertEqual(types.UnlinkedCitation.__required_keys__, frozenset({"path", "start", "end", "lines"}))
        self.assertEqual(
            types.UnlinkedCitation.__optional_keys__,
            frozenset({"section", "id", "archivePlan", "evidence", "evidenceHref"}),
        )
        self.assertEqual(types.Citation.__required_keys__, frozenset({"path", "start", "end", "lines", "ref", "href"}))
        self.assertEqual(
            types.Citation.__optional_keys__,
            frozenset({"section", "id", "archivePlan", "evidence", "evidenceHref"}),
        )

        self.assertEqual(types.EvidenceRef.__required_keys__, frozenset({"path", "line", "id", "ref", "quote"}))
        self.assertEqual(
            types.EvidenceRef.__optional_keys__,
            frozenset({"section", "archivePlan", "href", "sectionState", "unavailable"}),
        )

        self.assertEqual(types.StateDocument.__required_keys__, frozenset({"schema_version", "kind", "id"}))
        self.assertTrue(
            {
                "members",
                "entries",
                "appliedInboxEvents",
                "facts",
                "manager",
                "summary",
                "parent",
                "groupKind",
                "status",
                "externalId",
                "owner",
                "team",
                "remaining",
                "origin",
                "archivePath",
            }.issubset(types.StateDocument.__optional_keys__)
        )

        self.assertEqual(
            types.LegacySearchHit.__required_keys__,
            frozenset({"path", "id", "title", "start", "end", "text"}),
        )
        self.assertEqual(types.LegacySearchHit.__optional_keys__, frozenset())
        legacy_id_ann = types.LegacySearchHit.__annotations__["id"]
        self.assertEqual(getattr(legacy_id_ann, "__forward_arg__", legacy_id_ann), "str")
        self.assertEqual(
            types.SearchHit.__required_keys__,
            frozenset({"path", "id", "type", "title", "direction", "start", "end", "text", "score"}),
        )
        self.assertEqual(types.SearchHit.__optional_keys__, frozenset())
        search_id_ann = types.SearchHit.__annotations__["id"]
        self.assertEqual(getattr(search_id_ann, "__forward_arg__", search_id_ann), "str | None")
        self.assertTrue({"id", "type", "title", "path", "project", "kind", "direction"}.issubset(types.PlanRow.__required_keys__))
        self.assertNotIn("revision", types.PlanRow.__required_keys__)
        self.assertTrue(
            {"revision", "exclusion", "excludedFromCalculation", "readiness", "missing"}.issubset(types.PlanRow.__optional_keys__)
        )

    def test_runtime_outputs_match_contracts_on_temp_vault(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = storage.initialize(Path(tmp) / "Vault", language="en")
            dir_path = storage.create(root, "direction", "Product", "Focus line for direction.\n")
            dir_rec = storage.read_record(dir_path, include_raw=True)
            self._assert_matches_typed_dict(dir_rec, types.DirectionRecord)
            self.assertIsNone(dir_rec["direction"])

            proj_path = storage.create(
                root, "project", "Alpha Launch", "Milestone target reached.\n",
                direction=dir_rec["id"], status="active",
            )
            proj_rec = storage.read_record(proj_path, include_raw=True)
            self._assert_matches_typed_dict(proj_rec, types.ProjectRecord)
            self.assertEqual(proj_rec["direction"], dir_rec["id"])

            note_path = storage.create(
                root, "note", "Launch Note", "Alpha Launch milestone confirmed 2026-12-01.\n",
                direction=dir_rec["id"],
            )
            note_rec = storage.read_record(note_path, include_raw=True)
            self._assert_matches_typed_dict(note_rec, types.Record)

            # Citations: linked=True -> Citation, linked=False -> UnlinkedCitation
            linked_fragment = citations.source_fragment(root, note_path, note_rec, note_rec["body_start"], linked=True)
            self._assert_matches_typed_dict(linked_fragment, types.Citation, expected_types={"ref": (str,), "href": (str,)})
            self._assert_matches_typed_dict(linked_fragment["lines"][0], types.CitationLine)

            unlinked_fragment = citations.source_fragment(root, note_path, note_rec, note_rec["body_start"], linked=False)
            self._assert_matches_typed_dict(unlinked_fragment, types.UnlinkedCitation)
            self.assertNotIn("ref", unlinked_fragment)
            self.assertNotIn("href", unlinked_fragment)
            self._assert_matches_typed_dict(unlinked_fragment["lines"][0], types.CitationLine)

            verified, _ = evidence.verify_source_line(
                root,
                {
                    "path": note_path.relative_to(root).as_posix(),
                    "line": note_rec["body_start"],
                    "id": note_rec["id"],
                    "ref": linked_fragment["ref"],
                    "quote": "Alpha Launch milestone confirmed 2026-12-01.",
                },
                bind_section=True,
            )
            self._assert_matches_typed_dict(verified, types.EvidenceRef)

            # Project StateDocument: real project_updates + routing writes produce dict entries & dict appliedInboxEvents
            project_updates.write_update(
                root,
                proj_rec["id"],
                field="event",
                text="Milestone signed off.",
                revision=proj_rec["revision"],
                actor="manual",
                date="2026-12-01",
            )
            router = routing.Routing(root)
            rule = router.set_rule(dir_rec["id"], "Collect project events.", ["event", "summary"], ["shared"])
            raw_source = b"Alpha Launch passed QA gate 2026-12-02.\n"
            source_id = hashlib.sha256(raw_source).hexdigest()
            (root / "Sources/Originals" / f"{source_id}.md").write_bytes(raw_source)
            proj_rec_after = storage.read_record(proj_path, include_raw=True)
            state_store.apply_revision(root, proj_rec_after)
            with storage.write_lock(root):
                router.apply_project_event_locked(
                    {
                        "kind": "project_event",
                        "direction": dir_rec["id"],
                        "rule_revision": rule["revision"],
                        "project": proj_rec["id"],
                        "line": 1,
                        "quote": "Alpha Launch passed QA gate 2026-12-02.",
                        "date": "2026-12-02",
                        "expected_revision": proj_rec_after["revision"],
                    },
                    {"id": source_id},
                )
            proj_state_path = state_store.state_path(root, "project", proj_rec["id"])
            parsed_proj_state = state_store.parse_state(root, proj_state_path, proj_state_path.read_bytes())
            loaded_proj_state = state_store.read_state(root, "project", proj_rec["id"])
            self.assertIsNotNone(loaded_proj_state)
            assert loaded_proj_state is not None
            proj_state_types: dict[str, tuple[type[Any], ...]] = {
                "entries": (dict,),
                "appliedInboxEvents": (dict,),
            }
            self._assert_matches_typed_dict(parsed_proj_state, types.StateDocument, expected_types=proj_state_types)
            self._assert_matches_typed_dict(loaded_proj_state, types.StateDocument, expected_types=proj_state_types)
            self.assertTrue(loaded_proj_state["entries"])
            self.assertTrue(loaded_proj_state["appliedInboxEvents"])
            self.assertTrue(all(isinstance(v, dict) for v in loaded_proj_state["entries"].values()))
            self.assertTrue(all(isinstance(v, dict) for v in loaded_proj_state["appliedInboxEvents"].values()))

            # Team, Person, Owner StateDocuments (including nullable summary/parent/manager/owner/team and team keys)
            people_svc = people.People(root)
            teams_svc = teams.Teams(root)
            with storage.write_lock(root):
                mgr_summary = people_svc.resolve({"new": True, "name": "Alice Manager"}, source_id)
                rep_summary = people_svc.resolve({"new": True, "name": "Bob Engineer"}, source_id)
            rep_detail = people_svc.detail(rep_summary["id"])
            people_svc.update(rep_summary["id"], rep_detail["revision"], manager=mgr_summary["id"])
            rep_detail_with_mgr = people_svc.detail(rep_summary["id"])
            people_svc.update(rep_summary["id"], rep_detail_with_mgr["revision"], manager=None)
            person_state = state_store.read_state(root, "person", rep_summary["id"])
            self.assertIsNotNone(person_state)
            assert person_state is not None
            self._assert_matches_typed_dict(
                person_state,
                types.StateDocument,
                expected_types={"manager": (type(None),)},
            )
            self.assertIsNone(person_state["manager"])

            parent_team = teams_svc.create("Engineering", request_id="team-eng", group_kind="division")
            child_team = teams_svc.create(
                "Platform",
                request_id="team-plat",
                group_kind="team",
                summary="Core platform team",
                parent=parent_team["id"],
                leads=[mgr_summary["id"]],
                status="active",
                external_id="plat-01",
            )
            team_state_created = state_store.read_state(root, "team", child_team["id"])
            self.assertIsNotNone(team_state_created)
            assert team_state_created is not None
            self._assert_matches_typed_dict(
                team_state_created,
                types.StateDocument,
                expected_types={
                    "summary": (str,),
                    "groupKind": (str,),
                    "status": (str,),
                    "externalId": (str,),
                    "parent": (dict,),
                },
            )
            updated_team = teams_svc.update(child_team["id"], child_team["revision"], parent=None, summary=None)
            team_state_cleared = state_store.read_state(root, "team", updated_team["id"])
            self.assertIsNotNone(team_state_cleared)
            assert team_state_cleared is not None
            self._assert_matches_typed_dict(
                team_state_cleared,
                types.StateDocument,
                expected_types={
                    "summary": (type(None),),
                    "groupKind": (str, type(None)),
                    "status": (str, type(None)),
                    "externalId": (str, type(None)),
                    "parent": (type(None),),
                },
            )
            self.assertIsNone(team_state_cleared["parent"])
            self.assertIsNone(team_state_cleared["summary"])

            owner_ctx = teams_svc.context()
            owner_ctx_set = teams_svc.set_context(
                revision=owner_ctx["revision"],
                owner=mgr_summary["id"],
                team=child_team["id"],
            )
            teams_svc.set_context(revision=owner_ctx_set["revision"], owner=None, team=None)
            owner_state = state_store.read_state(root, "owner", "profile")
            self.assertIsNotNone(owner_state)
            assert owner_state is not None
            self._assert_matches_typed_dict(
                owner_state,
                types.StateDocument,
                expected_types={"owner": (type(None),), "team": (type(None),)},
            )
            self.assertIsNone(owner_state["owner"])
            self.assertIsNone(owner_state["team"])

            search.rebuild(root)
            hits = search.unified_search(root, "milestone", scopes=("note",))
            self.assertTrue(hits)
            self._assert_matches_typed_dict(hits[0], types.SearchHit)

            # Active PlanRow + Closed PlanRow (both regular close and frozen row omitting revision)
            svc = planning.Planning(root)
            plan_view = svc.create_plan("Q4 Plan")
            svc.create_task_in_plan(plan_view["id"], "Ship Feature", project=proj_rec["id"], due="2026-12-15")
            view = svc.view(plan_view["id"])
            self.assertEqual(len(view["items"]), 1)
            self._assert_matches_typed_dict(view["items"][0], types.PlanRow)

            cycle_svc = cycles.Cycles(root)
            close_preview = cycle_svc.preview(plan_view["id"])
            closed_view = cycle_svc.close(plan_view["id"], close_preview["revision"])
            self.assertEqual(len(closed_view["items"]), 1)
            self._assert_matches_typed_dict(closed_view["items"][0], types.PlanRow)

            # Simulate an imported/legacy closed snapshot row omitting 'revision'
            plan_path, _, _, _ = svc.find("plan", plan_view["id"])
            plan_record, plan_header = storage.parse_record(
                plan_path, plan_path.read_bytes(), kinds=("plan",), optional_scalars=(cycle_snapshots.CYCLE_SEAL,)
            )
            plan_state = state_store.read_state(root, "plan", plan_view["id"])
            assert plan_state is not None
            closed_snap = dict(plan_state["closedSnapshot"])
            frozen_no_rev = [{k: v for k, v in row.items() if k not in ("revision", "snapshotLine")} for row in closed_snap["rows"]]
            closed_snap["rows"] = frozen_no_rev
            new_seal = cycle_snapshots.snapshot_digest([closed_snap["meta"], frozen_no_rev])
            new_header = storage.patch_header(plan_header, plan_record, {cycle_snapshots.CYCLE_SEAL: new_seal})
            plan_path.write_bytes(new_header + plan_record["body"].encode("utf-8"))
            state_store.write_domain(root, "plan", plan_view["id"], "closedSnapshot", closed_snap)

            reloaded_closed = svc.view(plan_view["id"])
            self.assertEqual(len(reloaded_closed["items"]), 1)
            closed_row_no_rev = reloaded_closed["items"][0]
            self.assertNotIn("revision", closed_row_no_rev)
            self._assert_matches_typed_dict(closed_row_no_rev, types.PlanRow)

            # Record for key_result created without unit (unit is None)
            okr_plan = svc.create_plan("Q4 OKR Plan")
            okr_svc = okr.KeyResults(root)
            obj = okr_svc.create_objective("Deliver Launch", plan_id=okr_plan["id"], direction=dir_rec["id"])
            kr = okr_svc.create("Boolean readiness KR", objective_id=obj["id"])
            kr_path, _, _, _ = okr_svc.find(kr["id"])
            kr_rec, _ = okr_core.parse_key_result(kr_path, kr_path.read_bytes())
            self._assert_matches_typed_dict(kr_rec, types.Record, expected_types={"unit": (type(None),)})
            self.assertIsNone(kr_rec["unit"])

            # SearchHit & LegacySearchHit contracts across managed and nullable-id scopes
            (root / "Notes/UnmanagedProbe.md").write_text(
                "# Unmanaged Probe\n\nAlpha Launch unmanaged note.\n",
                encoding="utf-8",
            )
            (root / "Inbox/intake-probe.md").write_text(
                "Alpha Launch inbox item.\n",
                encoding="utf-8",
            )
            search.rebuild(root)

            legacy_hit_types: dict[str, tuple[type[Any], ...]] = {
                "path": (str,),
                "id": (str,),
                "title": (str,),
                "start": (int,),
                "end": (int,),
                "text": (str,),
            }
            legacy_hits = search.search(root, "Alpha")
            self.assertTrue(legacy_hits)
            for legacy_hit in legacy_hits:
                self._assert_matches_typed_dict(
                    legacy_hit, types.LegacySearchHit, expected_types=legacy_hit_types
                )

            search_hit_types: dict[str, tuple[type[Any], ...]] = {
                "path": (str,),
                "id": (str, type(None)),
                "type": (str,),
                "title": (str,),
                "direction": (str, type(None)),
                "start": (int,),
                "end": (int,),
                "text": (str,),
                "score": (float,),
            }
            managed_queries: tuple[tuple[types.SearchScope, str], ...] = (
                ("direction", "Focus"),
                ("project", "Alpha"),
                ("note", "milestone"),
                ("person", "Alice"),
                ("team", "Platform"),
                ("task", "Ship"),
                ("plan", "Plan"),
                ("objective", "Deliver"),
                ("okr", "Boolean"),
            )
            for scope, query in managed_queries:
                scoped_hits = search.unified_search(root, query, scopes=(scope,), history="include")
                self.assertTrue(scoped_hits, f"Expected hits for managed scope {scope!r}")
                for hit in scoped_hits:
                    self._assert_matches_typed_dict(hit, types.SearchHit, expected_types=search_hit_types)
                    self.assertIsInstance(hit["id"], str, f"Expected str id for managed scope {scope!r}")

            for nullable_scope in ("unmanaged", "inbox", "original"):
                for hmode in ("exclude", "include"):
                    nullable_hits = search.unified_search(
                        root, "Alpha", scopes=(nullable_scope,), history=hmode
                    )
                    self.assertTrue(
                        nullable_hits,
                        f"Expected hits for {nullable_scope!r} (history={hmode!r})",
                    )
                    for hit in nullable_hits:
                        self._assert_matches_typed_dict(hit, types.SearchHit, expected_types=search_hit_types)
                        self.assertIsNone(
                            hit["id"],
                            f"Expected id=None for scope {nullable_scope!r} (history={hmode!r})",
                        )


if __name__ == "__main__":
    unittest.main()

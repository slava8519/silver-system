"""Shared, read-only catalogue and organization consistency on synthetic vaults."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from second_brain.catalog import api as catalog
from second_brain.core import state_store, storage
from second_brain.people import org_graph
from second_brain.people.api import People, Teams
from second_brain.planning.api import Planning
from second_brain.search import api as search
from second_brain.search import search_index

if __package__:
    from .state_test_helpers import delete_state
else:
    from state_test_helpers import delete_state


class SharedCatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = storage.initialize(Path(temporary.name) / "Synthetic")
        self.database = catalog.database_path(self.root)
        self.teams = Teams(self.root)

    def test_reads_cannot_create_or_upgrade_the_index(self) -> None:
        with catalog.optional(self.root) as db:
            self.assertIsNone(db)
        self.assertEqual(org_graph.load_snapshot(self.root), ({}, {}))
        self.assertFalse(self.database.exists())
        search.rebuild(self.root)
        with catalog.optional(self.root) as db:
            self.assertIsNotNone(db)
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM metadata")
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("PRAGMA user_version=1")
        with catalog.optional(self.root) as db:
            self.assertIsNone(db)
        self.assertEqual(org_graph.load_snapshot(self.root), ({}, {}))
        with catalog.connect(self.database) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
        self.assertTrue(search.refresh_index(self.root))
        with catalog.optional(self.root) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], search_index._VERSION)

    def test_selected_task_paths_follow_moves_duplicates_and_missing_rows(self) -> None:
        planning = Planning(self.root)
        task = planning.create_task("Synthetic task")
        source = self.root / task["path"]
        keys = {task["id"]}

        def lookup() -> list[Path] | None:
            return catalog.catalogue_paths(self.root, "task", "Tasks", keys)

        self.assertIsNone(lookup())
        search.rebuild(self.root)
        self.assertEqual(lookup(), [source])
        target = source.parent / "Nested" / source.name
        target.parent.mkdir()
        source.rename(target)
        self.assertIsNone(lookup())
        self.assertEqual(planning.find("task", task["id"])[0], target)
        self.assertTrue(search.refresh_index(self.root))
        self.assertEqual(lookup(), [target])
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE documents SET id=NULL WHERE type='task'")
        self.assertIsNone(lookup())
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM documents WHERE type='task'")
        self.assertIsNone(lookup())
        self.assertTrue(search.refresh_index(self.root))
        self.assertEqual(lookup(), [target])
        source.write_bytes(target.read_bytes())
        self.assertIsNone(lookup())
        search.refresh_index(self.root)
        with self.assertRaisesRegex(ValueError, "Один ID"):
            lookup()

    def test_snapshot_matches_disk_for_links_and_external_edits(self) -> None:
        boss = self.teams.create_person("Lead", request_id="lead", aliases=["Lead alias"])
        peer = self.teams.create_person("Peer", request_id="peer", placement="directory", manager=boss["id"])
        parent = self.teams.create("Parent", request_id="parent")
        group = self.teams.create("Unit", request_id="unit", parent=parent["id"], leads=[boss["id"]], aliases=["Alias"])
        self.teams.member(group["id"], peer["id"], present=True, revision=group["revision"])
        cold = org_graph.load_snapshot(self.root)
        self.assertEqual(cold[0][peer["id"]]["managerId"], boss["id"])
        self.assertEqual(cold[1][group["id"]]["memberIds"], [peer["id"]])
        self.assertEqual(cold[1][group["id"]]["parentId"], parent["id"])
        self.assertFalse(self.database.exists())
        search.rebuild(self.root)
        with patch.object(Teams, "snapshot_from_disk", side_effect=AssertionError("warm cache expected")):
            self.assertEqual(org_graph.load_snapshot(self.root), cold)
        # The whole catalogue must be current, even for an unrelated note.
        storage.create(self.root, "note", "Other")
        with catalog.optional(self.root) as db:
            self.assertIsNone(db)
        self.assertEqual(org_graph.load_snapshot(self.root), cold)
        self.assertTrue(search.refresh_index(self.root))
        people = People(self.root)
        people.update(peer["id"], people.detail(peer["id"])["revision"], role="Updated")
        changed = org_graph.load_snapshot(self.root)
        self.assertEqual(changed[0][peer["id"]]["role"], "Updated")
        self.assertTrue(search.refresh_index(self.root))
        self.assertEqual(org_graph.load_snapshot(self.root), changed)

    def test_state_only_changes_and_new_people_are_visible(self) -> None:
        peer = self.teams.create_person("Peer", request_id="peer")
        search.rebuild(self.root)
        lead = self.teams.create_person("Lead", request_id="lead")
        self.assertIn(lead["id"], org_graph.load_snapshot(self.root)[0])
        self.assertTrue(search.refresh_index(self.root))
        state_store.write_domain(self.root, "person", peer["id"], "manager", {"id": lead["id"]})
        expected = org_graph.load_snapshot(self.root, use_cache=False)
        self.assertEqual(expected[0][peer["id"]]["managerId"], lead["id"])
        self.assertEqual(org_graph.load_snapshot(self.root), expected)
        self.assertTrue(search.refresh_index(self.root))
        self.assertEqual(org_graph.load_snapshot(self.root), expected)
        delete_state(self.root, "person", peer["id"])
        self.assertIsNone(org_graph.load_snapshot(self.root)[0][peer["id"]]["managerId"])

    def test_unindexed_or_missing_org_projection_falls_back_to_people(self) -> None:
        self.teams.create_person("Peer", request_id="peer")
        expected = org_graph.load_snapshot(self.root, use_cache=False)
        for statement in (
            "DELETE FROM org_entities",
            "UPDATE documents SET type=NULL WHERE type='person'",
            "UPDATE documents SET person_warning=1 WHERE type='person'",
            "UPDATE documents SET id=NULL WHERE type='person'",
        ):
            with self.subTest(statement=statement):
                search.rebuild(self.root)
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(statement)
                with catalog.optional(self.root) as db:
                    self.assertIsNone(catalog.organization_rows(db))
                self.assertEqual(org_graph.load_snapshot(self.root), expected)

    def test_relative_links_re_resolve_on_removed_restored_and_replaced_targets(self) -> None:
        lead = self.teams.create_person("Lead", request_id="lead", placement="directory")
        peer = self.teams.create_person("Peer", request_id="peer", manager=lead["id"])
        group = self.teams.create("Unit", request_id="unit", leads=[lead["id"]])
        self.teams.member(group["id"], lead["id"], present=True, revision=group["revision"])
        # Simulate Markdown-only relations. No state fallback can hide a broken link.
        delete_state(self.root, "person", peer["id"])
        delete_state(self.root, "team", group["id"])
        search.rebuild(self.root)

        def verify(target: str | None) -> None:
            expected = org_graph.load_snapshot(self.root, use_cache=False)
            self.assertEqual(expected[0][peer["id"]]["managerId"], target)
            for field in ("memberIds", "leadIds"):
                self.assertEqual(expected[1][group["id"]][field], [target] if target else [])
            self.assertEqual(org_graph.load_snapshot(self.root), expected)
            self.assertTrue(search.refresh_index(self.root))
            with patch.object(Teams, "snapshot_from_disk", side_effect=AssertionError("warm cache expected")):
                self.assertEqual(org_graph.load_snapshot(self.root), expected)

        directory = self.root / "People" / "Directory"
        moved = directory.rename(self.root / ".removed-synthetic-directory")
        verify(None)
        moved.rename(directory)
        verify(lead["id"])
        directory.rename(moved)
        other = self.teams.create_person("Lead", request_id="replacement", placement="directory")
        self.assertEqual(other["path"], lead["path"])
        self.assertNotEqual(other["id"], lead["id"])
        verify(other["id"])

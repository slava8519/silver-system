"""Profile replacement must not orphan the previous resource's load accounting."""

from __future__ import annotations

import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import TestCase
from unittest.mock import Mock, patch

from second_brain.gateway import api

OLD = {"logs": "grafana", "metrics": "grafana", "code": "git"}


def manifest(revision: str, assignment: dict[str, str]) -> dict[str, Any]:
    groups = sorted(set(assignment.values()))
    rule = dict(name="read", cost=3, timeout=120, maxWindow=60, maxRows=10)
    return {
        "profile": "sample", "revision": revision,
        "groups": [dict(id=group, concurrency=3, perMinute=10, unitsPerMinute=30) for group in groups],
        "sources": [dict(id=source, group=group, tools=[rule]) for source, group in assignment.items()],
    }


class GroupTransitionTests(TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.home = base / "state"
        self.vault = base / "notes"
        self.vault.mkdir()
        self.elapsed = 0.0
        clock = SimpleNamespace(time=lambda: 1800000000.0 + self.elapsed)
        for module in ("ledger", "group_policy", "dashboard"):
            patched = patch(f"second_brain.gateway.{module}.time", clock)
            patched.start()
            self.addCleanup(patched.stop)
        self.revision = ""
        self.publish(OLD)

    def publish(self, assignments: dict[str, str], *, busy: bool = False) -> None:
        next_rev = f"{int(self.revision or '0', 16) + 1:064x}"
        payload = manifest(next_rev, assignments)
        prepare = Mock()
        if busy:
            with self.assertRaisesRegex(ValueError, "^group_busy$"):
                api.publish(self.home, self.vault, payload, expected=self.revision, prepare=prepare)
            prepare.assert_not_called()
        else:
            api.publish(self.home, self.vault, payload, expected=self.revision, prepare=prepare)
            prepare.assert_called_once_with()
            self.revision = next_rev
        self.assertEqual(api.active_revision(self.home), self.revision)

    def start(self, key: str = "1") -> str:
        return api.reserve(self.home, self.revision, "logs", "read", key * 64)

    def test_move_waits_for_group_and_quota_while_unrelated_changes_are_allowed(self) -> None:
        ticket = self.start()
        self.publish(dict(OLD, logs="new"), busy=True)
        self.publish(dict(OLD, metrics="new"), busy=True)
        self.publish(dict(OLD, code="gitea"))
        self.publish(OLD)
        active = next(g for g in api.status(self.home, self.vault)["groups"] if g["id"] == "grafana")
        self.assertEqual((active["active"], active["calls"], active["units"]), (1, 1, 3))
        api.finish(self.home, ticket, "ok")
        self.elapsed = 59.9
        self.publish(dict(OLD, logs="new"), busy=True)
        self.elapsed = 60
        self.publish(dict(OLD, logs="new"))

    def test_old_call_remains_visible_past_rate_window_but_completion_releases_it(self) -> None:
        ticket = self.start()
        self.elapsed = 70
        self.publish(dict(OLD, logs="new"), busy=True)
        api.finish(self.home, ticket, "ok")
        self.publish(dict(OLD, logs="new"))

    def test_removed_source_cannot_reappear_under_fresh_group_while_old_slots_held(self) -> None:
        self.start()
        self.publish({"code": "git"})
        self.publish({"code": "git", "other": "local"})
        self.elapsed = 130  # Expired job still holds capacity through 150.
        self.publish({"logs": "new"}, busy=True)
        self.publish({"metrics": "new"}, busy=True)
        self.publish(OLD)
        self.publish({"code": "git"})
        self.elapsed = 150
        self.publish({"logs": "new", "metrics": "new"})

    def test_detached_source_respects_breaker_even_after_last_quota_and_slot_expire(self) -> None:
        for index in ("1", "2", "3"):
            self.start(index)
        self.publish({"code": "git"})
        # The three expired jobs trip cooldown at t=120, after the last group edit.
        self.elapsed = 151
        self.publish({"metrics": "new"}, busy=True)
        self.elapsed = 180
        self.publish({"metrics": "new"})

    def test_first_upgrade_preserves_live_lease_from_already_detached_source(self) -> None:
        self.start()
        self.publish({"code": "git"})
        # Databases from before this feature have leases but no removal history.
        with closing(sqlite3.connect(self.home / "gateway.sqlite3")) as db, db:
            db.execute("DROP TABLE detached_groups")
        self.publish({"logs": "new"}, busy=True)
        self.publish({"code": "git"})
        self.publish({"logs": "new"}, busy=True)
        self.elapsed = 150
        self.publish({"logs": "new"})

    def test_new_work_does_not_resurrect_a_long_drained_historical_group(self) -> None:
        ticket = self.start()
        self.publish({"code": "git", "logs": "grafana"})
        self.elapsed = 45
        api.finish(self.home, ticket, "ok")
        self.elapsed = 65
        self.start("2")
        self.publish(dict(OLD, metrics="new"))

    def test_move_after_finished_failures_waits_for_actual_cooldown(self) -> None:
        tickets = [self.start(str(i)) for i in range(3)]
        self.elapsed = 20
        for ticket in tickets:
            api.finish(self.home, ticket, "error")
        self.elapsed = 61
        self.publish(dict(OLD, logs="new"), busy=True)
        self.publish({"code": "git"})
        self.elapsed = 79
        self.publish(dict(OLD, metrics="new"), busy=True)
        self.elapsed = 80
        self.publish(dict(OLD, metrics="new"))

"""Exercise the controller and the in-Pod SQL script without a database."""
from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
import json
import os
import sys
import unittest
from unittest.mock import MagicMock, Mock, patch

from lab.analyst import exam_database
from lab.analyst.cluster import Cluster


class DatabaseModeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.lab = Mock(delivery=True, project="sba-lab-ab123456")
        self.lab.path = MagicMock()
        self.cluster = Cluster(self.lab)
        self.driver = Mock()
        self.transaction = MagicMock()
        self.driver.Deliveries.return_value.connect.return_value = self.transaction
        self.conn = self.transaction.__enter__.return_value
        self.conn.execute.return_value.fetchone.return_value = ("shop", "shop")
        self.env = dict(PGHOST="postgres", PGDATABASE="shop", PGUSER="shop", RUN_ID=self.cluster.name)

    def invoke(self, mode: str) -> list[str]:
        self.conn.reset_mock()
        out = StringIO()
        with patch.dict(sys.modules, {"delivery": self.driver}), patch.dict(os.environ, self.env, clear=True), \
                patch.object(sys, "argv", ["-c", self.cluster.name, mode]), redirect_stdout(out):
            exec(exam_database.SWITCH, {})
        self.assertEqual(json.loads(out.getvalue()), mode)
        return [call.args[0] for call in self.conn.execute.call_args_list]

    def test_controller_only_uses_the_owned_delivery_cluster_and_courier(self) -> None:
        with patch.object(exam_database, "inside", return_value="slow") as run:
            exam_database.set_mode(self.cluster, "slow")
            run.assert_called_once_with(self.cluster, "courier", exam_database.SWITCH, self.lab.project, "slow")
            run.reset_mock()
            with self.assertRaises(ValueError):
                exam_database.set_mode(self.cluster, "unknown")
            self.lab.delivery = False
            with self.assertRaises(ValueError):
                exam_database.set_mode(self.cluster, "reject")
            self.lab.delivery = True
            self.lab.project = "another"
            with self.assertRaises(ValueError):
                exam_database.set_mode(self.cluster, "normal")
            run.assert_not_called()

    def test_only_inserts_are_affected_and_reset_is_repeatable(self) -> None:
        clean = self.invoke("normal")
        self.assertEqual(clean, self.invoke("normal"))
        self.assertEqual(len(clean), 3)
        self.assertRegex(clean[1], r"^DROP TRIGGER IF EXISTS sb_delivery_exam_[a-f0-9]{24} ON public\.deliveries$")
        self.assertRegex(clean[2], r"^DROP FUNCTION IF EXISTS public\.sb_delivery_exam_[a-f0-9]{24}\(\)$")
        for mode, effect in (("slow", "pg_sleep(0.145)"), ("reject", "ERRCODE = '55000'")):
            sql = self.invoke(mode)
            self.assertEqual(sql[:-2], clean)
            self.assertIn(effect, sql[-2])
            self.assertIn("BEFORE INSERT ON public.deliveries FOR EACH ROW", sql[-1])

    def test_refuse_mismatched_target_before_ddl(self) -> None:
        self.env["RUN_ID"] = "other"
        with self.assertRaisesRegex(RuntimeError, "context"):
            self.invoke("normal")
        self.driver.Deliveries.assert_not_called()
        self.env["RUN_ID"] = self.cluster.name
        self.conn.execute.return_value.fetchone.return_value = ("other", "shop")
        with self.assertRaisesRegex(RuntimeError, "database or role"):
            self.invoke("slow")
        self.conn.execute.assert_called_once_with("SELECT current_database(), current_user")

    def test_ddl_error_aborts_transaction(self) -> None:
        self.conn.execute.side_effect = [self.conn.execute.return_value, None, None, RuntimeError("DDL failed")]
        self.transaction.__exit__.return_value = False
        with self.assertRaisesRegex(RuntimeError, "DDL failed"):
            self.invoke("reject")
        self.assertIs(self.transaction.__exit__.call_args.args[0], RuntimeError)
        self.conn.commit.assert_not_called()

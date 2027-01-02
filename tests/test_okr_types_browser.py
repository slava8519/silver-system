"""Chromium CDP E2E tests for OKR KR types, 4-level report, draft mode, and lifecycle modals."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import threading
import unittest

from second_brain.core import storage
from second_brain.interfaces.web.webserver import server
from second_brain.vault import api as vault_api

if __package__:
    from .browser_runner import chromium
    from .cli_test_helpers import run_cli_json
    from .vault_test_helpers import fixed_planning_date
else:
    from browser_runner import chromium
    from cli_test_helpers import run_cli_json
    from vault_test_helpers import fixed_planning_date

SCRIPT = Path(__file__).resolve().parent / "browser" / "okr-kr-types-lifecycle.mjs"


class OkrTypesAndLifecycleBrowserTests(unittest.TestCase):
    def test_okr_kr_types_report_draft_and_lifecycle_flow(self) -> None:
        with fixed_planning_date(2026, 12, 20), TemporaryDirectory() as tmp:
            root = storage.initialize(Path(tmp) / "OKR Browser Vault")
            dir_it = run_cli_json(root, "create", "direction", "ИТ-проекты")["id"]
            dir_life = run_cli_json(root, "create", "direction", "Личное")["id"]
            run_cli_json(root, "create", "direction", "Парфюмерия")

            src = run_cli_json(
                root,
                "create",
                "note",
                "Источник метрик дашборда",
                "--direction",
                dir_it,
                "--body",
                "2026-10-25 SLA 97.5%.\n2026-12-15 Конверсия 45% по дашборду.",
            )
            src_line = storage.read_record(root / src["path"])["body_start"]

            plan = run_cli_json(
                root, "plan-create", "OKR Q4 · Подготовка платформы к зимнему сезону и запуск новых сервисов",
                "--period", "2026-Q4", "--status", "active", "--request-id", "br-plan",
            )
            obj_it = run_cli_json(
                root, "okr-objective-create", "Запустить платформу и обеспечить доступность всех сервисов при пиковой нагрузке",
                "--plan", plan["id"], "--direction", dir_it, "--request-id", "br-obj-it",
            )
            obj_life = run_cli_json(root, "okr-objective-create", "Личный баланс", "--plan", plan["id"], "--direction", dir_life, "--request-id", "br-obj-life")

            kr_m = run_cli_json(
                root,
                "okr-create",
                "Ежемесячно проверять доступность API по всем регионам и соблюдать согласованный SLA",
                "--objective-id",
                obj_it["id"],
                "--kr-kind",
                "monthly_metric",
                "--reason",
                "Ежемесячный SLA",
                "--weight",
                "0.3",
                "--request-id",
                "br-kr-m",
                "--criteria-json",
                json.dumps([
                    {
                        "title": "SLA API",
                        "kind": "numeric",
                        "period": "month",
                        "mode": "every",
                        "unit": "%",
                        "operator": ">=",
                        "target": "99",
                        "monthlyTargets": {"2026-10": "97", "2026-11": "98", "2026-12": "99"},
                    }
                ]),
            )
            run_cli_json(
                root,
                "okr-criterion-measure",
                kr_m["id"],
                kr_m["criteria"][0]["id"],
                "--value",
                "97.5",
                "--date",
                "2026-10-25",
                "--source",
                src["path"],
                "--line",
                str(src_line),
                "--revision",
                kr_m["revision"],
            )

            kr_q = run_cli_json(
                root,
                "okr-create",
                "Квартальная конверсия",
                "--objective-id",
                obj_it["id"],
                "--kr-kind",
                "quarterly_metric",
                "--reason",
                "Квартальная метрика",
                "--weight",
                "0.3",
                "--request-id",
                "br-kr-q",
                "--criteria-json",
                json.dumps([{"title": "Конверсия", "kind": "numeric", "period": "quarter", "unit": "%", "operator": ">=", "target": "40"}]),
            )

            t_dl1 = run_cli_json(root, "task-create", "Поднять шлюз", "--direction", dir_it, "--due", "2026-12-18")
            run_cli_json(
                root,
                "task-readiness",
                t_dl1["id"],
                "--date",
                "2026-12-01",
                "--kind",
                "fact",
                "--value",
                "50",
                "--actor",
                "manual",
                "--reason",
                "В работе",
                "--revision",
                t_dl1["revision"],
            )
            kr_d1 = run_cli_json(
                root,
                "okr-create",
                "Релиз шлюза",
                "--objective-id",
                obj_it["id"],
                "--kr-kind",
                "deadline",
                "--reason",
                "Этапный КР",
                "--weight",
                "0.2",
                "--task",
                t_dl1["id"],
                "--request-id",
                "br-kr-d1",
            )
            run_cli_json(
                root,
                "gantt-outcome",
                plan["id"],
                "result/" + kr_d1["id"],
                "--mode",
                "deadline",
                "--due-month",
                "2026-12",
                "--actor",
                "manual",
                "--revision",
                run_cli_json(root, "gantt-outcomes", plan["id"])["revision"],
            )
            r_d1 = run_cli_json(root, "okr-criterion-add", kr_d1["id"], "Готовность релиз-ноутс", "--kind", "boolean", "--revision", kr_d1["revision"], "--request-id", "br-crit-1")
            run_cli_json(root, "okr-criterion-add", kr_d1["id"], "Вспомогательный критерий", "--kind", "numeric", "--unit", "шт", "--operator", ">=", "--target", "3", "--revision", r_d1["revision"], "--request-id", "br-crit-2")

            t_dl2 = run_cli_json(root, "task-create", "Нагрузочное тестирование", "--direction", dir_it, "--due", "2026-12-22")
            kr_d2 = run_cli_json(
                root,
                "okr-create",
                "Нагрузочный прогон",
                "--objective-id",
                obj_it["id"],
                "--kr-kind",
                "deadline",
                "--reason",
                "Второй проектный КР",
                "--weight",
                "0.1",
                "--task",
                t_dl2["id"],
                "--request-id",
                "br-kr-d2",
            )
            run_cli_json(
                root,
                "gantt-outcome",
                plan["id"],
                "result/" + kr_d2["id"],
                "--mode",
                "deadline",
                "--due-month",
                "2026-12",
                "--actor",
                "manual",
                "--revision",
                run_cli_json(root, "gantt-outcomes", plan["id"])["revision"],
            )

            t_life = run_cli_json(root, "task-create", "Марафон подготовки", "--direction", dir_life, "--due", "2026-11-20")
            kr_life = run_cli_json(
                root,
                "okr-create",
                "Пробежать полумарафон",
                "--objective-id",
                obj_life["id"],
                "--kr-kind",
                "deadline",
                "--reason",
                "Личный рубеж",
                "--weight",
                "1",
                "--task",
                t_life["id"],
                "--request-id",
                "br-kr-life",
            )
            run_cli_json(
                root,
                "gantt-outcome",
                plan["id"],
                "result/" + kr_life["id"],
                "--mode",
                "deadline",
                "--due-month",
                "2026-11",
                "--actor",
                "manual",
                "--revision",
                run_cli_json(root, "gantt-outcomes", plan["id"])["revision"],
            )

            ms_task = run_cli_json(root, "task-create", "Веха SLA", "--kind", "milestone", "--direction", dir_it, "--due", "2026-12-28")
            run_cli_json(root, "plan-add", plan["id"], ms_task["id"])
            plan_rev = run_cli_json(root, "plan-summary", plan["id"])["revision"]
            run_cli_json(
                root,
                "gantt-metric",
                plan["id"],
                kr_m["id"],
                kr_m["criteria"][0]["id"],
                "--owner",
                "objective",
                "--point",
                f"{ms_task['id']}=target",
                "--revision",
                plan_rev,
            )

            httpd = server(root, 0, mode="work")
            thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            try:
                base_url = f"http://127.0.0.1:{httpd.server_port}"
                payload = {
                    "planId": plan["id"],
                    "objItId": obj_it["id"],
                    "objLifeId": obj_life["id"],
                    "krMonthlyId": kr_m["id"],
                    "krQuarterlyId": kr_q["id"],
                    "krDeadlineId": kr_d1["id"],
                    "krDeadline2Id": kr_d2["id"],
                    "srcTitle": src["title"],
                    "asOf": "2026-12-20",
                }
                with chromium() as profile, profile.cdp() as port_file:
                    subprocess.run(
                        ["node", str(SCRIPT), str(port_file), base_url, json.dumps(payload)],
                        check=True,
                        timeout=60,
                    )
            finally:
                httpd.shutdown()
                thread.join()
                httpd.server_close()

            report = vault_api.check_vault(root, links=True)
            self.assertEqual(report["issues"]["total"], 0)


if __name__ == "__main__":
    unittest.main()

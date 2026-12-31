"""Build a separate practice vault with sourced key results in three directions."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
import sys

if __package__:
    from ._scaffold import atomic_vault, create_cited_note, ensure_repo_on_path, markdown_link, run_vault_cli
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _scaffold import atomic_vault, create_cited_note, ensure_repo_on_path, markdown_link, run_vault_cli

ensure_repo_on_path()
from examples.planning_vault import generate as generate_plans
from second_brain.core import api as core
from second_brain.okr.api import KeyResults
from second_brain.planning.api import GanttReport, Planning, set_outcome, transfer_result


def _seed_v2_okr(
    root: Path, quarter: dict[str, object], cards: list[dict[str, object]],
    tasks: dict[str, dict[str, object]],
) -> None:
    """Add ratio metric_periods, Delivery Report v2 sections/snapshot, and gantt_transfer."""
    planning = Planning(root)
    results = KeyResults(root)
    today = date.today()
    prev_day = (today.replace(day=1) - timedelta(days=1)).isoformat()
    today_iso = today.isoformat()
    q_start_month = (today.month - 1) // 3 * 3 + 1
    agreed_month = f"{today.year}-{q_start_month + 1:02}"
    proposed_month = f"{today.year}-{q_start_month + 2:02}"
    start_day = f"{today.year}-{q_start_month:02}-01"
    next_year, next_month = (today.year + 1, 1) if q_start_month + 3 > 12 else (today.year, q_start_month + 3)
    transfer_month = f"{next_year}-{next_month:02}"

    it_kr = cards[0]
    it_direction = tasks["Проверить восстановление базы"]["direction"]
    personal_direction = tasks["Забрать дорожный набор"]["direction"]

    # 1. Ratio metric_periods criterion on IT KR in Q4 plan (2026-10 / 2026-11).
    it_kr = results.add_criterion(
        str(it_kr["id"]), title="Доля успешных прогонов", kind="numeric", unit="%",
        operator=">=", target=80, period="month", mode="once", ratio=True,
        request_id="v2-ratio", revision=str(it_kr["revision"]),
    )
    ratio_cid = it_kr["criteria"][-1]["id"]
    for obs_day, num, den, title in (
        ("2026-10-20", 3, 5, "Октябрьский прогон Маяка"),
        ("2026-11-21", 9, 10, "Ноябрьский прогон Маяка"),
    ):
        quote = f"{obs_day}. Через стенд без ручных шагов прошло {num} из {den} прогонов."
        _, src = create_cited_note(
            root, title, quote, direction=str(it_direction),
            request_id="v2-obs/" + obs_day, include_quote=False,
        )
        it_kr = results.observe_criterion(
            str(it_kr["id"]), ratio_cid, date=obs_day, numerator=num, denominator=den,
            revision=str(it_kr["revision"]), source=src,
        )

    # 2. Active Delivery v2 plan with outcomes, ratio metric_periods, Delivery Report v2 fragments & snapshot.
    delivery_plan = planning.create_plan(f"Доставка v2 · {today.year}")
    v2_goal = results.create_objective("Устойчивость выпуска Маяка", plan_id=delivery_plan["id"], direction=it_direction)
    v2_task = planning.create_task_in_plan(delivery_plan["id"], "Проверить стенд доставки", direction=it_direction,
                                          due=f"{agreed_month}-21")
    v2_kr = results.create("Успешные прогоны доставки", objective_id=v2_goal["id"],
                           task_ids=[v2_task["id"]], unit="%", target="80")
    v2_kr = results.add_criterion(
        v2_kr["id"], title="Доля успешных сборок", kind="numeric", unit="%",
        operator=">=", target=80, period="month", mode="once", ratio=True,
        request_id="v2-delivery-ratio", revision=v2_kr["revision"],
    )
    v2_cid = v2_kr["criteria"][-1]["id"]
    for obs_day, num, den, title in (
        (prev_day, 3, 5, "Предыдущий прогон доставки"),
        (today_iso, 9, 10, "Текущий прогон доставки"),
    ):
        quote = f"{obs_day}. Через стенд без ручных шагов прошло {num} из {den} сборок."
        _, src = create_cited_note(
            root, title, quote, direction=str(it_direction),
            request_id="v2-del-obs/" + obs_day, include_quote=False,
        )
        v2_kr = results.observe_criterion(
            v2_kr["id"], v2_cid, date=obs_day, numerator=num, denominator=den,
            revision=v2_kr["revision"], source=src,
        )

    prop_goal = results.create_objective("Поездка без задержек", plan_id=delivery_plan["id"], direction=personal_direction)
    prop_kr = results.create("Сбор дорожного комплекта", objective_id=prop_goal["id"])
    set_outcome(
        root, delivery_plan["id"], "result/" + v2_kr["id"], mode="metric",
        start=start_day, due_month=agreed_month, revision=planning.view(delivery_plan["id"])["revision"],
    )
    prop_text = f"{today_iso}. Закупка весов задерживается, предлагаем сдвиг на {proposed_month}."
    _, prop_src = create_cited_note(
        root, "Основание переноса набора", prop_text,
        direction=str(personal_direction), request_id="v2-outcome/prop",
    )
    set_outcome(
        root, delivery_plan["id"], "result/" + prop_kr["id"], mode="deadline",
        proposed_month=proposed_month, actor="ai", reason="Ожидаем завершения сборов",
        sources=[prop_src], revision=planning.view(delivery_plan["id"])["revision"],
    )

    esc_text = f"{today_iso}. Доступ к стенду закрыт, нужен пропуск от службы безопасности."
    _, esc_src = create_cited_note(
        root, "Доступ к стенду Маяка", esc_text,
        direction=str(it_direction), request_id="v2-report/esc",
    )
    sum_text = f"{today_iso}. Доля успешных сборок выросла до 90% при цели 80%."
    _, sum_src = create_cited_note(
        root, "Сводка этапа Маяка", sum_text,
        direction=str(it_direction), request_id="v2-report/sum",
    )

    # 3. gantt_transfer scenario: create next-period plan + objective and transfer a dedicated KR.
    transfer_task = planning.create_task("Подготовить стенд отката", direction=it_direction, due=f"{proposed_month}-20")
    planning.add_task(delivery_plan["id"], transfer_task["id"])
    moving_kr = results.create("Готовность стенда отката", objective_id=v2_goal["id"],
                               task_ids=[transfer_task["id"]])
    next_plan = planning.create_plan(f"Следующий период v2 · {next_year}")
    next_goal = results.create_objective("Развитие надёжности", plan_id=next_plan["id"], direction=it_direction)
    decision_text = f"{today_iso}. Заказчик согласовал перенос стенда отката на {transfer_month}."
    _, decision_src = create_cited_note(
        root, "Согласование переноса стенда отката", decision_text,
        direction=str(it_direction), request_id="v2-transfer/decision",
    )
    preview = transfer_result(
        root, delivery_plan["id"], moving_kr["id"],
        target_plan_id=next_plan["id"], target_objective_id=next_goal["id"],
        revision=planning.view(delivery_plan["id"])["revision"],
        target_revision=planning.view(next_plan["id"])["revision"],
        reason="Перенос по согласованию заказчика", sources=[decision_src],
        actor="ai", customer_decision=True, due_month=transfer_month,
    )
    transfer_result(
        root, delivery_plan["id"], moving_kr["id"],
        target_plan_id=next_plan["id"], target_objective_id=next_goal["id"],
        revision=preview["revision"], target_revision=preview["targetRevision"],
        reason="Перенос по согласованию заказчика", sources=[decision_src],
        actor="ai", customer_decision=True, due_month=transfer_month, token=preview["token"],
    )

    report = GanttReport(root)
    draft = report.view(delivery_plan["id"], today_iso)
    edited = report.brief(
        delivery_plan["id"], today_iso, draft["revision"],
        [
            {"objectiveId": v2_goal["id"], "field": "summary",
             "text": "ИТ-поток в работе: доля успешных сборок 90% при цели 80%.", "sources": [sum_src]},
            {"objectiveId": v2_goal["id"], "field": "escalation",
             "resultId": v2_kr["id"], "blocked": "Доступ к стенду закрыт",
             "action": "Выдать пропуск для стенда", "confirmed": True, "external": True,
             "unresolved": True, "sources": [esc_src]},
        ],
        actor="ai",
    )
    snapshot = report.save(delivery_plan["id"], today_iso, revision=edited["revision"])
    with (root / "Home.md").open("a", encoding="utf-8") as home:
        home.write("\n## Сценарии v2: отчёт, доли и перенос КР\n\n")
        home.write("- " + markdown_link(delivery_plan["title"], root / delivery_plan["path"], root) +
                   " — план Delivery v2 и долевых критериев.\n")
        home.write("- " + markdown_link("Снимок доклада v2", root / snapshot["snapshots"][0]["path"], root) + "\n")
        home.write("- " + markdown_link(next_plan["title"], root / next_plan["path"], root) +
                   " — план назначения после переноса КР (`gantt_transfer`).\n")


def _populate(root: Path, *, legacy: bool = False, v2: bool = False) -> None:
    root = root.resolve()
    planning = Planning(root)
    tasks = {task["title"]: task for task in planning.tasks()}
    results = KeyResults(root)
    cards = []
    if not legacy:
        quarter = planning.create_plan("OKR на IV квартал")
        planning.add_task(quarter["id"], tasks["Выбрать чехол для документов"]["id"])
    for task_title, objective, metric, unit, target, actual, note_title, observation in (
        ("Проверить восстановление базы", "Ускорить восстановление Маяка",
         "Время восстановления базы", "мин", "15", "18", "Протокол восстановления Маяка",
         "2026-11-22. Восстановление базы на стенде заняло 18 мин."),
        ("Забрать дорожный набор", "Облегчить багаж для поездки",
         "Масса дорожного набора", "кг", "4", "4.2", "Взвешивание дорожного набора",
         "2026-11-22. Масса собранного дорожного набора — 4,2 кг."),
        ("Сравнить кедровые пробы", "Увеличить стойкость кедровой композиции",
         "Стойкость кедровой ноты", "ч", "6", "3.5", "Наблюдение за кедровой пробой",
         "2026-11-22. Кедровая нота на контрольном блоттере различалась 3,5 ч."),
    ):
        task = tasks[task_title]
        _, source_ref = create_cited_note(root, note_title, observation, direction=task["direction"])
        if legacy:
            parent: dict[str, object] = {"objective": objective, "direction": task["direction"]}
        else:
            goal = results.create_objective(objective, plan_id=quarter["id"], direction=task["direction"])
            parent = {"objective_id": goal["id"]}
        card = results.create(metric, unit=unit, target=target, task_ids=[task["id"]], **parent)
        cards.append(results.measure(
            card["id"], value=actual, date="2026-11-22", revision=card["revision"],
            source=source_ref,
        ))
    with (root / "Home.md").open("a", encoding="utf-8") as home:
        home.write("\n## Цели и ключевые результаты\n\n"
                   "Все замеры учебные. Откройте результат, чтобы сверить значение с протоколом "
                   "и перейти к связанной задаче.\n\n")
        for card in cards:
            home.write("- " + markdown_link(card["title"], root / card["path"], root) + "\n")
        if not legacy:
            home.write("\n## Общий Гант квартала\n\n")
            home.write(markdown_link(quarter["title"], root / quarter["path"], root) +
                       " объединяет три цели. Откройте этот план в рабочей оболочке, чтобы увидеть "
                       "две проектные работы, личное дело и отдельную задачу без связи с КР.\n")
    if v2 and not legacy:
        _seed_v2_okr(root, quarter, cards, tasks)


def generate(destination: Path | str, *, legacy: bool = False, v2: bool = False) -> Path:
    with atomic_vault(
        destination,
        busy_message="Каталог учебного хранилища уже занят: {target}",
    ) as (staged, target):
        root = generate_plans(staged, v2=v2)
        _populate(root, legacy=legacy, v2=v2)
    return target


if __name__ == "__main__":
    run_vault_cli(
        __doc__,
        lambda args: generate(args.destination, v2=args.v2),
        configure=lambda parser: parser.add_argument(
            "--v2",
            action="store_true",
            help="добавить долевые критерии, доклад v2, перенос КР, card_question и защиту прогноза",
        ),
    )

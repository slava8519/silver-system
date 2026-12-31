"""Create a separate planning practice vault for IT, personal life and perfumery."""

from __future__ import annotations

from pathlib import Path
import sys
from urllib.parse import quote

if __package__:
    from ._scaffold import atomic_vault, ensure_repo_on_path, markdown_link, run_vault_cli, seed_scenarios_home
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _scaffold import atomic_vault, ensure_repo_on_path, markdown_link, run_vault_cli, seed_scenarios_home

ensure_repo_on_path()
from second_brain.core import api as core, state_store
from second_brain.inbox.api import CardQuestions
from second_brain.planning.api import Planning, Schedule


def create_examples(root: Path | str) -> None:
    """Populate a fresh vault with the three synthetic scenario directions."""
    seed_scenarios_home(root)


def _seed_v2(root: Path, personal_id: str, protected_task_id: str) -> None:
    """Add v2 card_questions pending items and a manual forecast_protection case."""
    note_a = core.create(
        root, "note", "Заметка о чехле",
        "Запасной ключ лежит в синем чехле.",
        direction=personal_id, request_id="v2-question/a",
    )
    note_b = core.create(
        root, "note", "Сверка сборов",
        "Запасной ключ переложили в красный чехол.",
        direction=personal_id, request_id="v2-question/b",
    )
    refs = []
    for path, quote_text in ((note_a, "Запасной ключ лежит в синем чехле."),
                             (note_b, "Запасной ключ переложили в красный чехол.")):
        card = state_store.apply_revision(root, core.read_record(path))
        refs.append({
            "id": card["id"],
            "revision": card["revision"],
            "line": card["body_start"],
            "quote": quote_text,
        })
    CardQuestions(root).ask({"reason": "Где сейчас находится запасной ключ?", "sources": refs})

    schedule = Schedule(root)
    preview = schedule.preview(
        protected_task_id, "forecast", "2026-11-29",
        actor="manual", reason="Решение владельца",
    )
    schedule.apply(
        protected_task_id, "forecast", "2026-11-29", preview["revision"],
        actor="manual", reason="Решение владельца",
    )
    with (root / "Home.md").open("a", encoding="utf-8") as home:
        home.write("\n## Сценарии v2\n\n")
        home.write("- " + markdown_link("Заметка о чехле", note_a, root) +
                   " и " + markdown_link("Сверка сборов", note_b, root) +
                   " — открытый вопрос по карточкам (`card_questions`).\n")


def generate(destination: Path | str, *, v2: bool = False) -> Path:
    with atomic_vault(
        destination,
        busy_message="Каталог учебного хранилища уже занят: {target}",
    ) as (root, target):
        create_examples(root)
        records = {record["title"]: record for _, record in core.iter_records(root)}
        personal = records["Личное"]["id"]
        perfume = records["Парфюмерия"]["id"]
        mayak = records["Переезд базы заказов"]["id"]
        series_path = core.create(root, "project", "Выпуск кедровой серии",
                                  "Цель — подготовить пробную серию.", direction=perfume,
                                  aliases=["Кедровая серия"])
        series = core.read_record(series_path)["id"]

        planning = Planning(root)
        week = planning.create_plan("План недели")
        launch = planning.create_plan("Запуск Маяка")
        travel = planning.create_plan("Подготовка к поездке")
        trials = planning.create_plan("Пробы кедровой серии")
        recovery = planning.create_task("Проверить восстановление базы", project=mayak, due="2026-11-25")
        travel_kit = planning.create_task("Забрать дорожный набор", direction=personal, due="2026-11-26")
        compare = planning.create_task("Сравнить кедровые пробы", project=series, due="2026-11-27")
        spare = planning.create_task("Выбрать чехол для документов", direction=personal)
        for task, plan in ((recovery, launch), (travel_kit, travel), (compare, trials)):
            planning.add_task(week["id"], task["id"])
            planning.add_task(plan["id"], task["id"])
        planning.add_task(travel["id"], spare["id"])

        with (root / "Home.md").open("a", encoding="utf-8") as home:
            home.write("\n## Учебные планы\n\n"
                       "Сроки в примерах вымышлены. В плане недели собраны задачи всех трёх направлений.\n\n")
            for plan in (week, launch, travel, trials):
                home.write(f'- [{plan["title"]}]({quote(plan["path"])})\n')
        if v2:
            _seed_v2(root, personal, spare["id"])
    return target


if __name__ == "__main__":
    run_vault_cli(
        __doc__,
        lambda args: generate(args.destination, v2=args.v2),
        configure=lambda parser: parser.add_argument(
            "--v2",
            action="store_true",
            help="добавить открытый card_question и защищённый ручной прогноз",
        ),
    )

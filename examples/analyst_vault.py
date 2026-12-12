"""Generate an offline, synthetic vault. The optional shop-lab connections live outside it."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
from typing import Any
from urllib.parse import quote

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from second_brain.core import api as core
from second_brain.project_records import api as projects
from second_brain.vault import api as vault


def _seed(root: Path) -> tuple[dict[str, str], dict[str, Path]]:
    scenarios = json.loads(Path(__file__).with_name("scenarios.json").read_text(encoding="utf-8"))
    directions = {}
    records = {}
    for key, scenario in zip(("it", "personal", "perfumery"), scenarios):
        area = core.create(root, "direction", scenario["direction"], scenario["description"],
                           aliases=[scenario["en"]["direction"]])
        directions[key] = core.read_record(area)["id"]
        for item in scenario["records"]:
            aliases = item["aliases"] + item["en"]["aliases"]
            records[aliases[0]] = core.create(root, item["type"], item["title"], item["body"],
                                             aliases=aliases, direction=directions[key])
    return directions, records


def _link(path: Path) -> str:
    """Relative Markdown link from a note to another generated card."""
    relative = path.name if path.parent.name == "Notes" else f"../{path.parent.name}/{path.name}"
    return f"[{path.stem}]({quote(relative)})"


def _environment(root: Path, direction: str, key: str, title: str, aliases: list[str], body: str) -> str:
    path = core.create(root, "note", title, body, aliases=["environment/v1", key, *aliases], direction=direction)
    return core.read_record(path)["id"]


def _shop(root: Path, direction: str, project: Path) -> str:
    decision = "В учебном магазине сравниваем время ответа POST /orders по запросам. Покупателей не идентифицируем."
    source = core.create(root, "note", "Правило измерений магазина", decision, direction=direction)
    project_id = core.read_record(project)["id"]
    record = projects.read_updates(root, project_id)
    projects.write_update(root, project_id, field="event", revision=record["revision"], text=decision,
                          sources=[{"path": source.relative_to(root).as_posix(), "quote": decision,
                                    "line": core.read_record(source)["body_start"]}])
    return _environment(root, direction, "shop-lab", "Учебный магазин", ["Shop", "Маяк — заказы"], f"""## Назначение
Сопоставить время ответа на оформление заказа и версию приложения.

## Границы
Только shop-lab, время UTC. Сервис orders, операция POST /orders, зависимость pricing.

## Источники
- metrics-lab — дашборд orders-latency, источник shop-prom.
- logs-lab — источник shop-loki, потоки orders, pricing и release.
- code-lab — репозиторий shop/orders.

## Сопоставление
Для одного сервиса сверять environment, service, instance и интервал.
Между сервисами сверять environment, request_id и интервал. У запроса может быть несколько связанных записей.
Сопоставлять commit_sha исполнения с полным SHA в репозитории и записью выпуска.

## Связи и проверка
Проект «Маяк» {_link(project)}, ID {project_id}.
{_link(source)}. Внешние подключения при создании карточки не проверялись.
""")


def _trip(root: Path, direction: str) -> str:
    first = core.create(root, "note", "Бронь TR42 — письмо 1",
                        "TR42 · Рейс R7 · Редакция 1 · Отправление 2026-12-19 10:00 UTC+03:00.\n",
                        aliases=["Booking TR42 v1"], direction=direction)
    second = core.create(root, "note", "Бронь TR42 — письмо 2",
                         "TR42 · Рейс R7 · Редакция 2 · Отправление 2026-12-19 08:00 UTC.\n"
                         "TR24 · Рейс R8 · Редакция 2 · Отправление 2026-12-19 09:00 UTC.\n",
                         aliases=["Booking TR42 v2"], direction=direction)
    return _environment(root, direction, "trip-lab", "Поездка", ["Travel", "Сверка", "Compare"], f"""## Назначение
Сравнить время отправления в двух подтверждениях.

## Границы
Только бронь TR42, рейс R7. В каждом письме указана своя зона времени.

## Источники
Локальные письма {_link(first)} и {_link(second)}.

## Сопоставление
Сверять номер брони, рейс и редакцию. Сравнивать моменты отправления в UTC.

## Связи и проверка
Доступны копии двух писем. Статус рейса у перевозчика не проверялся.
""")


def _scent(root: Path, direction: str, trial: Path) -> str:
    batches = core.create(root, "note", "Каталог партий",
                          "F03 · Кедр · Первая партия SD1, вторая партия SD2.\n",
                          aliases=["Cedar batches"], direction=direction)
    journal = core.create(root, "note", "Журнал проб F03",
                          "F03 · SD1 · Нанесение 2026-11-01 09:00 UTC. Через 24 часа осталась древесная нота.\n"
                          "F03 · SD2 · Нанесение 2026-11-04 09:00 UTC. Через 2 часа осталась древесная нота.\n",
                          aliases=["Cedar journal"], direction=direction)
    return _environment(root, direction, "scent-lab", "Наблюдения за пробами", ["Trials", "Сверка", "Compare"],
                        f"""## Назначение
Проверить, повторилось ли наблюдение на другой партии.

## Границы
Проба F03 «Кедр». Время нанесения в UTC.

## Источники
Локальные записи {_link(batches)} и {_link(journal)}.

## Сопоставление
Сверять код, партию, время нанесения и длительность до наблюдения.

## Связи и проверка
В карточке {_link(trial)} партия не указана. Внешних источников нет.
""")


def _saved_examples(root: Path, environments: dict[str, str]) -> None:
    """Keep the unsolved exercise unchanged unless the caller asks for worked examples."""
    def cite(title: str, offset: int = 0) -> str:
        path = root / "Notes" / (title + ".md")
        source = core.read_record(path)
        line = source["body_start"] + offset
        return f"[{title} · {line}]({quote(path.name)}#L{line}@{source['revision']})"

    def save(key: str, title: str, question: str, conclusion: str, evidence: str,
             limitations: str, next_check: str) -> None:
        parent = core.find_record(root, environments[key])
        relation = f"- environment: {environments[key]} {_link(parent)}"
        parts = [("Вопрос", question), ("Вывод", conclusion), ("Основания", evidence),
                 ("Ограничения", limitations), ("Следующая проверка", next_check), ("Связи", relation)]
        body = "\n\n".join(f"## {label}\n{text}" for label, text in parts) + "\n"
        core.create(root, "note", title, body, aliases=["analysis/v1"], direction=core.read_record(parent)["direction"])

    save("shop-lab", "Как измерять задержку заказа", "Достаточно ли записей, чтобы подтвердить замедление?",
         "В проекте зафиксировано правило измерения. Само замедление пока не подтверждено.",
         cite("Правило измерений магазина"), "В хранилище нет измерений за период.",
         "Сверить одинаковые группы запросов в двух окнах на учебном стенде.")
    save("trip-lab", "Перенос отправления рейса R7", "Как изменилось время по брони TR42?",
         "Отправление перенесли на час позже, с 07:00 на 08:00 UTC.",
         f"- {cite('Бронь TR42 — письмо 1')} — 10:00 UTC+03:00.\n- {cite('Бронь TR42 — письмо 2')} — 08:00 UTC.",
         "Бронь TR24 относится к другому рейсу. Статус у перевозчика не проверен.",
         "Перед выездом уточнить актуальное время.")
    save("scent-lab", "Кедр через сутки", "У обеих партий F03 осталась древесная нота через сутки?",
         "Для SD1 есть наблюдение через 24 часа, для SD2 только через два часа.",
         f"- {cite('Журнал проб F03')} — SD1.\n- {cite('Журнал проб F03', 1)} — SD2.",
         "Данных для сравнения через сутки недостаточно.", "Отметить результат SD2 через 24 часа.")


def generate(destination: Path | str, *, with_analyses: bool = False) -> dict[str, Any]:
    """Publish a new vault with three environments, returning their IDs for a separate client."""
    target = Path(destination).expanduser().absolute()
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"Выберите новый каталог для учебных данных: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        root = core.initialize(Path(temp) / "vault", language="ru")
        directions, records = _seed(root)
        environments = {
            "shop-lab": _shop(root, directions["it"], records["Маяк"]),
            "trip-lab": _trip(root, directions["personal"]),
            "scent-lab": _scent(root, directions["perfumery"], records["Кедр"]),
        }
        if with_analyses:
            _saved_examples(root, environments)
        vault.install_skills(root, language="ru")
        root.rename(target)
    return {"vault": str(target.resolve()), "directions": directions, "environments": environments}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="New vault directory")
    parser.add_argument("--with-analyses", action="store_true", help="Include three saved local analyses with evidence")
    args = parser.parse_args()
    try:
        result = generate(args.destination, with_analyses=args.with_analyses)
    except FileExistsError as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

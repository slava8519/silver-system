"""Materialize independent, editable examples using the regular storage API."""

import json
import os
from pathlib import Path
import tempfile
import uuid
from urllib.parse import quote

from . import demo_cleanup, storage


def _link(root, path, title):
    return f"[{title}]({quote(path.relative_to(root).as_posix())})"


def create_examples(root, language="ru", *, bilingual=True):
    if language not in ("ru", "en"):
        raise ValueError("Choose ru or en.")
    if os.path.lexists(root):
        raise FileExistsError(f"Для примеров нужен новый путь. Уже существует {root}")
    fixture = Path(__file__).resolve().parent.parent / "examples" / "scenarios.json"
    scenarios = json.loads(fixture.read_text(encoding="utf-8"))
    root.parent.mkdir(parents=True, exist_ok=True)
    # Keep partially created examples invisible if generation fails or is interrupted.
    with tempfile.TemporaryDirectory(dir=root.parent) as temporary:
        staged = Path(temporary).resolve() / "vault"
        if bilingual:
            storage.initialize(staged, language=language)
        else:
            storage.initialize(staged)
        en = language == "en"
        home = ["# Three areas in one vault" if en else "# Три направления в одном хранилище", "",
                "Open a record or ask about it in a new chat." if en else "Откройте запись или задайте вопрос о ней в новом чате.", ""]
        catalog = {"vaultId": str(uuid.uuid4()), "directions": {}, "records": {}}
        for scenario in scenarios:
            area = scenario["en"] if en else scenario
            title = area["direction"]
            direction = storage.create(staged, "direction", title, area["description"])
            direction_id = storage.read_record(direction)["id"]
            catalog["directions"][scenario["direction"]] = direction_id
            home.extend([f"## {_link(staged, direction, title)}", ""])
            for record in scenario["records"]:
                versions = (("ru", record), ("en", record["en"])) if bilingual else (("ru", record),)
                for source_language, version in versions:
                    path = storage.create(staged, record["type"], version["title"], version["body"],
                                          aliases=version["aliases"], direction=direction_id)
                    catalog["records"][version["title"]] = storage.read_record(path)["id"]
                    if source_language == language:
                        home.append(f"- {_link(staged, path, version['title'])} — {version['question']}")
            home.append("")
        home.extend(["[Add your own area](Start-Here.md)" if en else "[Как добавить своё направление](Start-Here.md)", ""])
        (staged / "Home.md").write_text("\n".join(home), encoding="utf-8")
        if bilingual:
            directory = staged / "Settings" / "Demo"
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
        demo_cleanup.record_seed(staged)
        if os.path.lexists(root):
            raise FileExistsError(f"Путь для примеров уже занят: {root}")
        staged.rename(root)

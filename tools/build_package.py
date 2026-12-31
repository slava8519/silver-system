"""Build the Second Brain vault skills installation ZIP from the current source tree."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import stat
from tempfile import NamedTemporaryFile
from types import ModuleType
from zipfile import ZIP_STORED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]


def _load_skills_manifest() -> ModuleType:
    manifest_path = ROOT / "second_brain/vault/skills_manifest.py"
    spec = importlib.util.spec_from_file_location("_second_brain_skills_manifest", manifest_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Не удалось загрузить манифест навыков: {manifest_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MANIFEST = _load_skills_manifest()
SKILLS_INVENTORY: dict[str, tuple[str, ...]] = _MANIFEST.SKILLS_INVENTORY
inventory = _MANIFEST.skill_inventory
installed_markdown = _MANIFEST.rewrite_skill_markdown
QUICK_START = """# Установка навыков и стартового хранилища «Второго мозга»

This archive installs the vault skills and starter pages. Extract the whole ZIP, open a terminal
in the folder containing `install.py` and run `python3 install.py "../MyVault" --lang en`.
Install the Python package separately for the CLI and local dashboard.
The repository README covers package installation and updates. If you already have the current
package, you can also update skills in an existing vault with `second-brain --vault "../MyVault" install-skills`.
Use the ZIP installer for migration from a vault containing a legacy `.runtime/` directory.
Open your vault folder in a terminal-enabled assistant. Use brain-start for local work.
Only external MCP connections need Gateway. Review any files listed in instructionsReview
for old local routes and preserve your own rules.

Программа «Второй мозг» (`second-brain`) устанавливается один раз как обычный
Python-пакет (например, `uv tool install .` из корня репозитория программы) и больше не копируется
в папку `.runtime/` внутри хранилища. Этот архив устанавливает или обновляет навыки агентов
(`.agents/skills/brain-*`) и стартовую структуру хранилища.

Распакуйте ZIP целиком и откройте терминал в папке с `install.py`.
Понадобится Python 3.9 или новее с SQLite FTS5. Выберите папку для своего хранилища.

На macOS и Linux выполните `python3 install.py "/путь/к/MyVault"`.
На Windows выполните `py -3 install.py "C:\\путь\\к\\MyVault"`.
Для английских стартовых страниц добавьте `--lang en`, для русских — `--lang ru`.
В шапке веб-оболочки и справочника можно переключиться между English и Русский.

Перед обновлением сделайте полную копию папки хранилища, включая скрытые каталоги.
Храните её отдельно и проверьте установку на второй копии. При обновлении прежней
установки с `.runtime/` установщик бережно удалит неизменённые устаревшие файлы программы
и плагина Obsidian, сохранив ваши заметки и локальные правки. Если установщик запросит
`--backup-dir`, укажите новый каталог вне хранилища для копий заменяемых файлов.
Список параметров доступен через `install.py --help` с тем же Python.

Откройте папку в ИИ-клиенте с терминалом и вызовите brain-start. Сверьте файлы из
instructionsReview и замените прежние указания о локальном MCP с сохранением своих правил.
Gateway нужен только для внешних MCP. Для них используйте brain-gateway в отдельном сеансе.
Для автономной веб-оболочки выполните `second-brain --vault "/путь/к/MyVault" work --port 0`.
В Obsidian откройте папку хранилища и начните с `Home.md`.
"""


def source_bytes(root: Path, name: str) -> bytes:
    path = root
    for part in PurePosixPath(name).parts:
        path = path / part
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT"):
            raise ValueError(f"Символическая ссылка в составе поставки: {name}")
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Для сборки нужен обычный файл: {name}")
    return path.read_bytes()


def build_package(root: Path, output: Path) -> None:
    sources = inventory()
    locations = _MANIFEST.skill_locations(sources)

    archive = {"install.py": source_bytes(root, "tools/install.py"), "START-HERE.md": QUICK_START.encode()}
    archive["vault_starter.py"] = source_bytes(root, "second_brain/vault/vault_starter.py")
    files, source_files = {}, {}
    for source, dest in sources.items():
        raw = source_bytes(root, source)
        data = installed_markdown(raw, source, locations) if source.endswith(".md") else raw
        digest = hashlib.sha256(data).hexdigest()
        archive["payload/" + dest] = data
        files[dest] = digest
        if data != raw:
            source_files[dest] = hashlib.sha256(raw).hexdigest()
    manifest = dict(schema_version=1, files=files, source_files=source_files)
    archive["manifest.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()

    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, prefix=".second-brain-", delete=False) as stream:
        temporary = Path(stream.name)
    try:
        with ZipFile(temporary, "w") as package:
            for name, data in sorted(archive.items()):
                # Stored entries make bytes independent of the platform's zlib.
                entry = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                entry.create_system = 3
                entry.external_attr = (stat.S_IFREG | 0o644) << 16
                package.writestr(entry, data, compress_type=ZIP_STORED)
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Собрать установочный ZIP навыков «Второго мозга».")
    parser.add_argument("--output", type=Path, default=ROOT / "dist/second-brain.zip", help="путь к готовому ZIP")
    args = parser.parse_args()
    try:
        build_package(ROOT, args.output)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Не удалось собрать ZIP: {exc}\n")
    print(args.output.absolute())


if __name__ == "__main__":
    main()

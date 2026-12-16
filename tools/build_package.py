"""Build the Second Brain vault skills installation ZIP from the current source tree."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
from tempfile import NamedTemporaryFile
from urllib.parse import quote, unquote, urlsplit, urlunsplit
from zipfile import ZIP_STORED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]

# The release inventory also works in a downloaded source ZIP, without Git.
# Add new public skill files here; drafts in the same directories stay out of releases.
SKILLS = {
    "brain-analyze": "references/incident.md",
    "brain-ask": "",
    "brain-chat-intake": "",
    "brain-environment": """
        references/clients.md references/context.md references/profile.md
        scripts/environment.py scripts/client_config.py scripts/catalog.py
    """,
    "brain-gateway": "references/rules.md",
    "brain-intake": "references/queue.md",
    "brain-overview": "references/overview.md",
    "brain-person": "references/teams.md references/org-structure.md",
    "brain-personalize": "",
    "brain-plan": """
        references/cycles.md references/dependencies.md references/gantt.md references/okr-progress.md
        references/okr.md references/plans.md references/readiness-estimates.md references/schedule.md
    """,
    "brain-record": "",
    "brain-report": "references/formats.md references/review.md",
    "brain-start": "",
    "brain-update": "scripts/compare.py",
    "brain-vault": "",
    "brain-weekly-review": "",
}
QUICK_START = """# Установка навыков и стартового хранилища «Второго мозга»

This archive installs the vault skills and starter pages. Extract the whole ZIP, open a terminal
in the folder containing `install.py` and run `python3 install.py "../MyVault" --lang en`.
Install the Python package separately for the CLI, MCP server and local dashboard.
The repository README covers package installation and updates. If you already have the current
package, you can also update skills in an existing vault with `second-brain --vault "../MyVault" install-skills`.
Use the ZIP installer for migration from a vault containing a legacy `.runtime/` directory.
For a single MCP entry, install Gateway separately with Python 3.11+ from the same source revision.
Ask brain-gateway to preview the daily profile for your vault. Keep the receipt and verify the
active tools after restarting the client. A direct MCP or standalone CLI setup also remains available.

Программа «Второй мозг» (`second-brain` и `second-brain-mcp`) устанавливается один раз как обычный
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

Для единого подключения установите Gateway отдельно на Python 3.11+ из той же ревизии программы.
Попросите brain-gateway показать план подключения хранилища для повседневной работы. Сохраните
квитанцию для отката и проверьте доступные инструменты после перезапуска клиента. С установкой
поможет `.agents/skills/brain-gateway/references/rules.md` из подготовленного хранилища.
Без шлюза можно подключить прямой MCP `second-brain` (`second-brain --vault "/путь/к/MyVault" mcp`).
Для автономной веб-оболочки выполните `second-brain --vault "/путь/к/MyVault" work --port 0`.
В Obsidian откройте папку хранилища и начните с `Home.md`.
"""


def inventory() -> dict[str, str]:
    """Map each source skill file to its canonical installed location in a vault."""
    result = {}
    for skill, extra in SKILLS.items():
        for name in ["SKILL.md", *extra.split()]:
            source = posixpath.join(".agents/skills", skill, name)
            result[source] = source
    return result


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


# Inline links as used in the shipped Markdown. Leave fenced examples and quoted
# snippets intact so users can copy the original commands or Markdown syntax.
INLINE = re.compile(r"`+[^`\n]*`+|\[(?P<label>[^\]\n]+)\]\((?P<url><[^>\n]+>|[^()\s]+)\)")
FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})")


def installed_markdown(data: bytes, source: str, locations: dict[str, str]) -> bytes:
    def rewrite(match: re.Match[str]) -> str:
        target = match.group("url")
        if not target:
            return match[0]
        parts = urlsplit(target.strip("<>"))
        if not parts.path or parts.scheme or parts.netloc or parts.path.startswith("/"):
            return match[0]
        relative = unquote(parts.path)
        original = posixpath.normpath(posixpath.join(posixpath.dirname(source), relative))
        if original in ("README.md", "ROADMAP.md") or original.split("/")[0] == "docs":
            return f"{match['label']} (в документации пакета, `{original}`)"
        if original == "AGENTS.md" or original.split("/")[0] in ("tests", "tools"):
            return f"{match['label']} (в исходниках, `{original}`)"
        if original not in locations:
            raise ValueError(f"{source}: ссылка ведёт за пределы поставки: {target}")
        moved = posixpath.relpath(locations[original], posixpath.dirname(locations[source]))
        if relative.endswith("/"):
            moved += "/"
        if moved == relative:
            return match[0]
        url = urlunsplit(("", "", quote(moved), parts.query, parts.fragment))
        return f"[{match['label']}]({url})"

    lines = []
    fence = None
    for line in data.decode("utf-8").splitlines(keepends=True):
        marker = FENCE.match(line)
        if marker and fence is None:
            fence = marker[1]
        elif fence:
            if marker and marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = None
        else:
            line = INLINE.sub(rewrite, line)
        lines.append(line)
    return "".join(lines).encode("utf-8")


def build_package(root: Path, output: Path) -> None:
    sources = inventory()
    locations = dict(sources)
    for source, dest in sources.items():
        for original, installed in zip(PurePosixPath(source).parents, PurePosixPath(dest).parents):
            if str(original) != ".":
                locations[str(original)] = str(installed)

    archive = {"install.py": source_bytes(root, "tools/install.py"), "START-HERE.md": QUICK_START.encode()}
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

"""Shared atomic staging, scenario seeding, cited notes, and CLI helpers for example vaults."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from html import escape
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any
from urllib.parse import quote


def ensure_repo_on_path() -> Path:
    """Insert repository root onto sys.path when an example script runs directly."""
    repo_root = Path(__file__).resolve().parents[1]
    repo_str = str(repo_root)
    if repo_str not in sys.path:
        sys.path.insert(0, repo_str)
    return repo_root


ensure_repo_on_path()

from second_brain.core import api as core  # noqa: E402


def markdown_link(label: str, path: str | Path, base: str | Path) -> str:
    """Render a relative Markdown link matching core.storage.markdown_link."""
    safe = re.sub(r"([\\\[\]*_`])", r"\\\1", escape(" ".join(label.splitlines()), quote=False))
    relative = Path(os.path.relpath(path, start=base)).as_posix()
    return f"[{safe}]({quote(relative)})"


def load_scenarios() -> list[dict[str, Any]]:
    """Load the synthetic three-direction scenarios table from examples/scenarios.json."""
    return list(json.loads(Path(__file__).with_name("scenarios.json").read_text(encoding="utf-8")))


def seed_scenarios_home(root: Path | str) -> Path:
    """Initialize a vault with the three synthetic scenarios and a Russian Home.md index."""
    resolved = core.initialize(root).resolve()
    home = [
        "# Три направления в одном хранилище",
        "",
        "Откройте запись или задайте вопрос о ней в новом чате.",
        "",
    ]
    for scenario in load_scenarios():
        direction = core.create(resolved, "direction", scenario["direction"], scenario["description"])
        direction_id = core.read_record(direction)["id"]
        home.extend([f"## [{scenario['direction']}]({quote(direction.relative_to(resolved).as_posix())})", ""])
        for record in scenario["records"]:
            path = core.create(
                resolved,
                record["type"],
                record["title"],
                record["body"],
                aliases=record["aliases"],
                direction=direction_id,
            )
            home.append(
                f"- [{record['title']}]({quote(path.relative_to(resolved).as_posix())}) — {record['question']}"
            )
        home.append("")
    home.extend(["[Как добавить своё направление](Start-Here.md)", ""])
    (resolved / "Home.md").write_text("\n".join(home), encoding="utf-8")
    return resolved


def seed_scenarios_indexed(root: Path) -> tuple[dict[str, str], dict[str, Path]]:
    """Seed the three synthetic scenarios with EN aliases and return (directions, records_by_alias)."""
    directions: dict[str, str] = {}
    records: dict[str, Path] = {}
    for key, scenario in zip(("it", "personal", "perfumery"), load_scenarios()):
        area = core.create(
            root,
            "direction",
            scenario["direction"],
            scenario["description"],
            aliases=[scenario["en"]["direction"]],
        )
        directions[key] = core.read_record(area)["id"]
        for item in scenario["records"]:
            aliases = item["aliases"] + item["en"]["aliases"]
            records[aliases[0]] = core.create(
                root,
                item["type"],
                item["title"],
                item["body"],
                aliases=aliases,
                direction=directions[key],
            )
    return directions, records


def create_cited_note(
    root: Path,
    title: str,
    body: str,
    *,
    direction: str | None = None,
    request_id: str | None = None,
    quote_text: str | None = None,
    include_quote: bool = True,
) -> tuple[Path, dict[str, Any]]:
    """Create a source note via core.api and return (path, source citation dict)."""
    note = core.create(root, "note", title, body, direction=direction, request_id=request_id)
    record = core.read_record(note)
    source: dict[str, Any] = {
        "path": note.relative_to(root).as_posix(),
        "line": record["body_start"],
    }
    if include_quote:
        source["quote"] = body if quote_text is None else quote_text
    return note, source


def create_cited_note_lines(
    root: Path,
    title: str,
    statements: Sequence[str],
    *,
    direction: str | None = None,
) -> list[dict[str, Any]]:
    """Create a multi-line source note via core.api and return per-line citations."""
    note = core.create(root, "note", title, "\n".join(statements), direction=direction)
    first = core.read_record(note)["body_start"]
    rel = note.relative_to(root).as_posix()
    return [{"path": rel, "line": first + idx, "quote": statement} for idx, statement in enumerate(statements)]


@contextmanager
def atomic_vault(
    destination: Path | str,
    *,
    exists_message: str = "Выберите новый каталог для учебного хранилища: {target}",
    busy_message: str | None = None,
) -> Iterator[tuple[Path, Path]]:
    """Stage a generated vault in a sibling TemporaryDirectory and atomically rename on exit."""
    target = Path(destination).expanduser().absolute()
    if target.exists() or target.is_symlink():
        raise FileExistsError(exists_message.format(target=target))
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as staging:
        staged_vault = Path(staging) / "vault"
        yield staged_vault, target
        if target.exists() or target.is_symlink():
            msg = str(target) if busy_message is None else busy_message.format(target=target)
            raise FileExistsError(msg)
        staged_vault.rename(target)


def run_vault_cli(
    description: str | None,
    handler: Callable[[argparse.Namespace], Any],
    *,
    configure: Callable[[argparse.ArgumentParser], None] | None = None,
    format_output: Callable[[Any], str] | None = None,
    destination_help: str | None = None,
    error_mode: str = "exit",
) -> None:
    """Parse standard destination CLI arguments, run the generator, and print formatted output."""
    parser = argparse.ArgumentParser(description=description)
    if destination_help is None:
        parser.add_argument("destination", type=Path)
    else:
        parser.add_argument("destination", type=Path, help=destination_help)
    if configure is not None:
        configure(parser)
    args = parser.parse_args()
    try:
        outcome = handler(args)
    except (ValueError, OSError) as error:
        if error_mode == "parser_error" and isinstance(error, FileExistsError):
            parser.error(str(error))
        parser.exit(1, str(error) + "\n")
    print(format_output(outcome) if format_output is not None else outcome)

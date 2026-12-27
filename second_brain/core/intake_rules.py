"""Shared reader and validation for the owner’s direction-specific intake rules."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Collection

from . import storage
from .originals import bytes_digest
from .receipts import VISIBILITY
from .types import Record


_RULE_FIELDS = ("direction", "project_fields", "direction_fields", "person_visibilities", "allow_zero_without_data")
_PROJECT_PERMISSIONS = (*storage.STATE_FIELDS, "event", "summary")
DEFAULT_PROJECT_FIELDS = ("event", "summary")
_DIRECTION_PERMISSIONS = ("event", "summary", "desk", "next_step")
DEFAULT_DIRECTION_FIELDS = ("event", "summary", "desk")
_DEFAULT_INSTRUCTIONS = ("Для однозначно названного проекта сохраняй подтверждённые общедоступные события. "
                         "Обновляй «Коротко», когда новый факт меняет положение проекта.")


def validate_permissions(values: object, allowed: Collection[str]) -> list[str]:
    if not isinstance(values, list) or not all(isinstance(v, str) and v in allowed for v in values):
        raise ValueError("В правиле указаны неизвестные поля проекта или области видимости.")
    return list(dict.fromkeys(values))


def project_permissions(values: object) -> list[str]:
    fields = validate_permissions(values, _PROJECT_PERMISSIONS)
    if "summary" in fields and "event" not in fields:
        raise ValueError("Для «Коротко по событиям проекта» (summary) включите «События проекта» (event).")
    return fields


def direction_permissions(values: object) -> list[str]:
    fields = validate_permissions(values, _DIRECTION_PERMISSIONS)
    if "summary" in fields and "event" not in fields:
        raise ValueError("Для «Коротко по событиям направления» (summary) включите «События направления» (event).")
    return fields


def validate_instructions(text: object) -> str:
    if not isinstance(text, str) or not text.strip() or "\0" in text:
        raise ValueError("Напишите, какие входящие относятся к направлению и как с ними поступать.")
    return text.strip()


def parse_rule_parts(data: bytes) -> tuple[dict[str, Any], bytes, dict[str, int]]:
    lines = data.splitlines(keepends=True)
    end = next((n for n in range(1, len(lines)) if lines[n].rstrip(b"\r\n") in (b"---", b"...")), None)
    if not lines or lines[0].rstrip(b"\r\n") != b"---" or end is None:
        raise ValueError("Проверьте YAML-шапку правила разбора.")
    fields: dict[str, Any] = {}
    numbers: dict[str, int] = {}
    for n, raw in enumerate(lines[1:end], 2):
        key, sep, value = raw.decode("utf-8").partition(":")
        if not sep or key not in _RULE_FIELDS:
            continue
        if key in fields:
            raise ValueError("Повтор поля в правиле разбора.")
        numbers[key] = n
        if key == "direction":
            fields[key] = storage.parse_scalar(value)
        elif key == "allow_zero_without_data":
            raw_val = storage.parse_scalar(value).casefold()
            if raw_val == "true":
                fields[key] = True
            elif raw_val == "false":
                fields[key] = False
            else:
                raise ValueError("Для allow_zero_without_data укажите true или false.")
        else:
            # A flow list, including an explicit empty list, defines each permission set.
            if not value.lstrip().startswith("["):
                raise ValueError("Запишите разрешения правила списком в квадратных скобках.")
            fields[key] = storage.parse_aliases(value)
    if not {"direction", "person_visibilities"} <= fields.keys():
        raise ValueError("В правиле нужны direction и person_visibilities.")
    fields.setdefault("project_fields", list(DEFAULT_PROJECT_FIELDS))
    fields["project_fields"] = project_permissions(fields["project_fields"])
    fields.setdefault("direction_fields", list(DEFAULT_DIRECTION_FIELDS))
    fields["direction_fields"] = direction_permissions(fields["direction_fields"])
    fields["person_visibilities"] = validate_permissions(fields["person_visibilities"], VISIBILITY)
    fields.setdefault("allow_zero_without_data", False)
    fields["instructions"] = validate_instructions(b"".join(lines[end + 1:]).decode("utf-8"))
    return fields, b"".join(lines[:end + 1]), numbers


class IntakeRules:
    """Read direction rules without importing Inbox writers into OKR."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).expanduser().resolve()

    def rule_path(self, direction: str) -> Path:
        # IDs in older vaults can contain punctuation unsafe in filenames.
        name = direction if re.fullmatch(r"[\w-]{1,90}", direction, re.ASCII) else "_" + bytes_digest(direction.encode())
        return storage.inside_vault(self.root, Path("Settings/Intake") / (name + ".md"))

    def direction(self, direction: str) -> Record:
        if not isinstance(direction, str) or not direction.strip() or direction.splitlines() != [direction] or "\0" in direction:
            raise ValueError("Укажите ID существующего направления.")
        record = storage.read_record(storage.find_record(self.root, direction))
        if record["type"] != "direction" or record["id"] != direction:
            raise ValueError("Укажите ID существующего направления.")
        return record

    def rule(self, record: Record) -> dict[str, Any]:
        direction = record["id"]
        path = self.rule_path(direction)
        row: dict[str, Any] = {"direction": direction, "title": record["title"], "aliases": record["aliases"],
               "instructions": "", "project_fields": [], "direction_fields": [], "person_visibilities": [],
               "allow_zero_without_data": False, "revision": None, "path": None}
        if path.exists():
            data = path.read_bytes()
            row["revision"] = bytes_digest(data)
            row["path"] = path.relative_to(self.root).as_posix()
            try:
                fields, _, _ = parse_rule_parts(data)
                if fields["direction"] != direction:
                    raise ValueError("ID в правиле не совпадает с направлением.")
                row.update(fields)
            except ValueError as error:
                row["error"] = str(error)
        else:
            row.update(
                instructions=_DEFAULT_INSTRUCTIONS,
                project_fields=list(DEFAULT_PROJECT_FIELDS),
                direction_fields=list(DEFAULT_DIRECTION_FIELDS),
            )
        return row

    def rules(self) -> list[dict[str, Any]]:
        rows = (self.rule(record) for record in storage.direction_headers(self.root))
        return sorted(rows, key=lambda row: (row["title"].casefold(), row["direction"]))

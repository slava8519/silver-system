"""Read current or historical project and direction cards with source locations."""

from __future__ import annotations

from pathlib import Path
import re

from ..core import state_store, storage
from ..core.types import Record, project_status_group
from ..project_records.api import redact_card
from . import project_updates


# Public API spelling and the corresponding user-editable YAML fields.
FIELDS = {"title": "title", "aliases": "aliases", "direction": "direction",
          "status": "status", "due": "due", "projectStart": "project_start", "nextStep": "next_step"}
PROJECT_STATE_KEYS: tuple[str, ...] = ("status", "projectStart", "due", "nextStep")


class CardReader:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).expanduser().resolve()
        if not self.root.is_dir() or not any((self.root / folder).is_dir() for folder in storage.KINDS.values()):
            raise ValueError("Укажите существующее хранилище. Для новой папки сначала выполните init.")

    def summary(self, path: Path, record: Record) -> dict[str, object]:
        relative = path.relative_to(self.root).as_posix()
        result: dict[str, object] = {"id": record["id"], "type": record["type"], "path": relative}
        fields = {name: field for name, field in FIELDS.items() if name != "projectStart" or record["type"] == "project"}
        result.update({name: record.get(field) for name, field in fields.items()})
        if record["type"] == "project":
            result["statusGroup"] = project_status_group(record.get("status"))
        result["fieldSources"] = {
            name: {"path": relative, "line": record["field_lines"][field]}
            for name, field in fields.items() if result[name] is not None and field in record["field_lines"]
        }
        return result

    def read_card(self, path: Path, expected_id: str | None = None, *, current: bool = False, line: int | None = None,
                revision: str | None = None, data: bytes | None = None) -> dict[str, object]:
        if data is None:
            record = storage.read_record(path, include_raw=True)
        else:
            record, _ = storage.parse_record(path, data)
            record["raw"] = data.decode("utf-8")
        if expected_id is not None and record["id"] != expected_id:
            raise storage.ConflictError("По этому пути теперь другая запись. Обновите карточку.")
        state_store.apply_revision(self.root, record)
        result = self.summary(path, record)
        result["revision"] = record["revision"]
        if record["type"] in ("project", "direction"):
            if (not current and type(line) is int and line > 0 and isinstance(revision, str) and revision != record["revision"]
                    and re.fullmatch("[0-9a-f]{64}", revision)):
                from ..core.archive_reader import ARCHIVE_TYPES, revision_line
                target = revision_line(self.root, path, record, revision, line)
                if target:
                    _, owner, number = target
                    if owner["type"] in ARCHIVE_TYPES:
                        return {**redact_card(self.root, owner), "type": "markdown", "resolvedLine": number}
                    result["resolvedLine"] = number
            try:
                updates = project_updates.read_record_updates(self.root, path, record, limit=3, include_archived=not current)
            except (OSError, ValueError) as error:
                # The card and its revision remain readable even if its history needs repair.
                updates = {"brief": None, "desk": [], "deskTotal": 0, "events": [], "total": 0, "warnings": [str(error)]}
            result["projectUpdates"] = {
                key: updates[key]
                for key in ("brief", "desk", "deskTotal", "events", "total", "warnings", "archives")
                if key in updates
            }
            if current:
                return result
            entries, hidden = project_updates.projection(record, root=self.root)
            if entries or hidden:
                covered = set(hidden)
                for entry in entries:
                    covered.update(range(entry["line"], entry.get("end", entry["line"]) + 1))
                lines = enumerate(record["body"].splitlines(keepends=True), record["body_start"])
                result["displayBody"] = "".join(line for number, line in lines if number not in covered)
        view = redact_card(self.root, record)
        if view.get("restricted"):
            result["restricted"] = True
        result.update(body=view["body"], body_start=record["body_start"], raw=view["raw"])
        return result

    def get_record(self, record_id: str, *, current: bool = False, line: int | None = None,
                   revision: str | None = None, catalog: storage.HeaderCatalog | None = None) -> dict[str, object]:
        if not isinstance(record_id, str) or not record_id:
            raise ValueError("Укажите ID записи.")
        return self.read_card(storage.find_record(self.root, record_id, catalog=catalog), record_id, current=current,
                            line=line, revision=revision)

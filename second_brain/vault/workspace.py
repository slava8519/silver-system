"""Administration of an existing vault through the shared Markdown storage operations."""

import os
from pathlib import Path
import re
import unicodedata

from ..core import state_store, storage


# Public API spelling and the corresponding user-editable YAML fields.
FIELDS = {"title": "title", "aliases": "aliases", "direction": "direction",
          "status": "status", "due": "due", "projectStart": "project_start", "nextStep": "next_step"}
_LINKED_KINDS = {"People": ("person",), "Plans": ("plan",), "Reports": ("report_issue", "weekly_review")}


class Workspace:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        if not self.root.is_dir() or not any((self.root / folder).is_dir() for folder in storage.KINDS.values()):
            raise ValueError("Укажите существующее хранилище. Для новой папки сначала выполните init.")

    def summary(self, path, record):
        relative = path.relative_to(self.root).as_posix()
        result = {"id": record["id"], "type": record["type"], "path": relative}
        fields = {name: field for name, field in FIELDS.items() if name != "projectStart" or record["type"] == "project"}
        result.update({name: record.get(field) for name, field in fields.items()})
        result["fieldSources"] = {
            name: {"path": relative, "line": record["field_lines"][field]}
            for name, field in fields.items() if result[name] is not None and field in record["field_lines"]
        }
        return result

    def context(self, *, directions=False):
        context = {"name": self.root.name}
        if directions:
            context["directions"] = [{"id": r["id"], "title": r["title"]} for r in storage.direction_headers(self.root)]
        return context

    def overview(self):
        from .check_records import card_headers
        records = []
        folders = {}
        people_count = 0
        for current, directories, filenames in os.walk(self.root):
            parent = Path(current)
            directories[:] = [name for name in directories
                              if not name.startswith(".") and not (parent / name).is_symlink()]
            for name in directories:
                folder = parent / name
                folders[folder] = {"path": folder.relative_to(self.root).as_posix(), "count": 0, "files": 0}
            if parent in folders:
                paths = (parent / name for name in filenames if not name.startswith("."))
                folders[parent]["files"] = sum(not path.is_symlink() and path.is_file() for path in paths)
        headers = list(card_headers(self.root))
        for path, _ in headers:
            if path.parent in folders and not path.name.startswith("."):
                folders[path.parent]["count"] += 1
        # The three general record types share one lookup namespace.
        lookup_kinds = set(storage.KINDS) | {"person", "team", "task", "plan"}
        lookups = ((path, record) for path, record in headers if record["type"] in lookup_kinds)
        unique, conflicts = storage.partition_records(
            lookups, lambda record: ("record" if record["type"] in storage.KINDS else record["type"], record["id"]))
        for path, record in unique:
            kind = record["type"]
            if kind in storage.KINDS:
                records.append(self.summary(path, record))
            if kind == "person":
                people_count += 1
        # The top-down walk inserted each parent before its descendants.
        for path in reversed(folders):
            if path.parent in folders:
                folders[path.parent]["files"] += folders[path]["files"]
                folders[path.parent]["count"] += folders[path]["count"]
        rows = sorted(folders.values(), key=lambda row: row["path"])
        result = {"name": self.root.name, "records": records, "folders": rows, "peopleCount": people_count}
        if conflicts:
            result["warnings"] = [storage.duplicate_message([path.relative_to(self.root) for path in paths])
                                  for paths in list(conflicts.values())[:3]]
            result["warningTotal"] = len(conflicts)
        return result

    def _detail(self, path, expected_id=None, *, current=False, line=None, revision=None, data=None):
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
                        return {**owner, "type": "markdown", "resolvedLine": number}
                    result["resolvedLine"] = number
            from ..projects import project_updates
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
        result.update({key: record[key] for key in ("body", "body_start", "raw")})
        return result

    def get_record(self, record_id, *, current=False, line=None, revision=None):
        if not isinstance(record_id, str) or not record_id:
            raise ValueError("Укажите ID записи.")
        return self._detail(storage.find_record(self.root, record_id), record_id, current=current,
                            line=line, revision=revision)

    def linked_record(self, relative, *, short=False, current=False):
        """Open a card or ordinary Markdown note reached from a link in a reading view."""
        parts = relative.split("/") if isinstance(relative, str) else []
        name_only = len(parts) == 1 and short
        archive = len(parts) == 4 and parts[:2] in (["Archive", "ProjectHistory"], ["Archive", "DirectionHistory"])
        path_allowed = len(parts) >= 2 and (parts[0] in storage.KINDS.values() or parts[0] in ("Plans", "Reports"))
        if (not (name_only or path_allowed or archive)
                or not parts[-1].lower().endswith(".md")
                or any(not part or part.startswith(".") or "\\" in part or ":" in part
                       or any(ord(char) < 32 for char in part) for part in parts)):
            raise ValueError("Укажите путь к Markdown в папке карточек.")
        path = None if name_only else storage.inside_vault(self.root, Path(*parts))
        if archive:
            from ..core.archive_reader import read_path
            return {**read_path(self.root, path), "type": "markdown"}
        if short and (path is None or not path.exists()):
            # Obsidian's short filenames may refer to another folder. Never guess
            # between two notes of the same name.
            def name_key(name):
                return unicodedata.normalize("NFC", name).casefold()
            name = name_key(parts[-1])
            matches = [p for p in storage.iter_markdown_paths(self.root)
                       if name_key(p.name) == name and not any(part.startswith(".") for part in p.relative_to(self.root).parts)]
            for folder, kinds in _LINKED_KINDS.items():
                matches.extend(p for p in storage.iter_markdown_paths(self.root, folders=(folder,))
                               if name_key(p.name) == name and not any(part.startswith(".") for part in p.relative_to(self.root).parts)
                               and storage.header_matches(storage.read_header(p), b"type:", kinds))
            if len(matches) > 1:
                raise ValueError("Найдено несколько файлов с таким именем. Уточните путь в ссылке.")
            if matches:
                path = matches[0]
        if path is None or not path.is_file():
            raise FileNotFoundError(relative)
        kinds = _LINKED_KINDS.get(path.relative_to(self.root).parts[0])
        if kinds:
            # The destination screen handles its own permissions, revision and presentation.
            try:
                record, _ = storage.parse_record(path, storage.read_header(path), kinds=kinds)
            except storage.UnmanagedMarkdown:
                raise FileNotFoundError(relative) from None
            return {"type": record["type"], "id": record["id"]}
        try:
            return self._detail(path, current=current)
        except storage.UnmanagedMarkdown:
            raw = path.read_text(encoding="utf-8")
            lines = raw.splitlines(keepends=True)
            start = 0
            if lines and lines[0].rstrip("\r\n") == "---":
                start = next((i + 1 for i, line in enumerate(lines[1:], 1) if line.rstrip("\r\n") in ("---", "...")), 0)
            return {"type": "markdown", "title": path.stem, "path": path.relative_to(self.root).as_posix(),
                    "raw": raw, "body": "".join(lines[start:])}

    def create_record(self, data):
        if data.keys() - (FIELDS.keys() | {"type", "body", "requestId"}):
            raise ValueError("В запросе создания есть неподдерживаемые поля.")
        path = storage.create(self.root, data.get("type"), data.get("title"), data.get("body", ""),
                              aliases=data.get("aliases"), direction=data.get("direction"),
                              status=data.get("status"), due=data.get("due"), project_start=data.get("projectStart"),
                              next_step=data.get("nextStep"), request_id=data.get("requestId"))
        return self._detail(path)

    def edit_record(self, data):
        if data.keys() - (FIELDS.keys() | {"id", "revision", "body"}):
            raise ValueError("В запросе изменения есть неподдерживаемые поля.")
        record_id = data.get("id")
        revision = data.get("revision")
        if not isinstance(record_id, str) or not record_id or not isinstance(revision, str) or not revision:
            raise ValueError("Для сохранения нужны ID и прочитанная версия записи.")
        changes = {field: data[name] for name, field in FIELDS.items() if name in data}
        if "body" in data:
            changes["body"] = data["body"]
        with storage.write_lock(self.root):
            path = storage.find_record(self.root, record_id)
            raw = path.read_bytes()
            current, _ = storage.parse_record(path, raw)
            state_store.apply_revision(self.root, current)
            if current["id"] != record_id or current["revision"] != revision:
                raise storage.ConflictError(f"Файл изменился. Перечитайте запись: {path}")
            path, content = storage.edit(
                self.root, record_id, current["md_revision"], changes, preserve_newlines=True, with_content=True
            )
        return self._detail(path, record_id, data=content)

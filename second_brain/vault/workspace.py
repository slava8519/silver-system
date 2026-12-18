"""Administration of an existing vault through the shared Markdown storage operations."""

from __future__ import annotations

from typing import Mapping, TypedDict, cast
import os
from pathlib import Path
import unicodedata

from ..core import state_store, storage
from ..core.api import NOTE_MARKERS, prose_lines
from ..project_records.api import checked_body, redact_card
from ..projects.card_api import CardReader, FIELDS as FIELDS
from .environments import add_environment_context


class FolderSummary(TypedDict):
    path: str
    count: int
    files: int


class Overview(TypedDict, total=False):
    name: str
    records: list[dict[str, object]]
    folders: list[FolderSummary]
    peopleCount: int
    warnings: list[str]
    warningTotal: int


class CardInput(TypedDict, total=False):
    type: str
    title: str
    body: str
    id: str
    revision: str
    aliases: list[str]
    direction: str
    status: str
    due: str
    projectStart: str
    nextStep: str
    requestId: str


_LINKED_KINDS = {"People": ("person",), "Plans": ("plan",), "Reports": ("report_issue", "weekly_review")}


def _append_paragraph(body: str, header: bytes, text: str) -> tuple[str, int]:
    """Return the unchanged prefix plus one visible paragraph, and its zero-based body line."""
    if not text.strip() or text.splitlines() != [text] or text.startswith(("    ", "\t")):
        raise ValueError("Для добавления нужен непустой абзац обычного текста в одну строку.")
    newline = storage.markdown_newline(body, header)
    prefix = body
    if body and not body.endswith(("\r", "\n")):
        prefix += newline
    lines = prefix.splitlines()
    if lines and lines[-1].strip():
        # A final lone CR in a mixed file would absorb a new LF into CRLF.
        prefix += "\r\n" if prefix.endswith("\r") and newline == "\n" else newline
        lines.append("")
    # Look for the exact line in prose, including the candidate. A matching
    # example inside a code block or hidden comment is not a previous edit.
    lines.append(text)
    for index, visible in prose_lines(lines):
        if visible == text == lines[index]:
            if index < len(lines) - 1:
                return body, index
            return prefix + text + newline, index
    raise ValueError("Абзац скрыт кодом или комментарием. Проверьте разметку заметки.")


class Workspace(CardReader):
    def record_view(
        self, record_id: str = "", *, path: str | None = None, short: bool = False, current: bool = False,
        line: int | None = None, revision: str | None = None,
    ) -> dict[str, object]:
        """Expand environment links for the selected card without enlarging the global catalogue."""
        catalog = storage.HeaderCatalog()
        if path is not None:
            card = self.linked_record(path, short=short, current=current)
        else:
            card = self.get_record(record_id, current=current, line=line, revision=revision, catalog=catalog)
        add_environment_context(self.root, card, catalog)
        return card

    def context(self, *, directions: bool = False) -> dict[str, object]:
        context: dict[str, object] = {"name": self.root.name}
        if directions:
            context["directions"] = [{"id": r["id"], "title": r["title"]} for r in storage.direction_headers(self.root)]
        return context

    def overview(self) -> Overview:
        from .check_records import card_headers
        records = []
        folders: dict[Path, FolderSummary] = {}
        people_count = 0
        for current, directories, filenames in os.walk(self.root):
            parent = Path(current)
            directories[:] = [name for name in directories
                              if not name.startswith(".") and not (parent / name).is_symlink()
                              and not storage.is_personalization_path((parent / name).relative_to(self.root))]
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
        result: Overview = {"name": self.root.name, "records": records, "folders": rows, "peopleCount": people_count}
        if conflicts:
            result["warnings"] = [storage.duplicate_message([path.relative_to(self.root) for path in paths])
                                  for paths in list(conflicts.values())[:3]]
            result["warningTotal"] = len(conflicts)
        return result

    def linked_record(self, relative: str, *, short: bool = False, current: bool = False) -> dict[str, object]:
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
        if archive and path is not None:
            from ..core.archive_reader import read_path
            return {**redact_card(self.root, read_path(self.root, path)), "type": "markdown"}
        if short and (path is None or not path.exists()):
            # Obsidian's short filenames may refer to another folder. Never guess
            # between two notes of the same name.
            def name_key(name: str) -> str:
                return unicodedata.normalize("NFC", name).casefold()
            name = name_key(parts[-1])
            matches = [p for p in storage.iter_markdown_paths(self.root)
                       if name_key(p.name) == name and not any(part.startswith(".") for part in p.relative_to(self.root).parts)]
            for folder, linked_kinds in _LINKED_KINDS.items():
                matches.extend(p for p in storage.iter_markdown_paths(self.root, folders=(folder,))
                               if name_key(p.name) == name and not any(part.startswith(".") for part in p.relative_to(self.root).parts)
                               and storage.header_matches(storage.read_header(p), b"type:", linked_kinds))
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
            return self.read_card(path, current=current)
        except storage.UnmanagedMarkdown:
            raw = path.read_text(encoding="utf-8")
            lines = raw.splitlines(keepends=True)
            start = 0
            if lines and lines[0].rstrip("\r\n") == "---":
                start = next((i + 1 for i, line in enumerate(lines[1:], 1) if line.rstrip("\r\n") in ("---", "...")), 0)
            return {"type": "markdown", "title": path.stem, "path": path.relative_to(self.root).as_posix(),
                    "raw": raw, "body": "".join(lines[start:])}

    def create_record(self, data: Mapping[str, object]) -> dict[str, object]:
        if data.keys() - (FIELDS.keys() | {"type", "body", "requestId"}):
            raise ValueError("В запросе создания есть неподдерживаемые поля.")
        # Storage validates values, including aliases and nulls, before publishing.
        fields = cast(CardInput, data)
        path = storage.create(self.root, fields.get("type", ""), fields.get("title", ""), fields.get("body", ""),
                              aliases=fields.get("aliases"), direction=fields.get("direction"),
                              status=fields.get("status"), due=fields.get("due"), project_start=fields.get("projectStart"),
                              next_step=fields.get("nextStep"), request_id=fields.get("requestId"))
        return self.read_card(path)

    def edit_record(self, data: Mapping[str, object], *, append: str | None = None) -> dict[str, object]:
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
            current, header = storage.parse_record(path, raw)
            state_store.apply_revision(self.root, current)
            if current["id"] != record_id or current["revision"] != revision:
                raise storage.ConflictError(f"Файл изменился. Перечитайте запись: {path}")
            if append is not None:
                if changes:
                    raise ValueError("Добавляйте абзац отдельно от изменения полей.")
                if (current["type"] != "note" or path.relative_to(self.root).parts[0] != "Notes"
                        or set(NOTE_MARKERS).intersection(current["aliases"])):
                    raise ValueError("Добавить абзац можно только в обычную заметку.")
                changes["body"], offset = _append_paragraph(current["body"], header, append)
            if "body" in changes:
                changes["body"] = checked_body(self.root, current, changes["body"])
            edited = storage.edit(
                self.root, record_id, current["md_revision"], changes, preserve_newlines=append is None, with_content=True
            )
        assert isinstance(edited, tuple)
        result = self.read_card(edited[0], record_id, data=edited[1])
        if append is not None:
            result.update(changed=edited[1] != raw, line=current["body_start"] + offset)
        return result

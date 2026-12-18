"""Resolve durable, line-level citations and verify project entry sources."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping, Optional
import re

from ..core import archive_reader, evidence, storage
from ..core import project_layout
from ..core.types import Citation
from ..inbox import api as inbox
from ..people import api as people
from ..project_records.api import redact_card
from ..core.citations import line_ref, source_link, state_sources, open_card_citation, source_fragment
from ..core.markdown_sections import quote_is_visible
from ..core.source_lines import visible_body_lines


SourceKey = tuple[str, str, str, int, Optional[str], Optional[str]]


class ProjectEntrySources:
    """Check the underlying sources of a generated project summary or event."""

    def __init__(self, root: Path, *, require_originals: bool = False) -> None:
        self.root = root
        self.require_originals = require_originals
        self.records: dict[Path, Any] = {}
        self.checked: dict[SourceKey, bool] = {}
        self.checking: set[SourceKey] = set()
        self.visible_notes: dict[Path, dict[int, str]] = {}
        self.rows: dict[str, dict[int, dict[str, Any]]] = {}
        self.warnings: set[str] = set()

    def _available(self, source: Mapping[str, Any]) -> bool:
        # An immutable Inbox original has its own verification and availability
        # indicator. Markdown origins can additionally move into comments or examples.
        if evidence.is_original_path(source["path"]):
            if not self.require_originals:
                return True
            try:
                evidence.verify_source_line(self.root, source, records=self.records, allow_originals=True)
                if source["path"].endswith(".md"):
                    lines = evidence.original_lines(self.root, source["path"], cache=self.records)
                    return quote_is_visible(lines, source["line"], source["quote"])
                return True
            except (ValueError, OSError):
                return False
        section = source.get("section")
        plan = source.get("archivePlan")
        if (section is not None and not isinstance(section, str)) or (plan is not None and not isinstance(plan, str)):
            return False
        key = (source["id"], source["ref"], source["quote"], source["line"], section, plan)
        if key in self.checked:
            return self.checked[key]
        if key in self.checking:
            return False
        self.checking.add(key)
        try:
            resolved = evidence.resolve_source(self.root, source, records=self.records, allow_originals=True, bind_section=True)
            path = storage.inside_vault(self.root, resolved["path"])
            if path not in self.records:
                self.records[path] = (archive_reader.read_path(self.root, path)
                                      if archive_reader.archive_path(Path(resolved["path"]))
                                      else storage.read_record(path, include_raw=True))
            origin = self.records[path]
            if origin["type"] == "note":
                if path not in self.visible_notes:
                    self.visible_notes[path] = dict(visible_body_lines(origin, root=self.root))
                available = source["quote"] in self.visible_notes[path].get(resolved["line"], "")
            else:
                available = self.accepts_line(origin, resolved["line"])
            if available and resolved.get("sectionState") == "legacy":
                self.warnings.add(f"«{origin['title']}» — строка совпала, исходный раздел в прежней ссылке не записан.")
        except (ValueError, OSError):
            available = False
        finally:
            self.checking.remove(key)
        if available or not self.checking:
            self.checked[key] = available
        return available

    def accepts(self, entry: Mapping[str, Any], title: str) -> bool:
        if entry.get("author") == "system" and entry.get("provenance", {}).get("operation") == "promote_to_project":
            return True
        if entry["manual"] or any(self._available(src) for src in entry["sources"]):
            return True
        self.warnings.add(f"«{title}» — основание автоматической записи требует сверки.")
        return False

    def accepts_line(self, record: Mapping[str, Any], number: int) -> bool:
        key = record["id"]
        if key not in self.rows:
            rows = {}
            if (record.get("type") in ("project", "direction")
                    or project_layout.ENTRY_MARKER in record["body"]
                    or project_layout.COMPACT_ENTRY_MARKER in record["body"]):
                for entry in project_layout.projection(record, root=self.root)[0]:
                    if not entry["manual"]:
                        for n in range(entry["line"], entry["end"] + 1):
                            rows[n] = entry
            self.rows[key] = rows
        matched = self.rows[key].get(number)
        return not matched or self.accepts(matched, record["title"])


class WorkspaceQuery:
    """Resolve durable, line-level citations in a vault, optionally limited to named direction IDs."""

    def __init__(self, root: Path | str, direction_ids: Iterable[str] | None = None, *, include_people: bool = True) -> None:
        self.root = Path(root).expanduser().resolve()
        if not self.root.is_dir():
            raise FileNotFoundError(f"Хранилище не найдено: {self.root}")
        self.direction_ids = None if direction_ids is None else frozenset(direction_ids)
        self.include_people = include_people

    def _fact_record(self, fact: Mapping[str, Any]) -> dict[str, Any]:
        kind = {"role": "роль role", "fact": "факт fact", "observation": "наблюдение observation"}
        return {"id": f"person:{fact['personId']}:{fact['id']}", "title": fact["personName"],
                "aliases": fact.get("aliases", []), "direction": fact["direction"], "type": "person-fact",
                "body": fact["text"], "body_start": fact["cardLine"], "search_kind": kind[fact["kind"]],
                "evidence": {"personId": fact["personId"], "factId": fact["id"]}}

    def _verify_person_source(self, source: Citation, cards: dict[str, dict[str, dict[str, Any]]],
                              originals: dict[str, Any]) -> None:
        ref = source["evidence"]
        person = ref["personId"]
        if person not in cards:
            cards[person] = {fact["id"]: fact for fact in people.People(self.root).detail(person)["facts"]}
        fact = cards[person].get(ref["factId"])
        if not fact:
            raise storage.ConflictError("Карточка человека изменилась. Повторите вопрос.")
        try:
            inbox.Inbox(self.root).read_fact_quote(fact, originals=originals)
            ref["available"] = True
        except (OSError, ValueError):
            ref.update(available=False, quote=fact["quote"], line=fact["line"])

    def open_citation(self, data: Mapping[str, Any]) -> tuple[Mapping[str, Any], Citation]:
        record_id, number, ref = data.get("id"), data.get("line"), data.get("ref")
        plan = data.get("archivePlan")
        section = data.get("section")
        if (not isinstance(record_id, str) or not record_id or type(number) is not int or number < 1
                or not isinstance(ref, str) or not re.fullmatch("[0-9a-f]{64}", ref)
                or plan is not None and (not isinstance(plan, str) or not re.fullmatch("[0-9a-f]{64}", plan))
                or section is not None and (not isinstance(section, str) or not re.fullmatch(r"[0-9a-f]{64}(?:\.[0-9a-f]{64})?", section))):
            raise ValueError("Ссылка на строку источника неполна.")
        if self.include_people and record_id.startswith("person:"):
            for fact in people.People(self.root).shared_facts(direction_ids=tuple(self.direction_ids) if self.direction_ids is not None else None, skipped=lambda path: None):
                record = self._fact_record(fact)
                if record["id"] == record_id:
                    if line_ref(fact["text"]) != ref:
                        raise storage.ConflictError("Формулировка изменилась. Задайте вопрос ещё раз.")
                    source = source_fragment(self.root, self.root / fact["path"], record, fact["cardLine"])
                    self._verify_person_source(source, {fact["personId"]: {fact["id"]: fact}}, {})
                    return record, source
            raise FileNotFoundError("Подтверждённый общий факт не найден.")
        card, source = open_card_citation(self.root, data, direction_ids=self.direction_ids)
        visible = redact_card(self.root, card)
        if visible.get("restricted"):
            # A public link also returns nearby text and the web view uses the full card.
            first = card["body_start"]
            hidden = {n for n, (before, after) in enumerate(
                zip(card["body"].splitlines(), visible["body"].splitlines()), first
            ) if before != after}
            if source["start"] in hidden:
                raise storage.ConflictError("Основание записи недоступно.")
            source["lines"] = [row for row in source["lines"] if row["n"] not in hidden]
        return visible, source

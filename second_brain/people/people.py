"""Canonical person cards with scoped, sourced facts in ordinary Markdown."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence, cast
from urllib.parse import quote

from ..catalog import api as catalog
from ..core import entry_matcher, link_sections, state_store, storage
from ..core.markdown_sections import fenced_lines as fenced_lines
from .people_facts import (
    FACT_FIELDS as FACT_FIELDS,
    FACT_KINDS as FACT_KINDS,
    FACT_MARKER as FACT_MARKER,
    PERSONAL_HEADING as PERSONAL_HEADING,
    SHARED_HEADING as SHARED_HEADING,
    VERSION_MARKER as VERSION_MARKER,
    fact_id as fact_id,
    format_clean_fact_block as format_clean_fact_block,
    format_marker as format_marker,
    insert_fact_into_section as insert_fact_into_section,
    is_single_line as is_single_line,
    load_state_facts as load_state_facts,
    parse_facts as parse_facts,
    parse_markup as parse_markup,
    selected_id as selected_id,
)
from ..core.text_utils import normalize
from ..core.types import Record


MANAGER_HEADING = "## Руководитель"
PLACEMENTS = ("root", "directory")
PERSON_EDIT_FIELDS = ("role", "focus", "contacts", "manager", "status", "aliases", "external_id", "name")
DIRECTORY_FOLDER = "People/Directory"
_SHARED_PROFILE_HEADER_KEYS = ("title", "aliases", "role", "focus", "contacts", "status")


def person_placement(root: Path | str, path: Path | str) -> str:
    """Return 'directory' for People/Directory/*.md and 'root' otherwise."""
    rel = Path(path).resolve().relative_to(Path(root).resolve()).parts
    if len(rel) >= 3 and rel[0] == "People" and rel[1] == "Directory":
        return "directory"
    return "root"


def contacts_text(contacts: Any) -> str:
    """Flatten a string/list/dict contacts value into searchable text."""
    if contacts is None:
        return ""
    if isinstance(contacts, str):
        return contacts
    if isinstance(contacts, list):
        return " ".join(str(item) for item in contacts if isinstance(item, str))
    if isinstance(contacts, dict):
        return " ".join(f"{k} {v}" for k, v in contacts.items() if isinstance(v, str))
    return ""


def read_person_manager(
    root: Path | str | None,
    path: Path | str | None,
    record: Mapping[str, Any],
) -> tuple[str | None, int | None, str | None]:
    """Read optional explicit manager from `## Руководитель` + Settings/State/people/<id>.json."""
    lines = record["body"].splitlines()
    state_items: list[dict[str, Any]] | None = None
    if root is not None and record.get("id"):
        present, raw = state_store.get_domain(Path(root), "person", record["id"], "manager")
        if present and isinstance(raw, dict) and raw.get("id"):
            state_items = [raw]
    if root is not None and path is not None:
        rows, window = link_sections.read_clean_bullet_links(
            Path(root),
            Path(path),
            lines,
            MANAGER_HEADING,
            allowed_kinds=("person",),
            target_prefixes=("People/",),
            state_items=state_items,
            location=f'карточке человека «{record["title"]}»',
            allow_plain=True,
        )
        if window is not None:
            if len(rows) > 1:
                raise storage.ConflictError("У человека можно указать только одного прямого руководителя в разделе «## Руководитель».")
            if rows:
                mgr_id, (idx, norm_rel) = next(iter(rows.items()))
                return mgr_id, idx, norm_rel
            return None, None, None
    if state_items:
        entry = state_items[0]
        return entry["id"], -1, entry.get("path")
    return None, None, None


class People:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()
        self.directory = storage.inside_vault(self.root, "People")

    def paths(self, identifiers: set[str] | None = None) -> Iterator[Path]:
        """Enumerate possible cards without reading any body or following a symlink."""
        for path, _ in catalog.people_files(self.root):
            if identifiers is not None and not storage.header_matches(storage.read_header(path), b"id:", identifiers):
                continue
            yield path

    def cards(
        self,
        paths: Iterable[Path] | None = None,
        *,
        warnings: list[str] | None = None,
        skipped: Callable[[Path], Any] | None = None,
    ) -> Iterator[tuple[Path, bytes, Record]]:
        seen: set[str] = set()
        for path in self.paths() if paths is None else paths:
            data = path.read_bytes()
            try:
                record, _ = storage.parse_record(path, data, kinds={"person"})
                if not all(is_single_line(value) for value in [record["id"], record["title"], *record["aliases"]]):
                    raise ValueError("Проверьте ID, название и имена карточки человека.")
            except storage.UnmanagedMarkdown:
                continue
            except ValueError as error:
                if skipped is not None:
                    skipped(path)
                    continue
                if warnings is None or not isinstance(error, storage.UnsupportedSchema):
                    raise
                if not warnings:
                    warnings.append(str(error))
                continue
            if record["id"] in seen:
                raise ValueError("Один ID человека найден в нескольких карточках.")
            seen.add(record["id"])
            state_store.apply_revision(self.root, record)
            yield path, data, record

    def locate(self, person_id: Any) -> tuple[Path, bytes, Record]:
        if not is_single_line(person_id):
            raise ValueError("Укажите ID человека.")
        found = [entry for entry in self.cards(self.paths({str(person_id)})) if entry[2]["id"] == person_id]
        if not found:
            raise FileNotFoundError("Карточка человека не найдена.")
        return found[0]

    def card_paths(self) -> Iterator[Path]:
        """Yield canonical person files for vault folder counts."""
        for path, _, _ in self.cards():
            yield path

    def summary(self, path: Path, record: Mapping[str, Any]) -> dict[str, Any]:
        rel = path.relative_to(self.root).as_posix()
        row: dict[str, Any] = {"id": record["id"], "name": record["title"], "path": rel}
        if record.get("type") == "team":
            return row
        row["placement"] = person_placement(self.root, path)
        row["status"] = storage.validate_person_status(record.get("status")) or "active"
        if record.get("role"):
            row["role"] = record["role"]
        if record.get("focus"):
            row["focus"] = record["focus"]
        if record.get("contacts") is not None:
            row["contacts"] = record["contacts"]
        if record.get("external_id"):
            row["externalId"] = record["external_id"]
        return row

    def candidates(
        self,
        match: str = "",
        limit: int = 10,
        *,
        direction_id: str | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        # Identity checks before a write require a complete set of candidates.
        items = self.candidate_page(match, limit, direction_id=direction_id, offset=offset, strict=True)["items"]
        return cast("list[dict[str, Any]]", items)

    def candidate_page(
        self,
        match: str = "",
        limit: int = 10,
        *,
        direction_id: str | None = None,
        offset: int = 0,
        strict: bool = False,
        placement: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(match, str) or type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
            raise ValueError("Проверьте строку поиска, размер и начало страницы людей.")
        if placement is not None and placement not in (*PLACEMENTS, "all"):
            raise ValueError("Укажите placement: root, directory или all.")
        if status is not None and status not in (*storage.PERSON_STATUSES, "all"):
            raise ValueError("Укажите status: active, inactive или all.")
        if direction_id is not None:
            storage.check_direction(self.root, "note", direction_id)
        term = normalize(match.strip())
        entries: list[dict[str, Any]] = []
        warnings: list[str] = []
        for path, _, record in self.cards(warnings=None if strict else warnings):
            card_placement = person_placement(self.root, path)
            if placement and placement != "all" and card_placement != placement:
                continue
            card_status = record.get("status") or "active"
            if status and status != "all" and card_status != status:
                continue
            searchable = [
                record["title"], *record["aliases"], record.get("role") or "",
                record.get("focus") or "", contacts_text(record.get("contacts")),
            ]
            if term and not any(term in normalize(text) for text in searchable if text):
                continue
            if direction_id is not None and not any(
                f["visibility"] == "shared" and f["direction"] == direction_id
                for f in parse_facts(record, root=self.root).values()
            ):
                continue
            entries.append(self.summary(path, record))
        entries.sort(key=lambda entry: (entry["name"].casefold(), entry["id"]))
        return {
            "items": entries[offset:offset + limit],
            "total": len(entries),
            "truncated": offset + limit < len(entries),
            **({"warning": warnings[0]} if warnings else {}),
        }

    def _manager_info(self, path: Path, record: Record) -> dict[str, Any] | None:
        mgr_id, mgr_idx, _ = read_person_manager(self.root, path, record)
        if not mgr_id:
            return None
        line_no = (record["body_start"] + mgr_idx) if mgr_idx is not None and mgr_idx >= 0 else None
        try:
            m_path, _, m_record = self.locate(mgr_id)
            info = self.summary(m_path, m_record)
            if line_no is not None:
                info["line"] = line_no
            return info
        except FileNotFoundError:
            return {"id": mgr_id, "name": None, "path": None, "missing": True, **({"line": line_no} if line_no is not None else {})}

    @staticmethod
    def shared_summary(facts: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Bounded excerpts in display order. Never summarize personal facts or obsolete versions."""
        excerpts: list[dict[str, Any]] = []
        for fact in facts:
            if fact["visibility"] != "shared":
                continue
            text = fact["text"]
            excerpts.append({"factId": fact["id"], "direction": fact["direction"], "kind": fact["kind"],
                             "text": text if len(text) <= 120 else text[:119].rstrip() + "…"})
            if len(excerpts) == 3:
                break
        return excerpts

    def _detail(self, path: Path, record: Record, personal: bool) -> dict[str, Any]:
        facts = [f for f in parse_facts(record, root=self.root).values()
                 if f["visibility"] == "shared" or personal is True]
        return {
            **self.summary(path, record),
            "aliases": record["aliases"],
            "manager": self._manager_info(path, record),
            "revision": record["revision"],
            "facts": facts,
            "sharedSummary": self.shared_summary(facts),
        }

    def detail(self, person_id: str, personal: bool = False) -> dict[str, Any]:
        path, _, record = self.locate(person_id)
        return self._detail(path, record, personal)

    def shared_profile_lines(self, path: Path, data: bytes, record: Mapping[str, Any]) -> dict[int, str]:
        """Return confirmed shared header & explicit manager link lines (never ## Личные наблюдения)."""
        raw_lines = data.decode("utf-8").splitlines()
        allowed: dict[int, str] = {}
        field_lines = record.get("field_lines") or {}
        for key in _SHARED_PROFILE_HEADER_KEYS:
            line_no = field_lines.get(key)
            if line_no and 1 <= line_no <= len(raw_lines):
                if key == "aliases" and not record.get("aliases"):
                    continue
                if key in ("role", "focus", "contacts") and record.get(key) is None:
                    continue
                if key == "status" and not record.get("status"):
                    continue
                allowed[line_no] = raw_lines[line_no - 1].rstrip()
        mgr_id, mgr_idx, _ = read_person_manager(self.root, path, record)
        if mgr_id and mgr_idx is not None and mgr_idx >= 0:
            line_no = int(record["body_start"]) + mgr_idx
            try:
                m_path, _, m_rec = self.locate(mgr_id)
                allowed[line_no] = storage.markdown_link(m_rec["title"], m_path, path.parent)
            except FileNotFoundError:
                allowed[line_no] = mgr_id
        return allowed

    def update(self, person_id: str, revision: str, **changes: Any) -> dict[str, Any]:
        """Update shared profile YAML fields and/or explicit ## Руководитель without touching facts or private notes."""
        unknown = set(changes) - set(PERSON_EDIT_FIELDS)
        if unknown:
            raise ValueError(f"Неподдерживаемые поля карточки человека: {', '.join(sorted(unknown))}.")
        if not changes:
            raise ValueError("Укажите хотя бы одно поле для обновления карточки человека.")
        if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision):
            raise ValueError("Укажите прочитанную ревизию записи.")
        with storage.write_lock(self.root):
            path, before, record = self.locate(person_id)
            if record["revision"] != revision:
                raise storage.ConflictError("Карточка человека изменилась. Перечитайте её.")
            _, header = storage.parse_record(path, before, kinds={"person"})
            newline = storage.header_newline(header)
            header_patch: dict[str, Any] = {}
            lines = record["body"].splitlines(keepends=True)

            if "name" in changes:
                new_name = changes["name"]
                if not is_single_line(new_name):
                    raise ValueError("Укажите имя человека одной непустой строкой.")
                new_name = new_name.strip()
                if new_name != record["title"]:
                    header_patch["title"] = new_name
                    old_h1 = "# " + storage.markdown_label(record["title"])
                    old_raw = "# " + record["title"]
                    if lines and lines[0].rstrip("\r\n") in (old_h1, old_raw):
                        lines[0] = "# " + storage.markdown_label(new_name) + lines[0][len(lines[0].rstrip("\r\n")):]
            if "aliases" in changes:
                aliases = changes["aliases"]
                if aliases is None:
                    aliases = []
                if not isinstance(aliases, list) or not all(is_single_line(a) for a in aliases):
                    raise ValueError("Укажите список дополнительных имён человека.")
                cleaned_aliases = [a.strip() for a in aliases]
                if cleaned_aliases != record["aliases"]:
                    header_patch["aliases"] = cleaned_aliases
            for key, label in (("role", "должность"), ("focus", "фокус"), ("external_id", "external_id")):
                if key in changes:
                    val = changes[key]
                    if val is not None:
                        if not is_single_line(val):
                            raise ValueError(f"Поле {label} должно быть одной непустой строкой.")
                        val = val.strip()
                    if val != record.get(key):
                        header_patch[key] = val
            if "contacts" in changes:
                val = storage.validate_contacts(changes["contacts"])
                if val != record.get("contacts"):
                    header_patch["contacts"] = val
            if "status" in changes:
                val = storage.validate_person_status(changes["status"])
                if val != record.get("status"):
                    header_patch["status"] = val

            state_updates: dict[str, Any] = {}
            if "manager" in changes:
                new_mgr = changes["manager"]
                cur_mgr, _, _ = read_person_manager(self.root, path, record)
                if new_mgr is not None:
                    if not is_single_line(new_mgr):
                        raise ValueError("Укажите ID руководителя одной непустой строкой.")
                    if new_mgr == record["id"]:
                        raise ValueError("Человек не может быть собственным руководителем.")
                    m_path, _, m_record = self.locate(new_mgr)
                    m_rel = m_path.relative_to(self.root).as_posix()
                    mgr_link = "- " + storage.markdown_link(m_record["title"], m_path, path.parent)
                    link_sections.replace_section_content(
                        lines, MANAGER_HEADING, [mgr_link], newline, before_headings=(SHARED_HEADING, PERSONAL_HEADING),
                    )
                    state_updates["manager"] = {"id": new_mgr, "path": m_rel}
                else:
                    if cur_mgr is not None or link_sections.section_window(lines, MANAGER_HEADING) is not None:
                        link_sections.replace_section_content(lines, MANAGER_HEADING, None, newline)
                    state_updates["manager"] = None

            new_header = storage.patch_header(header, record, header_patch)
            after = new_header + "".join(lines).encode("utf-8")
            storage.parse_record(path, after, kinds={"person"})

            tx: list[tuple[Any, ...]] = []
            if after != before:
                tx.append((path, before, after))
            if state_updates:
                s_path, s_before, s_after = state_store.prepare_domains(self.root, "person", record["id"], state_updates)
                if s_after != s_before:
                    tx.append((s_path, s_before, s_after, path if after != before else None))
            if len(tx) > 1 or (len(tx) == 1 and tx[0][0] != path):
                storage.publish_transaction(self.root, tx)
            elif len(tx) == 1:
                self._save(path, before, after.decode("utf-8"))
            return self.detail(record["id"], personal=False)

    def fact_cards(
        self,
        paths: Iterable[Path] | None = None,
        *,
        skipped: Callable[[Path], Any] | None = None,
    ) -> Iterator[tuple[Path, Record, Iterable[dict[str, Any]]]]:
        """Validate all facts before exposing any of a card's shared text."""
        for path, _, record in self.cards(paths, skipped=skipped):
            try:
                facts = parse_facts(record, root=self.root)
            except ValueError:
                if skipped is None:
                    raise
                skipped(path)
                facts = {}
            yield path, record, facts.values()

    def shared_facts(
        self,
        direction_ids: Sequence[str] | None = None,
        *,
        skipped: Callable[[Path], Any] | None = None,
    ) -> Iterator[dict[str, Any]]:
        allowed = None if direction_ids is None else set(direction_ids)
        for path, record, facts in self.fact_cards(skipped=skipped):
            for fact in facts:
                if fact["visibility"] == "shared" and (allowed is None or fact["direction"] in allowed):
                    yield {
                        **fact, "personId": record["id"], "personName": record["title"],
                        "aliases": record["aliases"], "path": path.relative_to(self.root).as_posix(),
                    }

    def resolve(self, person: Any, source_id: Any) -> dict[str, Any]:
        """Resolve an explicitly selected identity under the caller's vault write lock."""
        path, data, record, new = self._identity(person, source_id)
        if new:
            storage.replace_bytes(path, None, data)
        return self.summary(path, record)

    def _identity(self, person: Any, source_id: Any) -> tuple[Path, bytes, Record, bool]:
        person_id = selected_id(person, source_id)
        try:
            path, data, record = self.locate(person_id)
        except FileNotFoundError:
            if "id" in person:
                raise
            name, aliases = person["name"].strip(), person.get("aliases", [])
            fields: dict[str, Any] = {
                "type": "person", "schema_version": 1, "id": person_id, "title": name, "aliases": aliases,
            }
            header = "".join(key + ": " + json.dumps(val, ensure_ascii=False) + "\n" for key, val in fields.items())
            data = ("---\n" + header + "---\n# " + name + "\n").encode()
            stem = storage.safe_filename(name)
            path = storage.inside_vault(self.root, Path("People") / (stem + ".md"))
            if path.exists():
                path = storage.inside_vault(self.root, Path("People") / f"{stem} ({person_id}).md")
            record, _ = storage.parse_record(path, data, kinds={"person"})
            return path, data, record, True
        return path, data, record, False

    def _save(self, path: Path, previous: bytes, content: str) -> None:
        storage.replace_bytes(path, previous, content.encode("utf-8"))

    def _fact_changes(
        self,
        path: Path,
        previous: bytes | None,
        content: str,
        person_id: str,
        facts_state: Mapping[str, Any],
    ) -> list[tuple[Any, ...]]:
        encoded = content.encode("utf-8")
        s_path, s_before, s_after = state_store.prepare_domains(
            self.root, "person", person_id, {"facts": facts_state}
        )
        tx: list[tuple[Any, ...]] = []
        if encoded != previous:
            tx.append((path, previous, encoded))
        if s_after != s_before:
            tx.append((s_path, s_before, s_after, path if encoded != previous else None))
        return tx

    def apply(
        self,
        person_record: Mapping[str, Any],
        source: Mapping[str, Any],
        facts: Sequence[Mapping[str, Any]],
        *,
        confirmed_ids: Iterable[str] = (),
    ) -> dict[str, Any]:
        """Attach sourced facts once; the import service holds the vault write lock."""
        person, rows = self.prepare_import({"id": person_record["id"]}, source, facts, confirmed_ids=confirmed_ids)
        storage.publish_transaction(self.root, rows)
        return self.detail(person["id"], personal=True)

    def prepare_import(
        self, choice: Any, source: Mapping[str, Any], facts: Sequence[Mapping[str, Any]],
        *, confirmed_ids: Iterable[str] = (),
    ) -> tuple[dict[str, Any], list[tuple[Any, ...]]]:
        """Prepare card and state changes to publish with the source receipt under the write lock."""
        path, data, record, new = self._identity(choice, source["id"])
        existing = parse_facts(record, root=self.root)
        state_facts = load_state_facts(self.root, record)
        header_bytes, body_bytes = data[:len(data) - len(record["body"].encode("utf-8"))], record["body"].encode("utf-8")
        newline = storage.header_newline(header_bytes)
        body = body_bytes.decode("utf-8")
        base_dir = path.parent.relative_to(self.root).as_posix()
        base_dir = "" if base_dir == "." else base_dir
        md_changed = False
        state_changed = False
        for fact in facts:
            key = fact_id(record["id"], source["id"], fact)
            previous = existing.get(key)
            if previous:
                if previous["visibility"] != fact["visibility"]:
                    raise storage.ConflictError("Этот факт уже сохранён с другой областью видимости.")
                if previous["editedInFile"]:
                    entry = dict(state_facts.get(key) or {k: previous[k] for k in FACT_FIELDS})
                    versions = list(entry.get("versions", []))
                    versions.append({"action": "observed", "text": previous["text"]})
                    entry["versions"] = versions
                    entry["textSnapshot"] = previous["text"]
                    entry["textDigest"] = entry_matcher.text_digest(previous["text"])
                    state_facts[key] = entry
                    state_changed = True
                    previous["editedInFile"] = False
                continue
            if key in confirmed_ids:
                raise storage.ConflictError("Ранее подтверждённый фрагмент удалён из карточки. Сверьте её перед разбором.")
            direction = storage.find_record(self.root, fact["direction"])
            direction_record = storage.read_record(direction)
            if direction_record["type"] != "direction":
                raise ValueError("Для факта нужен ID направления.")
            role = FACT_KINDS[fact["kind"]]
            meta = {
                "id": key, "kind": fact["kind"], "direction": fact["direction"], "visibility": fact["visibility"],
                "sourceId": source["id"], "sourcePath": source["path"], "line": fact["line"], "quote": fact["text"],
            }
            direction_link = quote(os.path.relpath(direction, path.parent).replace(os.sep, "/"))
            original_link = quote(os.path.relpath(self.root / source["path"], path.parent).replace(os.sep, "/"))
            links_row = f"[Направление]({direction_link}) · [Источник, строка {fact['line']}]({original_link})"
            block = format_clean_fact_block(role, direction_record["title"], fact["text"], links_row)
            body = insert_fact_into_section(body, fact["visibility"], block, newline)
            md_changed = True
            state_facts[key] = {
                **meta,
                "textSnapshot": fact["text"],
                "textDigest": entry_matcher.text_digest(fact["text"]),
                "footerLinks": entry_matcher.extract_footer_links(links_row, base_dir=base_dir),
                "versions": [],
            }
            state_changed = True
            existing[key] = {**meta, "text": fact["text"], "history": [], "editedInFile": False}
        person = self.summary(path, record)
        if new or md_changed or state_changed:
            content = (header_bytes + body.encode("utf-8")).decode("utf-8") if md_changed else data.decode("utf-8")
            return person, self._fact_changes(path, None if new else data, content, record["id"], state_facts)
        return person, []

    def correct(self, data: Any) -> dict[str, Any]:
        """Patch only the addressed current line, preserving the original and known revisions."""
        if not isinstance(data, dict) or not is_single_line(data.get("text")) or not is_single_line(data.get("factId")):
            raise ValueError("Уточнение должно занимать одну непустую строку.")
        personal = data.get("personal", False) is True
        with storage.write_lock(self.root):
            path, original, record = self.locate(data.get("id"))
            if record["revision"] != data.get("revision"):
                raise storage.ConflictError("Карточка человека изменилась. Перечитайте её.")
            fact = parse_facts(record, root=self.root).get(str(data.get("factId")))
            if not fact or (fact["visibility"] != "shared" and not personal):
                raise ValueError("Факт не найден в выбранной области.")
            if data["text"] != fact["text"]:
                lines = original.decode().splitlines(keepends=True)
                line = lines[fact["cardLine"] - 1]
                newline = "\r\n" if lines[0].endswith("\r\n") else "\n"
                lines[fact["cardLine"] - 1] = "> " + data["text"] + (line[len(line.rstrip("\r\n")):] or newline)
                state_facts = load_state_facts(self.root, record)
                entry = dict(state_facts.get(fact["id"]) or {k: fact[k] for k in FACT_FIELDS})
                versions = list(entry.get("versions", []))
                if fact["editedInFile"]:
                    versions.append({"action": "observed", "text": fact["text"]})
                versions.append({"action": "corrected", "text": data["text"]})
                entry["versions"] = versions
                entry["textSnapshot"] = data["text"]
                entry["textDigest"] = entry_matcher.text_digest(data["text"])
                state_facts[fact["id"]] = entry
                rows = self._fact_changes(path, original, "".join(lines), record["id"], state_facts)
                storage.publish_transaction(self.root, rows)
            return self.detail(record["id"], personal=personal)

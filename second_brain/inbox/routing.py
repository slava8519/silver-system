"""Owner-authored Inbox rules and source-backed updates to shared project fields."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Collection, Mapping

from ..core import state_store, storage
from ..core.originals import bytes_digest
from ..core.types import Record
from .inbox import Inbox, KINDS, VISIBILITY
from .event_sources import event_sources, verify_event_visibility
from .inbox_markers import (
    legacy_applied_inbox_events as legacy_applied_inbox_events,
    replayed, save_marked_state, validate_applied_inbox_events as validate_applied_inbox_events,
)
from ..core.storage import markdown_label as _label, markdown_link as _link, replace_bytes as _replace
from ..people.api import is_single_line
from ..project_records.api import append_field_change, next_brief_history, prepare_inbox_update


_RULE_FIELDS = ("direction", "project_fields", "direction_fields", "person_visibilities")
_PROJECT_PERMISSIONS = (*storage.STATE_FIELDS, "event", "summary")
_DEFAULT_PROJECT_FIELDS = ("event", "summary")
_DIRECTION_PERMISSIONS = ("event", "summary", "desk", "next_step")
_DEFAULT_DIRECTION_FIELDS = ("event", "summary", "desk")
_DEFAULT_INSTRUCTIONS = ("Для однозначно названного проекта сохраняй подтверждённые общедоступные события. "
                         "Обновляй «Коротко», когда новый факт меняет положение проекта.")
_UNSET = object()
_LABELS = {"status": "Статус", "due": "Срок", "next_step": "Следующий шаг"}
_NEGATED_PREFIX = re.compile(
    r"(?:\b(?:не|ни|not|never)|n['’]t)(?:\s+(?:совсем|полностью|вполне|был[аио]?|будет|будут|"
    r"yet|fully|entirely|quite))*[\s*`_«\"“„]*$", re.I)
_NEGATED_SUFFIX = re.compile(r"[\s*`_»\"”]*(?:пока\s+|ещ[её]\s+)?не\s+"
                            r"(?:был[аио]?|будет|будут|является|подтвержд[её]н[аоы]?)\b", re.I)
_SENTENCES = re.compile(r".+?(?:[?!！？;。]|\.(?=\s|$)|$)")
_QUESTION_START = re.compile(r"^[\s«„\"“—–-]*(?:[\w-]+\s+){1,3}ли\b", re.I)
_CONFIRMATION = re.compile(r"^\s*(?:подтверждаю|согласовано|решено|confirmed)\b", re.I)
_POSSIBLE_STATUS = re.compile(
    r"\b(?:если|при\s+условии|в\s+случае|при\s+успешн\w*|будет|будут|станет|станут|"
    r"может\s+стать|if|unless|would|will|provided\s+that)\b", re.I)


def _event_signature(fields: list[Any], refs: list[dict[str, Any]], date_info: dict[str, Any]) -> str:
    """Keep earlier receipts replayable when there is no separate message date."""
    sign_fields = fields.copy()
    if len(refs) > 1:
        sign_fields.append(refs[1:])
    if "dateEvidence" in date_info:
        sign_fields.append(json.dumps(date_info["dateEvidence"], sort_keys=True))
    if date_info.get("reportedOn"):
        sign_fields.append(json.dumps({"reportedOn": date_info["reportedOn"],
                                       "reportedEvidence": date_info.get("reportedEvidence")}, sort_keys=True))
    return bytes_digest(json.dumps(sign_fields).encode())


def _check_field_excerpt(value: str, quote: str, line: str, field: str) -> bool:
    """Check every selected occurrence against the full sentence that contains it."""
    term = value.strip()
    boundary_left = r"(?<!\w)" if re.match(r"\w", term[0]) else ""
    boundary_right = r"(?!\w)" if re.match(r"\w", term[-1]) else ""
    expression = re.compile(boundary_left + re.escape(term) + boundary_right)
    excerpts = re.finditer(re.escape(quote), line)
    excerpt = next(excerpts, None)
    sentences = _SENTENCES.finditer(line)
    sentence = next(sentences)
    previous_end = 0
    found = False
    needs_confirmation = False
    for match in expression.finditer(line):
        while excerpt and excerpt.end() < match.end():
            excerpt = next(excerpts, None)
        if excerpt is None:
            break
        if excerpt.start() <= match.start():
            if _NEGATED_PREFIX.search(line, previous_end, match.start()) or _NEGATED_SUFFIX.match(line, match.end()):
                raise ValueError("Значение поля пропускает отрицание в строке оригинала.")
            while sentence.end() < match.end():
                sentence = next(sentences)
            if (sentence[0].endswith(("?", "？")) or _QUESTION_START.match(sentence[0])
                    or (field == "status" and _POSSIBLE_STATUS.search(sentence[0]))):
                needs_confirmation = True
            found = True
        previous_end = match.end()
    if not found:
        raise ValueError("Укажите полные слова поля из строки оригинала.")
    return needs_confirmation


def _permissions(values: object, allowed: Collection[str]) -> list[str]:
    if not isinstance(values, list) or not all(isinstance(v, str) and v in allowed for v in values):
        raise ValueError("В правиле указаны неизвестные поля проекта или области видимости.")
    return list(dict.fromkeys(values))


def _project_permissions(values: object) -> list[str]:
    fields = _permissions(values, _PROJECT_PERMISSIONS)
    if "summary" in fields and "event" not in fields:
        raise ValueError("Для «Коротко по событиям проекта» (summary) включите «События проекта» (event).")
    return fields


def _direction_permissions(values: object) -> list[str]:
    fields = _permissions(values, _DIRECTION_PERMISSIONS)
    if "summary" in fields and "event" not in fields:
        raise ValueError("Для «Коротко по событиям направления» (summary) включите «События направления» (event).")
    return fields


def _instructions(text: object) -> str:
    if not isinstance(text, str) or not text.strip() or "\0" in text:
        raise ValueError("Напишите, какие входящие относятся к направлению и как с ними поступать.")
    return text.strip()


def parse_rule_parts(data: bytes) -> tuple[dict[str, str | list[str]], bytes, dict[str, int]]:
    lines = data.splitlines(keepends=True)
    end = next((n for n in range(1, len(lines)) if lines[n].rstrip(b"\r\n") in (b"---", b"...")), None)
    if not lines or lines[0].rstrip(b"\r\n") != b"---" or end is None:
        raise ValueError("Проверьте YAML-шапку правила разбора.")
    fields: dict[str, str | list[str]] = {}
    numbers: dict[str, int] = {}
    for n, raw in enumerate(lines[1:end], 2):
        key, sep, value = raw.decode("utf-8").partition(":")
        if not sep or key not in _RULE_FIELDS:
            continue
        if key in fields:
            raise ValueError("Повтор поля в правиле разбора.")
        numbers[key] = n
        fields[key] = storage.parse_scalar(value) if key == "direction" else storage.parse_aliases(value)
        # A flow list, including an explicit empty list, defines each permission set.
        if key != "direction" and not value.lstrip().startswith("["):
            raise ValueError("Запишите разрешения правила списком в квадратных скобках.")
    if not {"direction", "person_visibilities"} <= fields.keys():
        raise ValueError("В правиле нужны direction и person_visibilities.")
    fields.setdefault("project_fields", list(_DEFAULT_PROJECT_FIELDS))
    fields["project_fields"] = _project_permissions(fields["project_fields"])
    fields.setdefault("direction_fields", list(_DEFAULT_DIRECTION_FIELDS))
    fields["direction_fields"] = _direction_permissions(fields["direction_fields"])
    fields["person_visibilities"] = _permissions(fields["person_visibilities"], VISIBILITY)
    fields["instructions"] = _instructions(b"".join(lines[end + 1:]).decode("utf-8"))
    return fields, b"".join(lines[:end + 1]), numbers


class Routing:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).expanduser().resolve()

    def rule_path(self, direction: str) -> Path:
        # IDs in older vaults can contain punctuation unsafe in filenames.
        name = direction if re.fullmatch(r"[\w-]{1,90}", direction, re.ASCII) else "_" + bytes_digest(direction.encode())
        return storage.inside_vault(self.root, Path("Settings/Intake") / (name + ".md"))

    def direction(self, direction: str) -> Record:
        if not is_single_line(direction):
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
               "revision": None, "path": None}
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
                project_fields=list(_DEFAULT_PROJECT_FIELDS),
                direction_fields=list(_DEFAULT_DIRECTION_FIELDS),
            )
        return row

    def rules(self) -> list[dict[str, Any]]:
        rows = (self.rule(record) for record in storage.direction_headers(self.root))
        return sorted(rows, key=lambda row: (row["title"].casefold(), row["direction"]))

    def save_rule(self, data: Mapping[str, Any]) -> dict[str, Any]:
        required = {"direction", "instructions"}
        allowed = required | {"project_fields", "direction_fields", "person_visibilities", "expected_revision"}
        if not isinstance(data, dict) or not required.issubset(data) or data.keys() - allowed:
            raise ValueError("Укажите направление и инструкцию разбора. Разрешения передаются списками.")
        return self.set_rule(**data)

    def set_rule(
        self, direction: str, instructions: str, project_fields: object = _UNSET, person_visibilities: object = _UNSET,
        expected_revision: str | None = None, *, direction_fields: object = _UNSET,
    ) -> dict[str, Any]:
        content = _instructions(instructions)
        with storage.write_lock(self.root):
            record = self.direction(direction)
            path = self.rule_path(direction)
            path.parent.mkdir(exist_ok=True)
            before = path.read_bytes() if path.exists() else None
            if expected_revision != (bytes_digest(before) if before is not None else None):
                raise storage.ConflictError("Правила направления изменились. Перечитайте их.")
            if before is None:
                previous: dict[str, str | list[str]] = {
                    "project_fields": list(_DEFAULT_PROJECT_FIELDS),
                    "direction_fields": list(_DEFAULT_DIRECTION_FIELDS),
                    "person_visibilities": [],
                }
            else:
                previous, header, numbers = parse_rule_parts(before)
                if previous["direction"] != direction:
                    raise storage.ConflictError("Сверьте владельца файла правила в Markdown.")
            permissions = {
                "project_fields": previous["project_fields"] if project_fields is _UNSET else _project_permissions(project_fields),
                "direction_fields": previous["direction_fields"] if direction_fields is _UNSET else _direction_permissions(direction_fields),
                "person_visibilities": previous["person_visibilities"] if person_visibilities is _UNSET
                                       else _permissions(person_visibilities, VISIBILITY),
            }
            if before is None:
                fields = {"direction": direction, **permissions}
                raw_header = "---\n" + "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in fields.items()) + "---\n"
                header = raw_header.encode("utf-8")
            else:
                changes = {k: v for k, v in permissions.items() if previous[k] != v}
                if not changes and content == previous["instructions"]:
                    return self.rule(record)
                header = storage.patch_header(header, {"field_lines": numbers}, changes)
            newline = storage.header_newline(header)
            after = header.rstrip(b"\r\n") + (newline * 2 + newline.join(content.splitlines()) + newline).encode()
            _replace(path, before, after)
            return self.rule(record)

    def _policy(self, action: Mapping[str, Any]) -> dict[str, Any]:
        rule = self.rule(self.direction(action.get("direction", "")))
        if rule.get("error"):
            raise ValueError("У направления нет действующего правила разбора Inbox.")
        if "rule_revision" not in action or action["rule_revision"] != rule["revision"]:
            raise storage.ConflictError("Правила направления изменились. Сверьте фрагмент с текущими правилами.")
        return rule

    def validate_person(self, action: Mapping[str, Any]) -> None:
        rule = self._policy(action)
        if action.get("personal") and action.get("visibility") != "personal":
            raise ValueError("Для личного факта укажите личную видимость.")
        if action.get("visibility") not in rule["person_visibilities"]:
            raise ValueError("Правило направления не разрешает такой доступ к факту о человеке.")
        fact_kind = action.get("fact_kind")
        if not isinstance(fact_kind, str) or fact_kind not in KINDS:
            raise ValueError("Укажите вид факта о человеке: role, fact или observation.")

    def apply_project(self, action: Mapping[str, Any], source: dict[str, str] | str) -> dict[str, Any]:
        with storage.write_lock(self.root):
            return self.apply_project_locked(action, source)

    def apply_project_event_locked(self, action: Mapping[str, Any], source: Mapping[str, str]) -> dict[str, Any]:
        """Store only the reviewed public excerpt from the immutable Inbox original."""
        project_id, line, quote = action["project"], action["line"], action["quote"]
        if action.get("visibility", "shared") != "shared":
            raise ValueError("События проекта доступны в общем поиске. Выберите общую цитату.")
        refs, date_info = event_sources(self.root, source, action)
        date = action.get("date")
        path = storage.find_record(self.root, project_id)
        before = path.read_bytes()
        record, header = storage.parse_record(path, before)
        if record["id"] != project_id or record["type"] != "project":
            raise ValueError("Укажите ID проекта.")
        state_store.apply_revision(self.root, record)
        text = action.get("text") or quote
        summary = action.get("summary")
        identity = [source["id"], line, quote, project_id]
        if "fact_key" in action:
            identity.append(action["fact_key"])
        event_key = bytes_digest(json.dumps(identity).encode())
        prefix = f"# inbox-event {event_key} ".encode()
        sign_fields = [action["direction"], date, text, summary]
        signature = _event_signature(sign_fields, refs, date_info)
        result = {"eventId": event_key, "path": path.relative_to(self.root).as_posix(), "dateInfo": date_info}
        expected = action["expected_revision"]
        replay = replayed(self.root, record, before, header, "event", event_key, prefix, signature, expected, event=True)
        if replay:
            return {**result, **replay}
        rule = self._policy(action)
        if "event" not in rule["project_fields"]:
            raise ValueError("Правило направления не разрешает сохранять события проекта.")
        if record.get("direction") != rule["direction"]:
            raise ValueError("Проект должен принадлежать выбранному направлению.")
        if record["revision"] != expected:
            raise storage.ConflictError("Проект изменился. Перечитайте карточку и сверьте решение.")
        allow_summary = "summary" in rule["project_fields"]
        body, state, brief_change, entries_state = prepare_inbox_update(
            self.root, path, record, source=refs[0], additional_sources=refs[1:], date=date,
            date_basis=date_info.get("dateEvidence"), text=text, distinct="fact_key" in action,
            reported_on=date_info.get("reportedOn"), reported_basis=date_info.get("reportedEvidence"),
            summary=summary if allow_summary else None,
        )
        if summary and not allow_summary:
            state = "not_permitted"
        extra_state: dict[str, object] = {}
        if entries_state is not None:
            extra_state["entries"] = entries_state
        if brief_change is not None:
            extra_state["briefHistory"] = next_brief_history(self.root, record, brief_change)
        stored = save_marked_state(
            self.root, path, record, before, header + body.encode("utf-8"),
            "event", event_key, signature, summary_status=state, extra_state=extra_state or None,
        )
        return {**result, "summaryStatus": state, **stored}

    def apply_direction_event_locked(self, action: Mapping[str, Any], source: Mapping[str, str]) -> dict[str, Any]:
        """Store a reviewed public event or desk item directly on a direction card."""
        kind = action.get("kind")
        if kind not in ("direction_event", "direction_desk"):
            raise ValueError("Укажите действие direction_event или direction_desk.")
        direction_id, line, quote = action["direction"], action["line"], action["quote"]
        if action.get("visibility", "shared") != "shared":
            raise ValueError("События и пункты «На столе» направления доступны в общем поиске. Выберите общую цитату.")
        refs, date_info = event_sources(self.root, source, action)
        date = action.get("date")
        path = storage.find_record(self.root, direction_id)
        before = path.read_bytes()
        record, header = storage.parse_record(path, before)
        if record["id"] != direction_id or record["type"] != "direction":
            raise ValueError("Укажите ID направления.")
        state_store.apply_revision(self.root, record)
        is_desk = kind == "direction_desk"
        text = action.get("text") or quote
        summary = None if is_desk else action.get("summary")
        identity = [source["id"], line, quote, direction_id, kind]
        if "fact_key" in action:
            identity.append(action["fact_key"])
        event_key = bytes_digest(json.dumps(identity).encode())
        prefix = f"# inbox-event {event_key} ".encode()
        sign_fields = [direction_id, kind, date, text, summary]
        signature = _event_signature(sign_fields, refs, date_info)
        result = {"eventId": event_key, "path": path.relative_to(self.root).as_posix(), "dateInfo": date_info}
        expected = action["expected_revision"]
        replay = replayed(self.root, record, before, header, "event", event_key, prefix, signature, expected, event=True)
        if replay:
            return {**result, **replay}
        rule = self._policy(action)
        if is_desk:
            if "desk" not in rule["direction_fields"]:
                raise ValueError("Правило направления не разрешает добавлять пункты «На столе».")
        elif "event" not in rule["direction_fields"]:
            raise ValueError("Правило направления не разрешает сохранять события направления.")
        if record["revision"] != expected:
            raise storage.ConflictError("Направление изменилось. Перечитайте карточку и сверьте решение.")
        if is_desk:
            body, state, brief_change, entries_state = prepare_inbox_update(
                self.root, path, record, source=refs[0], additional_sources=refs[1:], date=date,
                reported_on=date_info.get("reportedOn"), reported_basis=date_info.get("reportedEvidence"),
                date_basis=date_info.get("dateEvidence"), desk=text,
            )
        else:
            allow_summary = "summary" in rule["direction_fields"]
            body, state, brief_change, entries_state = prepare_inbox_update(
                self.root, path, record, source=refs[0], additional_sources=refs[1:], date=date,
                reported_on=date_info.get("reportedOn"), reported_basis=date_info.get("reportedEvidence"),
                date_basis=date_info.get("dateEvidence"), text=text, distinct="fact_key" in action,
                summary=summary if allow_summary else None,
            )
            if summary and not allow_summary:
                state = "not_permitted"
        extra_state: dict[str, object] = {}
        if entries_state is not None:
            extra_state["entries"] = entries_state
        if brief_change is not None:
            extra_state["briefHistory"] = next_brief_history(self.root, record, brief_change)
        stored = save_marked_state(
            self.root, path, record, before, header + body.encode("utf-8"),
            "event", event_key, signature, summary_status=state, extra_state=extra_state or None,
        )
        return {**result, "summaryStatus": state, **stored}

    def apply_direction_locked(
        self, action: Mapping[str, Any], source: dict[str, str] | str, *, clarification: str | None = None,
    ) -> dict[str, Any]:
        """Update next_step on a direction card under the vault write lock."""
        field = action.get("field")
        if field != "next_step" or action.get("personal") or action.get("visibility", "shared") != "shared":
            raise ValueError("Для направления из Inbox можно обновлять только общедоступное поле next_step.")
        direction_id, value = action.get("direction"), action.get("value")
        quote, line = action.get("quote"), action.get("line")
        if (not isinstance(direction_id, str) or not isinstance(value, str) or not isinstance(quote, str)
                or not is_single_line(direction_id) or not is_single_line(value) or not is_single_line(quote) or value not in quote):
            raise ValueError("Значение поля направления должно дословно входить в цитату.")
        if type(line) is not int or line < 1:
            raise ValueError("Укажите номер строки оригинала.")
        source_id = source["id"] if isinstance(source, dict) else source
        evidence = Inbox(self.root).evidence(source_id, line)
        if quote not in evidence["text"]:
            raise ValueError("Цитата не совпадает со строкой оригинала.")
        verify_event_visibility(self.root, [{"path": evidence["path"], "id": source_id, "line": line, "quote": quote}])
        path = storage.find_record(self.root, direction_id)
        before = path.read_bytes()
        record, header = storage.parse_record(path, before)
        if record["id"] != direction_id or record["type"] != "direction":
            raise ValueError("Укажите ID направления.")
        state_store.apply_revision(self.root, record)
        key = bytes_digest(json.dumps([source_id, line, direction_id, "direction", field]).encode())
        prefix = f"# inbox-change {key} ".encode()
        signature = bytes_digest(value.encode())
        result = {"direction": direction_id, "field": field, "value": value,
                  "path": path.relative_to(self.root).as_posix(),
                  "line": line, "source": {"id": source_id, "path": evidence["path"]}}
        replay = replayed(
            self.root, record, before, header, "change", key, prefix, signature, action.get("expected_revision")
        )
        if replay:
            return {**result, **replay}
        needs_confirmation = _check_field_excerpt(value, quote, evidence["text"], field)
        if needs_confirmation:
            short_reply = re.compile(r"^\s*(?:да|yes)\s*[,—–:-]\s*(?:(?:статус|срок|следующий шаг)"
                                     r"(?: проекта| направления)?\s*[:—–-]?\s*)?" + re.escape(value) + r"\s*[.!]?\s*$", re.I)
            confirmed = next((s[0] for s in _SENTENCES.finditer(clarification or "")
                              if (_CONFIRMATION.match(s[0]) or short_reply.fullmatch(s[0])) and value in s[0]), None)
            if not confirmed or _check_field_excerpt(value, confirmed, confirmed, field):
                raise ValueError("Строка не подтверждает текущее значение. Уточните его у владельца.")
        rule = self._policy(action)
        if field not in rule["direction_fields"]:
            raise ValueError("Правило направления не разрешает запись в «Следующий шаг» направления.")
        if record["revision"] != action.get("expected_revision"):
            raise storage.ConflictError("Направление изменилось. Перечитайте карточку и сверьте решение.")
        old = storage.editable_scalar(record, header, field)
        header = storage.patch_header(header, record, {} if old == value else {field: value})
        newline = storage.header_newline(header)
        original = self.root / evidence["path"]
        link = _link(f"Источник, строка {line}", original, path.parent)
        old_text = f" (прежде — {_label(old)})" if old and old != value else ""
        entry = f"- {_LABELS[field]} — {_label(value)}{old_text}. {link}"
        if needs_confirmation:
            entry += " · " + _link("Подтверждение владельца", Inbox(self.root).receipt(source_id), path.parent)
        if not header.endswith((b"\r", b"\n")):
            header += newline.encode()
        content = header + append_field_change(record["body"], entry, newline).encode()
        return {**result, **save_marked_state(self.root, path, record, before, content, "change", key, signature)}

    def apply_project_locked(
        self, action: Mapping[str, Any], source: dict[str, str] | str, *, clarification: str | None = None,
    ) -> dict[str, Any]:
        """Caller holds the vault write lock, including while checking the rule revision."""
        field = action.get("field")
        if field not in storage.STATE_FIELDS or action.get("personal") or action.get("visibility", "shared") != "shared":
            raise ValueError("Укажите общедоступное поле проекта.")
        project_id, value = action.get("project"), action.get("value")
        quote, line = action.get("quote"), action.get("line")
        if (not isinstance(project_id, str) or not isinstance(value, str) or not isinstance(quote, str)
                or not is_single_line(project_id) or not is_single_line(value) or not is_single_line(quote) or value not in quote):
            raise ValueError("Значение поля проекта должно дословно входить в цитату.")
        if type(line) is not int or line < 1:
            raise ValueError("Укажите номер строки оригинала.")
        source_id = source["id"] if isinstance(source, dict) else source
        evidence = Inbox(self.root).evidence(source_id, line)
        if quote not in evidence["text"]:
            raise ValueError("Цитата не совпадает со строкой оригинала.")
        verify_event_visibility(self.root, [{"path": evidence["path"], "id": source_id, "line": line, "quote": quote}])
        path = storage.find_record(self.root, project_id)
        before = path.read_bytes()
        record, header = storage.parse_record(path, before)
        if record["id"] != project_id or record["type"] != "project":
            raise ValueError("Укажите ID проекта.")
        state_store.apply_revision(self.root, record)
        key = bytes_digest(json.dumps([source_id, line, action.get("direction"), project_id, field]).encode())
        prefix = f"# inbox-change {key} ".encode()
        signature = bytes_digest(value.encode())
        result = {"project": project_id, "field": field, "value": value, "path": path.relative_to(self.root).as_posix(),
                  "line": line, "source": {"id": source_id, "path": evidence["path"]}}
        replay = replayed(
            self.root, record, before, header, "change", key, prefix, signature, action.get("expected_revision")
        )
        if replay:
            return {**result, **replay}
        needs_confirmation = _check_field_excerpt(value, quote, evidence["text"], field)
        if needs_confirmation:
            # Only the stored reply to this question may establish the field.
            short_reply = re.compile(r"^\s*(?:да|yes)\s*[,—–:-]\s*(?:(?:статус|срок|следующий шаг)"
                                     r"(?: проекта)?\s*[:—–-]?\s*)?" + re.escape(value) + r"\s*[.!]?\s*$", re.I)
            confirmed = next((s[0] for s in _SENTENCES.finditer(clarification or "")
                              if (_CONFIRMATION.match(s[0]) or short_reply.fullmatch(s[0])) and value in s[0]), None)
            if not confirmed or _check_field_excerpt(value, confirmed, confirmed, field):
                raise ValueError("Строка не подтверждает текущее значение. Уточните его у владельца.")
        rule = self._policy(action)
        if field not in rule["project_fields"]:
            raise ValueError("Правило направления не разрешает запись в это общее поле проекта.")
        if record["direction"] != rule["direction"]:
            raise ValueError("Проект должен принадлежать выбранному направлению.")
        if record["revision"] != action.get("expected_revision"):
            raise storage.ConflictError("Проект изменился. Перечитайте карточку и сверьте решение.")
        old = storage.editable_scalar(record, header, field)
        storage.validate_project_dates("project", record, {field: value})
        header = storage.patch_header(header, record, {} if old == value else {field: value})
        newline = storage.header_newline(header)
        original = self.root / evidence["path"]
        link = _link(f"Источник, строка {line}", original, path.parent)
        old_text = f" (прежде — {_label(old)})" if old and old != value else ""
        entry = f"- {_LABELS[field]} — {_label(value)}{old_text}. {link}"
        if needs_confirmation:
            entry += " · " + _link("Подтверждение владельца", Inbox(self.root).receipt(source_id), path.parent)
        if not header.endswith((b"\r", b"\n")):
            header += newline.encode()
        content = header + append_field_change(record["body"], entry, newline).encode()
        return {**result, **save_marked_state(self.root, path, record, before, content, "change", key, signature)}

"""Owner-authored Inbox rules and source-backed updates to shared project fields."""

import hashlib
import json
from pathlib import Path
import re

from ..core import state_store, storage
from .inbox import Inbox, KINDS, VISIBILITY
from ..core.storage import markdown_label as _label, markdown_link as _link, replace_bytes as _replace
from ..people.api import is_single_line


_HEX64 = re.compile(r"[0-9a-f]{64}")
_INBOX_SUMMARY_STATUSES = frozenset(("updated", "unchanged", "manual_preserved", "older_event", "not_permitted"))
_LEGACY_EVENT_RE = re.compile(
    rb"^# inbox-event ([a-f0-9]{64}) ([a-f0-9]{64}) ([a-f0-9]{64}) "
    rb"(updated|unchanged|manual_preserved|older_event|not_permitted)$"
)
_LEGACY_CHANGE_RE = re.compile(rb"^# inbox-change ([a-f0-9]{64}) ([a-f0-9]{64}) ([a-f0-9]{64})$")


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


def _check_field_excerpt(value, quote, line, field):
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


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _permissions(values, allowed):
    if not isinstance(values, list) or not all(isinstance(v, str) and v in allowed for v in values):
        raise ValueError("В правиле указаны неизвестные поля проекта или области видимости.")
    return list(dict.fromkeys(values))


def _project_permissions(values):
    fields = _permissions(values, _PROJECT_PERMISSIONS)
    if "summary" in fields and "event" not in fields:
        raise ValueError("Для «Коротко по событиям проекта» (summary) включите «События проекта» (event).")
    return fields


def _direction_permissions(values):
    fields = _permissions(values, _DIRECTION_PERMISSIONS)
    if "summary" in fields and "event" not in fields:
        raise ValueError("Для «Коротко по событиям направления» (summary) включите «События направления» (event).")
    return fields


def _instructions(text):
    if not isinstance(text, str) or not text.strip() or "\0" in text:
        raise ValueError("Напишите, какие входящие относятся к направлению и как с ними поступать.")
    return text.strip()


def validate_applied_inbox_events(data):
    if not isinstance(data, dict):
        raise ValueError("Проверьте отметки разбора Inbox в структурированном состоянии.")
    result = {}
    for entry_id, entry in data.items():
        if not isinstance(entry_id, str) or not isinstance(entry, dict):
            raise ValueError("Проверьте запись отметки разбора Inbox в структурированном состоянии.")
        kind = entry.get("kind")
        key = entry.get("key")
        signature = entry.get("signature")
        md_hash = entry.get("mdHash")
        if (kind not in ("event", "change")
                or not isinstance(key, str) or not _HEX64.fullmatch(key)
                or entry_id != f"{kind}:{key}"
                or not isinstance(signature, str) or not _HEX64.fullmatch(signature)
                or not isinstance(md_hash, str) or not _HEX64.fullmatch(md_hash)):
            raise ValueError("Проверьте поля отметки разбора Inbox в структурированном состоянии.")
        if "stateHash" in entry and (not isinstance(entry["stateHash"], str) or not _HEX64.fullmatch(entry["stateHash"])):
            raise ValueError("Проверьте контрольную сумму состояния в отметке разбора Inbox.")
        if kind == "event":
            if entry.get("summaryStatus") not in _INBOX_SUMMARY_STATUSES:
                raise ValueError("Проверьте статус сводки в отметке события Inbox.")
        elif "summaryStatus" in entry:
            raise ValueError("Лишнее поле summaryStatus в отметке поля Inbox.")
        result[entry_id] = entry
    return result


def legacy_applied_inbox_events(header: bytes) -> dict:
    entries = {}
    for line in header.splitlines():
        raw = line.rstrip(b"\r\n")
        match = _LEGACY_EVENT_RE.fullmatch(raw)
        if match:
            key = match[1].decode("ascii")
            entries[f"event:{key}"] = {
                "kind": "event",
                "key": key,
                "signature": match[2].decode("ascii"),
                "mdHash": match[3].decode("ascii"),
                "summaryStatus": match[4].decode("ascii"),
            }
            continue
        match = _LEGACY_CHANGE_RE.fullmatch(raw)
        if match:
            key = match[1].decode("ascii")
            entries[f"change:{key}"] = {
                "kind": "change",
                "key": key,
                "signature": match[2].decode("ascii"),
                "mdHash": match[3].decode("ascii"),
            }
    return entries


def _state_without_entry(kind, entity_id, data, entry_id):
    cleaned = dict(data)
    applied = dict(cleaned.get("appliedInboxEvents") or {})
    applied.pop(entry_id, None)
    if applied:
        cleaned["appliedInboxEvents"] = applied
    else:
        cleaned.pop("appliedInboxEvents", None)
    return _hash(state_store.serialize(kind, entity_id, cleaned))


def _replayed(root, record, before, header, kind_tag, key, prefix, signature, expected_revision, *, event=False):
    entry_id = f"{kind_tag}:{key}"
    raw_state = state_store.read_bytes(root, record["type"], record["id"])
    state_data = None
    if raw_state is not None:
        s_path = state_store.state_path(root, record["type"], record["id"])
        state_data = state_store.parse_state(
            root, s_path, raw_state, expected_kind=record["type"], expected_id=record["id"]
        )
    applied = (state_data or {}).get("appliedInboxEvents")
    if isinstance(applied, dict) and entry_id in applied:
        validate_applied_inbox_events({entry_id: applied[entry_id]})
        entry = applied[entry_id]
        if entry["signature"] != signature:
            raise storage.ConflictError("В истории уже сохранено другое решение для этого фрагмента.")
        untouched = _hash(before) == entry["mdHash"]
        if untouched and "stateHash" in entry:
            untouched = _state_without_entry(record["type"], record["id"], state_data, entry_id) == entry["stateHash"]
        revision = state_store.effective_revision(
            root, record["type"], record["id"], _hash(before), state_bytes=raw_state
        )
        result = {"revision": revision, "chain_revision": revision if untouched else expected_revision, "replayed": True}
        if event:
            result["summaryStatus"] = entry["summaryStatus"]
        return result

    markers = [m for m in header.splitlines(keepends=True) if m.startswith(prefix)]
    if not markers:
        return None
    pattern = rb"([a-f0-9]{64}) ([a-f0-9]{64})"
    if event:
        pattern += rb" (updated|unchanged|manual_preserved|older_event|not_permitted)"
    match = re.fullmatch(re.escape(prefix) + pattern, markers[0].rstrip(b"\r\n"))
    if len(markers) != 1 or not match or match[1].decode() != signature:
        raise storage.ConflictError("В истории уже сохранено другое решение для этого фрагмента.")
    # Advance the next field's revision only if no other edits followed this write.
    untouched = _hash(before.replace(markers[0], b"", 1)) == match[2].decode()
    revision = state_store.effective_revision(
        root, record["type"], record["id"], _hash(before), state_bytes=raw_state
    )
    result = {"revision": revision, "chain_revision": revision if untouched else expected_revision, "replayed": True}
    if event:
        result["summaryStatus"] = match[3].decode("ascii")
    return result


def _save_marked_state(root, path, record, before, content, kind_tag, key, signature, *,
                       summary_status=None, extra_state=None):
    existing = state_store.read_state(root, record["type"], record["id"]) or {}
    applied = dict(existing.get("appliedInboxEvents") or {})
    entry_id = f"{kind_tag}:{key}"
    merged = {**existing, **(extra_state or {}), "appliedInboxEvents": applied}
    state_hash = _state_without_entry(record["type"], record["id"], merged, entry_id)
    entry = {
        "kind": kind_tag,
        "key": key,
        "signature": signature,
        "mdHash": _hash(content),
        "stateHash": state_hash,
    }
    if summary_status is not None:
        entry["summaryStatus"] = summary_status
    applied[entry_id] = entry
    updates = {**(extra_state or {}), "appliedInboxEvents": applied}
    s_path, s_before, s_after = state_store.prepare_domains(root, record["type"], record["id"], updates)
    changes = []
    if content != before:
        changes.append((path, before, content))
        changes.append((s_path, s_before, s_after, path))
    else:
        changes.append((s_path, s_before, s_after))
    storage.publish_transaction(root, changes)
    revision = state_store.effective_revision(root, record["type"], record["id"], _hash(content), state_bytes=s_after)
    return {"revision": revision, "chain_revision": revision, "replayed": False}


def parse_rule_parts(data):
    lines = data.splitlines(keepends=True)
    end = next((n for n in range(1, len(lines)) if lines[n].rstrip(b"\r\n") in (b"---", b"...")), None)
    if not lines or lines[0].rstrip(b"\r\n") != b"---" or end is None:
        raise ValueError("Проверьте YAML-шапку правила разбора.")
    fields, numbers = {}, {}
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
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()

    def rule_path(self, direction):
        # IDs in older vaults can contain punctuation unsafe in filenames.
        name = direction if re.fullmatch(r"[\w-]{1,90}", direction, re.ASCII) else "_" + _hash(direction.encode())
        return storage.inside_vault(self.root, Path("Settings/Intake") / (name + ".md"))

    def direction(self, direction):
        if not is_single_line(direction):
            raise ValueError("Укажите ID существующего направления.")
        record = storage.read_record(storage.find_record(self.root, direction))
        if record["type"] != "direction" or record["id"] != direction:
            raise ValueError("Укажите ID существующего направления.")
        return record

    def rule(self, record):
        direction = record["id"]
        path = self.rule_path(direction)
        row = {"direction": direction, "title": record["title"], "aliases": record["aliases"],
               "instructions": "", "project_fields": [], "direction_fields": [], "person_visibilities": [],
               "revision": None, "path": None}
        if path.exists():
            data = path.read_bytes()
            row["revision"] = _hash(data)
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

    def rules(self):
        rows = (self.rule(record) for record in storage.direction_headers(self.root))
        return sorted(rows, key=lambda row: (row["title"].casefold(), row["direction"]))

    def save_rule(self, data):
        required = {"direction", "instructions"}
        allowed = required | {"project_fields", "direction_fields", "person_visibilities", "expected_revision"}
        if not isinstance(data, dict) or not required.issubset(data) or data.keys() - allowed:
            raise ValueError("Укажите направление и инструкцию разбора. Разрешения передаются списками.")
        return self.set_rule(**data)

    def set_rule(self, direction, instructions, project_fields=_UNSET, person_visibilities=_UNSET,
                 expected_revision=None, *, direction_fields=_UNSET):
        content = _instructions(instructions)
        with storage.write_lock(self.root):
            record = self.direction(direction)
            path = self.rule_path(direction)
            path.parent.mkdir(exist_ok=True)
            before = path.read_bytes() if path.exists() else None
            if expected_revision != (_hash(before) if before is not None else None):
                raise storage.ConflictError("Правила направления изменились. Перечитайте их.")
            if before is None:
                previous = {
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
                header = "---\n" + "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in fields.items()) + "---\n"
                header = header.encode("utf-8")
            else:
                changes = {k: v for k, v in permissions.items() if previous[k] != v}
                if not changes and content == previous["instructions"]:
                    return self.rule(record)
                header = storage.patch_header(header, {"field_lines": numbers}, changes)
            newline = storage.header_newline(header)
            after = header.rstrip(b"\r\n") + (newline * 2 + newline.join(content.splitlines()) + newline).encode()
            _replace(path, before, after)
            return self.rule(record)

    def _policy(self, action):
        rule = self.rule(self.direction(action.get("direction")))
        if rule.get("error"):
            raise ValueError("У направления нет действующего правила разбора Inbox.")
        if "rule_revision" not in action or action["rule_revision"] != rule["revision"]:
            raise storage.ConflictError("Правила направления изменились. Сверьте фрагмент с текущими правилами.")
        return rule

    def validate_person(self, action):
        rule = self._policy(action)
        if action.get("visibility") not in rule["person_visibilities"]:
            raise ValueError("Правило направления не разрешает такой доступ к факту о человеке.")
        fact_kind = action.get("fact_kind")
        if not isinstance(fact_kind, str) or fact_kind not in KINDS:
            raise ValueError("Укажите вид факта о человеке: role, fact или observation.")

    def apply_project(self, action, source):
        with storage.write_lock(self.root):
            return self.apply_project_locked(action, source)

    def apply_project_event_locked(self, action, source):
        """Store only the reviewed public excerpt from the immutable Inbox original."""
        from ..projects import project_updates
        from ..core.evidence import require_event_date

        project_id, line, quote = action["project"], action["line"], action["quote"]
        if action.get("visibility", "shared") != "shared":
            raise ValueError("События проекта доступны в общем поиске. Выберите общую цитату.")
        original = Inbox(self.root).evidence(source["id"], line)
        if not is_single_line(quote) or quote not in original["text"]:
            raise ValueError("Цитата события не совпадает со строкой оригинала.")
        date = action.get("date")
        if date is not None:
            require_event_date(date, [{"quote": quote}])
        path = storage.find_record(self.root, project_id)
        before = path.read_bytes()
        record, header = storage.parse_record(path, before)
        if record["id"] != project_id or record["type"] != "project":
            raise ValueError("Укажите ID проекта.")
        state_store.apply_revision(self.root, record)
        text = action.get("text") or quote
        summary = action.get("summary")
        event_key = _hash(json.dumps([source["id"], line, quote, project_id]).encode())
        prefix = f"# inbox-event {event_key} ".encode()
        signature = _hash(json.dumps([action["direction"], date, text, summary]).encode())
        result = {"eventId": event_key, "path": path.relative_to(self.root).as_posix()}
        expected = action["expected_revision"]
        replay = _replayed(self.root, record, before, header, "event", event_key, prefix, signature, expected, event=True)
        if replay:
            return {**result, **replay}
        rule = self._policy(action)
        if "event" not in rule["project_fields"]:
            raise ValueError("Правило направления не разрешает сохранять события проекта.")
        if record.get("direction") != rule["direction"]:
            raise ValueError("Проект должен принадлежать выбранному направлению.")
        if record["revision"] != expected:
            raise storage.ConflictError("Проект изменился. Перечитайте карточку и сверьте решение.")
        excerpt = {"id": source["id"], "path": original["path"], "line": line, "quote": quote}
        allow_summary = "summary" in rule["project_fields"]
        body, state, brief_change, entries_state = project_updates.prepare_inbox_update(
            self.root, path, record, source=excerpt, date=date, text=text,
            summary=summary if allow_summary else None,
        )
        if summary and not allow_summary:
            state = "not_permitted"
        extra_state = {}
        if entries_state is not None:
            extra_state["entries"] = entries_state
        if brief_change is not None:
            extra_state["briefHistory"] = project_updates.next_brief_history(self.root, record, brief_change)
        stored = _save_marked_state(
            self.root, path, record, before, header + body.encode("utf-8"),
            "event", event_key, signature, summary_status=state, extra_state=extra_state or None,
        )
        return {**result, "summaryStatus": state, **stored}

    def apply_direction_event_locked(self, action, source):
        """Store a reviewed public event or desk item directly on a direction card."""
        from ..projects import project_updates
        from ..core.evidence import require_event_date

        kind = action.get("kind")
        if kind not in ("direction_event", "direction_desk"):
            raise ValueError("Укажите действие direction_event или direction_desk.")
        direction_id, line, quote = action["direction"], action["line"], action["quote"]
        if action.get("visibility", "shared") != "shared":
            raise ValueError("События и пункты «На столе» направления доступны в общем поиске. Выберите общую цитату.")
        original = Inbox(self.root).evidence(source["id"], line)
        if not is_single_line(quote) or quote not in original["text"]:
            raise ValueError("Цитата события не совпадает со строкой оригинала.")
        date = action.get("date")
        if date is not None:
            require_event_date(date, [{"quote": quote}])
        path = storage.find_record(self.root, direction_id)
        before = path.read_bytes()
        record, header = storage.parse_record(path, before)
        if record["id"] != direction_id or record["type"] != "direction":
            raise ValueError("Укажите ID направления.")
        state_store.apply_revision(self.root, record)
        is_desk = kind == "direction_desk"
        text = action.get("text") or quote
        summary = None if is_desk else action.get("summary")
        event_key = _hash(json.dumps([source["id"], line, quote, direction_id, kind]).encode())
        prefix = f"# inbox-event {event_key} ".encode()
        signature = _hash(json.dumps([direction_id, kind, date, text, summary]).encode())
        result = {"eventId": event_key, "path": path.relative_to(self.root).as_posix()}
        expected = action["expected_revision"]
        replay = _replayed(self.root, record, before, header, "event", event_key, prefix, signature, expected, event=True)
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
        excerpt = {"id": source["id"], "path": original["path"], "line": line, "quote": quote}
        if is_desk:
            body, state, brief_change, entries_state = project_updates.prepare_inbox_update(
                self.root, path, record, source=excerpt, date=date, desk=text,
            )
        else:
            allow_summary = "summary" in rule["direction_fields"]
            body, state, brief_change, entries_state = project_updates.prepare_inbox_update(
                self.root, path, record, source=excerpt, date=date, text=text,
                summary=summary if allow_summary else None,
            )
            if summary and not allow_summary:
                state = "not_permitted"
        extra_state = {}
        if entries_state is not None:
            extra_state["entries"] = entries_state
        if brief_change is not None:
            extra_state["briefHistory"] = project_updates.next_brief_history(self.root, record, brief_change)
        stored = _save_marked_state(
            self.root, path, record, before, header + body.encode("utf-8"),
            "event", event_key, signature, summary_status=state, extra_state=extra_state or None,
        )
        return {**result, "summaryStatus": state, **stored}

    def apply_direction_locked(self, action, source, *, clarification=None):
        """Update next_step on a direction card under the vault write lock."""
        from ..projects.project_updates import append_field_change
        field = action.get("field")
        if field != "next_step" or action.get("visibility", "shared") != "shared":
            raise ValueError("Для направления из Inbox можно обновлять только общедоступное поле next_step.")
        direction_id, value = action.get("direction"), action.get("value")
        quote, line = action.get("quote"), action.get("line")
        if not is_single_line(direction_id) or not is_single_line(value) or not is_single_line(quote) or value not in quote:
            raise ValueError("Значение поля направления должно дословно входить в цитату.")
        if type(line) is not int or line < 1:
            raise ValueError("Укажите номер строки оригинала.")
        source_id = source["id"] if isinstance(source, dict) else source
        evidence = Inbox(self.root).evidence(source_id, line)
        if quote not in evidence["text"]:
            raise ValueError("Цитата не совпадает со строкой оригинала.")
        path = storage.find_record(self.root, direction_id)
        before = path.read_bytes()
        record, header = storage.parse_record(path, before)
        if record["id"] != direction_id or record["type"] != "direction":
            raise ValueError("Укажите ID направления.")
        state_store.apply_revision(self.root, record)
        key = _hash(json.dumps([source_id, line, direction_id, "direction", field]).encode())
        prefix = f"# inbox-change {key} ".encode()
        signature = _hash(value.encode())
        result = {"direction": direction_id, "field": field, "value": value,
                  "path": path.relative_to(self.root).as_posix(),
                  "line": line, "source": {"id": source_id, "path": evidence["path"]}}
        replay = _replayed(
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
        return {**result, **_save_marked_state(self.root, path, record, before, content, "change", key, signature)}

    def apply_project_locked(self, action, source, *, clarification=None):
        """Caller holds the vault write lock, including while checking the rule revision."""
        from ..projects.project_updates import append_field_change
        field = action.get("field")
        if field not in storage.STATE_FIELDS or action.get("visibility", "shared") != "shared":
            raise ValueError("Укажите общедоступное поле проекта.")
        project_id, value = action.get("project"), action.get("value")
        quote, line = action.get("quote"), action.get("line")
        if not is_single_line(project_id) or not is_single_line(value) or not is_single_line(quote) or value not in quote:
            raise ValueError("Значение поля проекта должно дословно входить в цитату.")
        if type(line) is not int or line < 1:
            raise ValueError("Укажите номер строки оригинала.")
        source_id = source["id"] if isinstance(source, dict) else source
        evidence = Inbox(self.root).evidence(source_id, line)
        if quote not in evidence["text"]:
            raise ValueError("Цитата не совпадает со строкой оригинала.")
        path = storage.find_record(self.root, project_id)
        before = path.read_bytes()
        record, header = storage.parse_record(path, before)
        if record["id"] != project_id or record["type"] != "project":
            raise ValueError("Укажите ID проекта.")
        state_store.apply_revision(self.root, record)
        key = _hash(json.dumps([source_id, line, action.get("direction"), project_id, field]).encode())
        prefix = f"# inbox-change {key} ".encode()
        signature = _hash(value.encode())
        result = {"project": project_id, "field": field, "value": value, "path": path.relative_to(self.root).as_posix(),
                  "line": line, "source": {"id": source_id, "path": evidence["path"]}}
        replay = _replayed(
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
        return {**result, **_save_marked_state(self.root, path, record, before, content, "change", key, signature)}

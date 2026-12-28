"""Owner-authored Inbox rules and source-backed updates to shared project fields."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from ..core import state_store, storage
from ..core.originals import bytes_digest
from ..core.types import IntakeStepError
from ..core.intake_rules import (
    DEFAULT_DIRECTION_FIELDS, DEFAULT_PROJECT_FIELDS, IntakeRules, direction_permissions, validate_permissions,
    parse_rule_parts as parse_rule_parts, project_permissions, validate_instructions,
)
from .inbox import Inbox, KINDS, VISIBILITY
from .inbox_core import StepConflictError
from .event_sources import event_sources, verify_event_visibility
from .inbox_markers import (
    legacy_applied_inbox_events as legacy_applied_inbox_events,
    replayed, save_marked_state, validate_applied_inbox_events as validate_applied_inbox_events,
)
from ..core.storage import markdown_label as _label, markdown_link as _link, replace_bytes as _replace
from ..people.api import is_single_line
from ..project_records.api import append_field_change, next_brief_history, prepare_inbox_update


_UNSET = object()
_LABELS = {"status": "Статус", "due": "Срок", "next_step": "Следующий шаг"}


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


def _find_record(root: Path, identifier: str) -> Path:
    try:
        return storage.find_record(root, identifier)
    except FileNotFoundError as error:
        raise IntakeStepError(str(error), reason_code="invalid_target_link") from error


def _action_visibility_details(source: Mapping[str, str] | str, action: Mapping[str, Any]) -> dict[str, Any]:
    source_id = source["id"] if isinstance(source, Mapping) else source
    line = action.get("line")
    details: dict[str, Any] = {"blockedBy": {"kind": "action_visibility"}}
    if isinstance(source_id, str) and type(line) is int:
        details["blockedSource"] = {"role": "primary", "sourceIndex": 0, "sourceId": source_id, "line": line}
    return details


def _resolve_event_sources(
    root: Path, source: Mapping[str, str], action: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if action.get("personal") or action.get("skip") or action.get("visibility", "shared") != "shared":
        raise StepConflictError(
            "Личную или явно пропущенную строку нельзя использовать в общей истории.",
            reason_code="source_restricted",
            mask_reason=True,
            details=_action_visibility_details(source, action),
        )
    try:
        return event_sources(root, source, action)
    except StepConflictError:
        raise
    except storage.ConflictError as error:
        raise StepConflictError(str(error), reason_code="source_restricted", mask_reason=True) from error
    except ValueError as error:
        try:
            original = Inbox(root).evidence(source["id"], action["line"])
        except FileNotFoundError as missing:
            raise IntakeStepError(str(missing), reason_code="storage_error", mask_reason=True) from missing
        except ValueError as line_err:
            raise IntakeStepError(str(line_err), reason_code="invalid_quote") from line_err
        quote = action.get("quote")
        if not isinstance(quote, str) or not quote.strip() or quote not in original["text"]:
            raise IntakeStepError(str(error), reason_code="invalid_quote") from error
        has_date_args = any(
            action.get(k) is not None for k in ("date", "date_basis", "reported_on", "reported_basis")
        )
        if not has_date_args:
            raise IntakeStepError(str(error), reason_code="invalid_target_link") from error
        if action.get("sources"):
            without_dates = {
                k: v for k, v in action.items()
                if k not in ("date", "date_basis", "reported_on", "reported_basis")
            }
            try:
                event_sources(root, source, without_dates)
            except StepConflictError:
                raise
            except ValueError as src_err:
                if action.get("date_basis") is None:
                    raise IntakeStepError(str(src_err), reason_code="invalid_target_link") from src_err
        raise IntakeStepError(str(error), reason_code="unconfirmed_date") from error


class Routing(IntakeRules):
    def save_rule(self, data: Mapping[str, Any]) -> dict[str, Any]:
        required = {"direction", "instructions"}
        allowed = required | {
            "project_fields", "direction_fields", "person_visibilities",
            "expected_revision", "allow_zero_without_data",
        }
        if not isinstance(data, dict) or not required.issubset(data) or data.keys() - allowed:
            raise ValueError("Укажите направление и инструкцию разбора. Разрешения передаются списками.")
        return self.set_rule(**data)

    def set_rule(
        self, direction: str, instructions: str, project_fields: object = _UNSET, person_visibilities: object = _UNSET,
        expected_revision: str | None = None, *, direction_fields: object = _UNSET,
        allow_zero_without_data: object = _UNSET,
    ) -> dict[str, Any]:
        content = validate_instructions(instructions)
        if allow_zero_without_data is not _UNSET and type(allow_zero_without_data) is not bool:
            raise ValueError("Для allow_zero_without_data укажите логическое значение.")
        with storage.write_lock(self.root):
            record = self.direction(direction)
            path = self.rule_path(direction)
            path.parent.mkdir(exist_ok=True)
            before = path.read_bytes() if path.exists() else None
            if expected_revision != (bytes_digest(before) if before is not None else None):
                raise storage.ConflictError("Правила направления изменились. Перечитайте их.")
            if before is None:
                previous: dict[str, Any] = {
                    "project_fields": list(DEFAULT_PROJECT_FIELDS),
                    "direction_fields": list(DEFAULT_DIRECTION_FIELDS),
                    "person_visibilities": [],
                    "allow_zero_without_data": False,
                }
            else:
                previous, header, numbers = parse_rule_parts(before)
                if previous["direction"] != direction:
                    raise storage.ConflictError("Сверьте владельца файла правила в Markdown.")
            permissions: dict[str, Any] = {
                "project_fields": previous["project_fields"] if project_fields is _UNSET else project_permissions(project_fields),
                "direction_fields": previous["direction_fields"] if direction_fields is _UNSET else direction_permissions(direction_fields),
                "person_visibilities": previous["person_visibilities"] if person_visibilities is _UNSET
                                       else validate_permissions(person_visibilities, VISIBILITY),
                "allow_zero_without_data": (
                    previous["allow_zero_without_data"]
                    if allow_zero_without_data is _UNSET
                    else allow_zero_without_data
                ),
            }
            if before is None:
                fields: dict[str, Any] = {
                    "direction": direction,
                    "project_fields": permissions["project_fields"],
                    "direction_fields": permissions["direction_fields"],
                    "person_visibilities": permissions["person_visibilities"],
                }
                if permissions["allow_zero_without_data"] is True:
                    fields["allow_zero_without_data"] = True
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
        try:
            dir_rec = self.direction(action.get("direction", ""))
        except (ValueError, FileNotFoundError) as error:
            raise IntakeStepError(str(error), reason_code="invalid_target_link") from error
        rule = self.rule(dir_rec)
        if rule.get("error"):
            raise IntakeStepError("У направления нет действующего правила разбора Inbox.", reason_code="rule_conflict")
        if "rule_revision" not in action or action["rule_revision"] != rule["revision"]:
            raise StepConflictError(
                "Правила направления изменились. Сверьте фрагмент с текущими правилами.",
                reason_code="rule_conflict",
            )
        return rule

    def validate_person(self, action: Mapping[str, Any]) -> None:
        rule = self._policy(action)
        if action.get("personal") and action.get("visibility") != "personal":
            raise IntakeStepError("Для личного факта укажите личную видимость.", reason_code="invalid_value")
        if action.get("visibility") not in rule["person_visibilities"]:
            raise IntakeStepError(
                "Правило направления не разрешает такой доступ к факту о человеке.",
                reason_code="rule_conflict",
            )
        fact_kind = action.get("fact_kind")
        if not isinstance(fact_kind, str) or fact_kind not in KINDS:
            raise IntakeStepError("Укажите вид факта о человеке: role, fact или observation.", reason_code="invalid_value")

    def apply_project(self, action: Mapping[str, Any], source: dict[str, str] | str) -> dict[str, Any]:
        with storage.write_lock(self.root):
            return self.apply_project_locked(action, source)

    def apply_project_event_locked(self, action: Mapping[str, Any], source: Mapping[str, str]) -> dict[str, Any]:
        """Store only the reviewed public excerpt from the immutable Inbox original."""
        project_id, line, quote = action["project"], action["line"], action["quote"]
        if action.get("visibility", "shared") != "shared":
            raise StepConflictError(
                "События проекта доступны в общем поиске. Выберите общую цитату.",
                reason_code="source_restricted",
                mask_reason=True,
                details=_action_visibility_details(source, action),
            )
        refs, date_info = _resolve_event_sources(self.root, source, action)
        date = action.get("date")
        path = _find_record(self.root, project_id)
        before = path.read_bytes()
        record, header = storage.parse_record(path, before)
        if record["id"] != project_id or record["type"] != "project":
            raise IntakeStepError("Укажите ID проекта.", reason_code="invalid_target_link")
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
            raise IntakeStepError("Правило направления не разрешает сохранять события проекта.", reason_code="rule_conflict")
        if record.get("direction") != rule["direction"]:
            raise IntakeStepError("Проект должен принадлежать выбранному направлению.", reason_code="invalid_target_link")
        if record["revision"] != expected:
            raise StepConflictError(
                "Проект изменился. Перечитайте карточку и сверьте решение.",
                reason_code="revision_conflict",
            )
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
            raise IntakeStepError("Укажите действие direction_event или direction_desk.", reason_code="invalid_value")
        direction_id, line, quote = action["direction"], action["line"], action["quote"]
        if action.get("visibility", "shared") != "shared":
            raise StepConflictError(
                "События и пункты «На столе» направления доступны в общем поиске. Выберите общую цитату.",
                reason_code="source_restricted",
                mask_reason=True,
                details=_action_visibility_details(source, action),
            )
        refs, date_info = _resolve_event_sources(self.root, source, action)
        date = action.get("date")
        path = _find_record(self.root, direction_id)
        before = path.read_bytes()
        record, header = storage.parse_record(path, before)
        if record["id"] != direction_id or record["type"] != "direction":
            raise IntakeStepError("Укажите ID направления.", reason_code="invalid_target_link")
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
                raise IntakeStepError("Правило направления не разрешает добавлять пункты «На столе».", reason_code="rule_conflict")
        elif "event" not in rule["direction_fields"]:
            raise IntakeStepError("Правило направления не разрешает сохранять события направления.", reason_code="rule_conflict")
        if record["revision"] != expected:
            raise StepConflictError(
                "Направление изменилось. Перечитайте карточку и сверьте решение.",
                reason_code="revision_conflict",
            )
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
        del clarification
        field = action.get("field")
        if action.get("personal") or action.get("visibility", "shared") != "shared":
            raise StepConflictError(
                "Для направления из Inbox можно обновлять только общедоступное поле next_step.",
                reason_code="source_restricted",
                mask_reason=True,
                details=_action_visibility_details(source, action),
            )
        if field != "next_step":
            raise IntakeStepError(
                "Для направления из Inbox можно обновлять только общедоступное поле next_step.",
                reason_code="invalid_value",
            )
        direction_id, value = action.get("direction"), action.get("value")
        quote, line = action.get("quote"), action.get("line")
        if (not isinstance(direction_id, str) or not isinstance(value, str) or not isinstance(quote, str)
                or not is_single_line(direction_id) or not is_single_line(value) or not is_single_line(quote)):
            raise IntakeStepError("Укажите направление, значение и цитату одной строкой.", reason_code="invalid_value")
        if type(line) is not int or line < 1:
            raise IntakeStepError("Укажите номер строки оригинала.", reason_code="invalid_quote")
        source_id = source["id"] if isinstance(source, dict) else source
        try:
            evidence = Inbox(self.root).evidence(source_id, line)
        except storage.ConflictError:
            raise
        except FileNotFoundError as error:
            raise IntakeStepError(str(error), reason_code="storage_error", mask_reason=True) from error
        except ValueError as error:
            raise IntakeStepError(str(error), reason_code="invalid_quote") from error
        if quote not in evidence["text"]:
            raise IntakeStepError("Цитата не совпадает со строкой оригинала.", reason_code="invalid_quote")
        if value not in quote:
            raise IntakeStepError("Значение поля направления должно дословно входить в цитату.", reason_code="invalid_value")
        try:
            verify_event_visibility(self.root, [{"path": evidence["path"], "id": source_id, "line": line, "quote": quote}])
        except StepConflictError:
            raise
        except storage.ConflictError as error:
            raise StepConflictError(str(error), reason_code="source_restricted", mask_reason=True) from error
        path = _find_record(self.root, direction_id)
        before = path.read_bytes()
        record, header = storage.parse_record(path, before)
        if record["id"] != direction_id or record["type"] != "direction":
            raise IntakeStepError("Укажите ID направления.", reason_code="invalid_target_link")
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
        rule = self._policy(action)
        if field not in rule["direction_fields"]:
            raise IntakeStepError(
                "Правило направления не разрешает запись в «Следующий шаг» направления.",
                reason_code="rule_conflict",
            )
        if record["revision"] != action.get("expected_revision"):
            raise StepConflictError(
                "Направление изменилось. Перечитайте карточку и сверьте решение.",
                reason_code="revision_conflict",
            )
        old = storage.editable_scalar(record, header, field)
        header = storage.patch_header(header, record, {} if old == value else {field: value})
        newline = storage.header_newline(header)
        original = self.root / evidence["path"]
        link = _link(f"Источник, строка {line}", original, path.parent)
        old_text = f" (прежде — {_label(old)})" if old and old != value else ""
        entry = f"- {_LABELS[field]} — {_label(value)}{old_text}. {link}"
        if not header.endswith((b"\r", b"\n")):
            header += newline.encode()
        content = header + append_field_change(record["body"], entry, newline).encode()
        return {**result, **save_marked_state(self.root, path, record, before, content, "change", key, signature)}

    def apply_project_locked(
        self, action: Mapping[str, Any], source: dict[str, str] | str, *, clarification: str | None = None,
    ) -> dict[str, Any]:
        """Caller holds the vault write lock, including while checking the rule revision."""
        del clarification
        field = action.get("field")
        if action.get("personal") or action.get("visibility", "shared") != "shared":
            raise StepConflictError(
                "Укажите общедоступное поле проекта.",
                reason_code="source_restricted",
                mask_reason=True,
                details=_action_visibility_details(source, action),
            )
        if field not in storage.STATE_FIELDS:
            raise IntakeStepError("Укажите общедоступное поле проекта.", reason_code="invalid_value")
        project_id, value = action.get("project"), action.get("value")
        quote, line = action.get("quote"), action.get("line")
        if (not isinstance(project_id, str) or not isinstance(value, str) or not isinstance(quote, str)
                or not is_single_line(project_id) or not is_single_line(value) or not is_single_line(quote)):
            raise IntakeStepError("Укажите проект, значение и цитату одной строкой.", reason_code="invalid_value")
        if type(line) is not int or line < 1:
            raise IntakeStepError("Укажите номер строки оригинала.", reason_code="invalid_quote")
        source_id = source["id"] if isinstance(source, dict) else source
        try:
            evidence = Inbox(self.root).evidence(source_id, line)
        except storage.ConflictError:
            raise
        except FileNotFoundError as error:
            raise IntakeStepError(str(error), reason_code="storage_error", mask_reason=True) from error
        except ValueError as error:
            raise IntakeStepError(str(error), reason_code="invalid_quote") from error
        if quote not in evidence["text"]:
            raise IntakeStepError("Цитата не совпадает со строкой оригинала.", reason_code="invalid_quote")
        if value not in quote:
            raise IntakeStepError("Значение поля проекта должно дословно входить в цитату.", reason_code="invalid_value")
        try:
            verify_event_visibility(self.root, [{"path": evidence["path"], "id": source_id, "line": line, "quote": quote}])
        except StepConflictError:
            raise
        except storage.ConflictError as error:
            raise StepConflictError(str(error), reason_code="source_restricted", mask_reason=True) from error
        path = _find_record(self.root, project_id)
        before = path.read_bytes()
        record, header = storage.parse_record(path, before)
        if record["id"] != project_id or record["type"] != "project":
            raise IntakeStepError("Укажите ID проекта.", reason_code="invalid_target_link")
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
        rule = self._policy(action)
        if field not in rule["project_fields"]:
            raise IntakeStepError(
                "Правило направления не разрешает запись в это общее поле проекта.",
                reason_code="rule_conflict",
            )
        if record["direction"] != rule["direction"]:
            raise IntakeStepError("Проект должен принадлежать выбранному направлению.", reason_code="invalid_target_link")
        if record["revision"] != action.get("expected_revision"):
            raise StepConflictError(
                "Проект изменился. Перечитайте карточку и сверьте решение.",
                reason_code="revision_conflict",
            )
        old = storage.editable_scalar(record, header, field)
        try:
            storage.validate_project_dates("project", record, {field: value})
        except ValueError as error:
            raise IntakeStepError(str(error), reason_code="invalid_value") from error
        header = storage.patch_header(header, record, {} if old == value else {field: value})
        newline = storage.header_newline(header)
        original = self.root / evidence["path"]
        link = _link(f"Источник, строка {line}", original, path.parent)
        old_text = f" (прежде — {_label(old)})" if old and old != value else ""
        entry = f"- {_LABELS[field]} — {_label(value)}{old_text}. {link}"
        if not header.endswith((b"\r", b"\n")):
            header += newline.encode()
        content = header + append_field_change(record["body"], entry, newline).encode()
        return {**result, **save_marked_state(self.root, path, record, before, content, "change", key, signature)}

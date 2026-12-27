"""Sourced briefs and journals belonging to individual Gantt groups and their snapshots."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping
from urllib.parse import quote, unquote

from ..core import brief, plan_transaction, state_store, storage
from ..okr.api import KeyResults, manual_wording, visible_snapshot
from ..work.api import CardEntry, ENTRY_KINDS, GroupEntry, closed_metadata, frozen_rows, group_title, outline
from .gantt_core import empty_brief, prepare_history, row_fields, write_entry
from .gantt_group_cards import group_entry, iter_group_entries

_KINDS = {"plan", "objective", "key_result", "group"}
_PREFIX = "gantt-group:"


def _arguments(kind: str, identifier: str, limit: int, offset: int) -> None:
    if not isinstance(kind, str) or kind not in _KINDS or not isinstance(identifier, str) or not identifier:
        raise ValueError("Укажите вид и ID выбранной строки Ганта.")
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы от 1 до 100 и неотрицательное смещение.")


def _fields(record: Mapping[str, Any], *, root: Path | None = None) -> dict[str, Any]:
    return row_fields(record, all_entries=True, all_history=True, with_lines=True, root=root)


def _updated(fields: Mapping[str, Any]) -> str | None:
    # Native edits in Obsidian have no verified time. The file mtime also covers unrelated changes.
    if any(item["manual"] and not item["updated"] for item in [fields["brief"], *fields["latest"]]):
        return None
    changes = fields["history"]
    return changes[0]["updated"] if changes else None


def _display(fields: Mapping[str, Any], *, offset: int, limit: int, manual: bool = False) -> dict[str, Any]:
    events = (item for item in fields["latest"] if (item["manual"] if manual else not item.get("deleted")))
    page = brief.page(events, limit, offset)
    return {"brief": fields["brief"] if not manual or fields["brief"]["manual"] else None,
            "updated": _updated(fields), "latest": page["items"], "latestTotal": page["total"],
            "historyTotal": fields["historyTotal"], "offset": offset, "limit": limit, "truncated": page["truncated"]}


def _metadata(
    root: Path, kind: str, identifier: str, plan_id: str | None, path: Path, record: Mapping[str, Any],
    *, stored: bool = True,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": identifier, "kind": kind, "planId": plan_id, "title": record["title"],
        "path": path.relative_to(root).as_posix(), "revision": record["revision"],
    }
    if kind == "group" and stored and record.get("id"):
        out["cardId"] = str(record["id"])
    return out


class GanttGroups:
    def __init__(self, root: str | Path) -> None:
        self.okr = KeyResults(root)
        self.planning = self.okr.planning
        self.root = self.planning.root

    def _objective_entry(self, goal: Mapping[str, Any]) -> GroupEntry:
        path = storage.inside_vault(self.root, goal["path"])
        data = path.read_bytes()
        record, header = storage.parse_record(path, data, kinds=("objective",), optional_scalars=("plan_id",))
        state_store.apply_revision(self.root, record)
        if record["revision"] != goal["revision"]:
            raise storage.ConflictError("Цель изменилась. Перечитайте строку.")
        return path, data, record, header

    def _plan(self, plan_id: str | None, kind: str) -> CardEntry | None:
        if plan_id is not None:
            return self.planning.find("plan", plan_id)
        if kind != "key_result":
            raise ValueError("Укажите план для выбранной строки.")
        return None

    def _active_entry(self, plan_entry: CardEntry | None, kind: str, identifier: str) -> GroupEntry:
        if plan_entry is None:
            return self.okr.standalone_entry(identifier)
        plan_id = plan_entry[2]["id"]
        if kind == "plan":
            if identifier == plan_id:
                return plan_entry
        elif kind == "group":
            return group_entry(self.planning, plan_entry, identifier)
        else:
            goals = {item["id"]: item for item in self.okr.iter_objectives({plan_id})}
            if kind == "objective" and identifier in goals:
                return self._objective_entry(goals[identifier])
            if kind == "key_result":
                matches = [entry for entry in self.okr.entries(goals) if entry[2]["id"] == identifier]
                if matches:
                    return matches[0]
        raise FileNotFoundError("Эта строка не входит в выбранный план.")

    def _members(
        self, plan_entry: CardEntry, *, pending_groups: dict[str, dict[str, Any]] | None = None,
    ) -> Iterator[tuple[str, str, GroupEntry]]:
        plan_id = plan_entry[2]["id"]
        yield "plan", plan_id, plan_entry
        goals = {item["id"]: item for item in self.okr.iter_objectives({plan_id})}
        for identifier, goal in goals.items():
            yield "objective", identifier, self._objective_entry(goal)
        if goals:
            for entry in self.okr.entries(goals):
                yield "key_result", entry[2]["id"], entry
        groups = list(iter_group_entries(self.planning, plan_entry))
        if pending_groups is not None:
            for identifier, entry in groups:
                row = self._pending_row(plan_id, "group", identifier, entry)
                if row:
                    pending_groups[identifier] = row
            groups = [(key, entry) for key, entry in groups if key in pending_groups]
        if groups:
            board = self.okr.board(plan_id)
            outside = any(row["kind"] == "outside" for row in outline(board))
            for identifier, entry in groups:
                try:
                    group_title(identifier, board["items"], outside)
                except FileNotFoundError:
                    continue
                yield "group", identifier, entry

    def _contents(self, plan_entry: CardEntry | None, kind: str, identifier: str) -> tuple[dict[str, Any], dict[str, Any]]:
        if plan_entry is None:
            target, _, record, _ = self._active_entry(None, kind, identifier)
            identity = _metadata(self.root, kind, identifier, None, target, record)
            return {**identity, "readOnly": False, "stored": True}, _fields(record, root=self.root)
        path, _, plan, _ = plan_entry
        plan_id = plan["id"]
        closed = closed_metadata(plan)
        if closed is None:
            target, data, record, _ = self._active_entry(plan_entry, kind, identifier)
            stored = data is not None
            return {**_metadata(self.root, kind, identifier, plan_id, target, record, stored=stored), "readOnly": False, "stored": stored}, _fields(record, root=self.root)
        rows = frozen_rows(plan, closed)
        goals = (closed.get("okr") or {}).get("objectives", [])
        # Validate membership against the sealed plan even if the source card was renamed or removed.
        if kind == "group":
            outside = identifier == "outside" and any(item["kind"] == "outside" for item in outline({"items": rows, "objectives": goals}))
            title = group_title(identifier, rows, outside)
        elif kind == "plan" and plan_id == identifier:
            title = closed["title"]
        else:
            candidates: list[dict[str, Any]] = []
            if kind == "objective":
                candidates = goals
            elif kind == "key_result":
                candidates = [kr for goal in goals for kr in goal["results"]]
            title = next((item["title"] for item in candidates if item["id"] == identifier), "")
        if not title:
            raise FileNotFoundError("В снимке плана нет выбранной строки.")
        saved = closed.get("groupJournals", {}).get(kind, {}).get(identifier)
        identity = {"id": identifier, "kind": kind, "planId": plan_id, "title": title,
                    "revision": closed["revision"], "path": path.relative_to(self.root).as_posix(), "readOnly": True, "stored": True}
        if saved and saved.get("textPath"):
            identity["textPath"] = saved["textPath"]
        return identity, saved or {"brief": empty_brief(), "latest": [], "history": [], "historyTotal": 0}

    def detail(
        self, plan_id: str | None, kind: str, identifier: str, *, limit: int = 5, offset: int = 0, manual: bool = False,
    ) -> dict[str, Any]:
        _arguments(kind, identifier, limit, offset)
        with storage.vault_lock(self.root, write=False):
            entry = self._plan(plan_id, kind)
            identity, fields = self._contents(entry, kind, identifier)
            return {**identity, **visible_snapshot(self.root, _display(fields, offset=offset, limit=limit, manual=manual))}

    def history(self, plan_id: str | None, kind: str, identifier: str, *, limit: int = 5, offset: int = 0) -> dict[str, Any]:
        _arguments(kind, identifier, limit, offset)
        with storage.vault_lock(self.root, write=False):
            entry = self._plan(plan_id, kind)
            identity, fields = self._contents(entry, kind, identifier)
            return {**identity, "updated": _updated(fields), **visible_snapshot(self.root, brief.page(fields["history"], limit, offset)), "limit": limit, "offset": offset}

    def edit(
        self, plan_id: str | None, kind: str, identifier: str, data: dict[str, Any], *,
        accepted_manual_revision: str | None = None, distinct: bool = False,
    ) -> dict[str, Any]:
        _arguments(kind, identifier, 5, 0)
        if not isinstance(data, dict) or data.get("field") not in ("brief", "latest") or data.get("actor") not in ("manual", "ai"):
            raise ValueError("Укажите поле brief или latest и автора manual или ai.")
        if data.get("entryKind") is not None:
            if data.get("field") != "latest":
                raise ValueError("Тип события entryKind допустим только для поля latest.")
            if not isinstance(data["entryKind"], str) or data["entryKind"] not in ENTRY_KINDS:
                raise ValueError("Укажите тип события entryKind: update, outcome или maintenance.")
        if (data["actor"] == "ai" and data["field"] == "latest" and data.get("entryId") is None and "date" not in data):
            raise ValueError("Укажите подтверждённую дату события или явно передайте date=null для события без даты.")
        if isinstance(data.get("text"), str) and re.search(r"<!--\s*/?(?:plan-|okr-|task-id:|task-readiness:)", data["text"]):
            raise ValueError("Текст строки не может содержать служебные метки плана или OKR.")
        with storage.write_lock(self.root):
            plan = self._plan(plan_id, kind)
            if plan is not None and closed_metadata(plan[2]) is not None:
                raise storage.ConflictError("Закрытый план доступен только для чтения.")
            path, before, record, header = self._active_entry(plan, kind, identifier)
            if record["revision"] != data.get("revision"):
                raise storage.ConflictError("Строка изменилась. Перечитайте её перед сохранением.")
            if accepted_manual_revision is not None and (accepted_manual_revision != record["revision"] or data["actor"] != "ai"):
                raise storage.ConflictError("Согласие владельца должно относиться к текущей версии текста.")
            lines = record["body"].splitlines(keepends=True)
            newline = storage.header_newline(header)
            updated = datetime.now(timezone.utc).isoformat(timespec="microseconds")
            state_out: dict[str, Any] = {}
            change = write_entry(self.root, path, data, lines, newline, updated, accepted_manual_revision,
                                 record=record, state_out=state_out, distinct=distinct)
            if change is not None:
                if data["actor"] == "ai" and data["field"] == "brief" and change["after"] != change["before"]:
                    from .gantt_brief_format import validate_group_brief
                    validate_group_brief(change["after"])
                history_entry = {**change, "field": data["field"], "actor": data["actor"], "updated": updated}
                s_path, s_before, s_after = prepare_history(
                    self.root, record, lines, history_entry, gantt_entries=state_out.get("ganttEntries")
                )
                after = header + "".join(lines).encode()
                saved, _ = storage.parse_record(path, after, kinds=(record["type"],))
                if plan is None or path != plan[0]:
                    if plan is not None and plan[0].read_bytes() != plan[1]:
                        raise storage.ConflictError("План изменился. Перечитайте строку перед сохранением.")
                    # Markdown editors can move an objective to another period, change a group’s membership
                    # or rename its file while this process holds the application lock.
                    checked = self._active_entry(plan, kind, identifier)
                    if checked[0] != path or checked[2]["revision"] != record["revision"]:
                        raise storage.ConflictError("Строка изменилась. Перечитайте её перед сохранением.")
                plan_transaction.publish(self.root, [(path, before, after), (s_path, s_before, s_after, path)])
                state_store.apply_revision(self.root, saved, state_bytes=s_after)
                values = _fields(saved, root=self.root)
                record = saved
            else:
                values = _fields(record, root=self.root)
            stored = before is not None or change is not None
            result = _metadata(self.root, kind, identifier, plan_id, path, record, stored=stored)
            return {**result, "readOnly": False, "stored": stored,
                    **visible_snapshot(self.root, _display(values, limit=5, offset=0))}

    def snapshot(self, plan_entry: CardEntry) -> dict[str, Any]:
        journals: dict[str, dict[str, Any]] = {}
        for kind, identifier, entry in self._members(plan_entry):
            values = _fields(entry[2], root=self.root)
            if values["brief"]["manual"] or values["brief"]["text"] or values["latest"] or values["history"]:
                # Only the sealed plan is a stable source location after the cycle closes.
                fields = {key: value for key, value in values.items() if key != "latestTotal"}
                fields["textPath"] = entry[0].relative_to(self.root).as_posix()
                fields["brief"].pop("line", None)
                for row in (*fields["latest"], *fields["history"]):
                    row.pop("line", None)
                journals.setdefault(kind, {})[identifier] = fields
        return journals

    def _receipt(self, plan_id: str, kind: str, identifier: str) -> Path:
        key = hashlib.sha256(json.dumps([plan_id, kind, identifier], ensure_ascii=False).encode()).hexdigest()
        return storage.inside_vault(self.root, f"Settings/Reviews/GanttGroups/{key}.txt")

    def _manual_decisions(self, plan_id: str, kind: str, identifier: str) -> list[list[str]]:
        if not plan_id or kind == "group":
            return []
        state: Mapping[str, Any] = state_store.read_state(self.root, "plan", plan_id) or {}
        events: list[dict[str, Any]] = []
        if kind == "plan":
            events = list(state.get("resultTransfers", []))
        elif kind in ("objective", "key_result"):
            key = ("result/" if kind == "key_result" else "objective/") + identifier
            events = list(state.get("outcomeHistory", {}).get(key, []))
            if kind == "objective":
                events += [entry for entry in state.get("ganttReports", {}).get("fragments", [])
                           if entry.get("objectiveId") == identifier]
        # Never put private quotes or briefing text in the queue. The selected operation
        # revalidates the evidence when the agent follows the row.
        return [["decision", hashlib.sha256(json.dumps(e, sort_keys=True).encode()).hexdigest()]
                for e in events if e.get("recordedBy", e.get("actor")) == "manual"]

    def _review_state(
        self, plan_id: str, kind: str, identifier: str, record: Mapping[str, Any],
    ) -> tuple[str, str | None, int, list[tuple[int, str]]]:
        fields = _fields(record, root=self.root)
        entries = [("brief", fields["brief"]), *(("latest", item) for item in fields["latest"])]
        decisions = []
        for field, item in entries:
            if item["manual"]:
                refs = sorted((s["id"], s["ref"], s["quote"]) for s in item["sources"])
                decisions.append([field, item.get("id"), item.get("date"), item["text"], refs, bool(item.get("deleted"))])
        wording = manual_wording(record, root=self.root)
        decisions.extend(["wording", text] for _, text in wording)
        decisions.extend(self._manual_decisions(plan_id, kind, identifier))
        receipt = self._receipt(plan_id, kind, identifier)
        previous = receipt.read_text(encoding="ascii").strip() if receipt.exists() else None
        key = [plan_id, kind, identifier, decisions]
        digest = hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()
        token = _PREFIX + quote(plan_id, safe="") + ":" + kind + ":" + digest
        return token, previous, len(decisions), wording

    def _pending_row(self, plan_id: str, kind: str, identifier: str, entry: GroupEntry) -> dict[str, Any] | None:
        path, _, record, _ = entry
        token, previous, count, wording = self._review_state(plan_id, kind, identifier, record)
        if (count or previous is not None) and token != previous:
            item = _metadata(self.root, kind, identifier, plan_id or None, path, record)
            brief.clip_fields(item, ("title",))
            if wording:
                if wording[-1][0] > 0:
                    item["wordingLine"] = wording[-1][0]
                item["wordingChange"] = wording[-1][1]
            return {**item, "manualEntries": count, "firstReview": previous is None, "token": token}

        return None

    def pending(self, plan_id: str | None = None) -> list[dict[str, Any]]:
        with storage.vault_lock(self.root, write=False), state_store.read_snapshot():
            rows = []
            plans = [self.planning.find("plan", plan_id)] if plan_id is not None else self.planning.entries("plan")
            for plan_entry in plans:
                plan = plan_entry[2]
                if closed_metadata(plan) is not None:
                    continue
                pending_groups: dict[str, dict[str, Any]] = {}
                for kind, identifier, entry in self._members(plan_entry, pending_groups=pending_groups):
                    row = (pending_groups[identifier] if kind == "group"
                           else self._pending_row(plan["id"], kind, identifier, entry))
                    if row:
                        rows.append(row)
            if plan_id is None:
                for entry in self.okr.entries():
                    record = entry[2]
                    if not record.get("objective_id"):
                        row = self._pending_row("", "key_result", record["id"], entry)
                        if row:
                            rows.append(row)
            return rows

    def acknowledge(self, identifier: str, token: str) -> dict[str, Any]:
        try:
            encoded_plan, kind, _ = token.removeprefix(_PREFIX).split(":")
            plan_id = unquote(encoded_plan)
            _arguments(kind, identifier, 5, 0)
        except (AttributeError, ValueError) as error:
            raise ValueError("Проверьте отпечаток ручных правок строки Ганта.") from error
        with storage.write_lock(self.root):
            if plan_id:
                plan = self.planning.find("plan", plan_id)
                if closed_metadata(plan[2]) is not None:
                    raise storage.ConflictError("План уже закрыт.")
                _, _, record, _ = self._active_entry(plan, kind, identifier)
            elif kind == "key_result":
                _, _, record, _ = self.okr.find(identifier)
                if record.get("objective_id"):
                    raise storage.ConflictError("КР уже включён в цель. Перечитайте ручные правки.")
            else:
                raise ValueError("Укажите план для сверки этой строки.")
            current, previous, count, _ = self._review_state(plan_id, kind, identifier, record)
            if current != token or (not count and previous is None):
                raise storage.ConflictError("После чтения изменилась строка Ганта. Перечитайте ручные правки.")
            if previous != current:
                path = self._receipt(plan_id, kind, identifier)
                before = path.read_bytes() if path.exists() else None
                path.parent.mkdir(parents=True, exist_ok=True)
                storage.replace_bytes(path, before, (token + "\n").encode("ascii"))
            return {"id": identifier, "reviewed": True, "changed": previous != current}

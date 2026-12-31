"""Tasks with one current due date, and Markdown plans that reference them by ID."""

from __future__ import annotations

from datetime import date
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Callable, Collection, Iterable, Iterator, Literal, Mapping, overload
import uuid

from ..catalog import api as search_index
from ..core import plan_transaction, state_store, storage
from ..core.api import QUARTER_PERIOD_RE
from ..core.types import (
    PLAN_END_FIELD,
    PLAN_PERIOD_FIELD,
    PLAN_SCALARS,
    PLAN_START_FIELD,
    PLAN_STATUS_FIELD,
    Record,
    project_status_group,
    task_terminal_state,
)
from . import plan_core, plan_tree_core
from .cycle_snapshots import CYCLE_SEAL, closed_metadata, frozen_rows
from .due_history import due_fields
from .models import CardEntry, FileChange, Readiness, TaskEntry
from .plan_core import (
    FOLDERS,
    TASKS_HEADING,
    TASK_SCALARS,
    WORK_CARD_FOLDERS,
    current_field,
    insert_task,
    membership,
    validate_due,
)


_ISO_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
PLAN_STATUSES = ("draft", "active")


def validate_period(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not QUARTER_PERIOD_RE.fullmatch(value):
        raise ValueError("Укажите период плана в формате ГГГГ-Q1..Q4, например 2027-Q1.")
    return value


def validate_plan_status(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in PLAN_STATUSES:
        raise ValueError("Укажите статус плана: draft или active.")
    return value


def _validate_plan_date(value: object, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _ISO_DATE_RE.fullmatch(value):
        raise ValueError(f"Укажите {label} плана в формате ГГГГ-ММ-ДД.")
    try:
        date.fromisoformat(value)
    except ValueError as error:
        raise ValueError("Укажите существующую календарную дату.") from error
    return value


def validate_plan_bounds(
    start: object, end: object, period: object = None,
) -> tuple[str | None, str | None]:
    if period is not None:
        validate_period(period)
    clean_start = _validate_plan_date(start, "дату начала")
    clean_end = _validate_plan_date(end, "дату окончания")
    if clean_start is not None and clean_end is not None and clean_start > clean_end:
        raise ValueError("Дата начала плана не может быть позже даты окончания.")
    return clean_start, clean_end


class PlanCards:
    """Read task and plan cards without assembling a goal board."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()
        if not self.root.is_dir() or not any((self.root / folder).is_dir() for folder in storage.KINDS.values()):
            raise ValueError("Укажите существующее хранилище. Для новой папки сначала выполните init.")

    @overload
    def entries(self, kind: Literal["task"], identifiers: Collection[str] | None = None) -> Iterator[TaskEntry]: ...

    @overload
    def entries(self, kind: str, identifiers: Collection[str] | None = None) -> Iterator[CardEntry]: ...

    def entries(self, kind: str, identifiers: Collection[str] | None = None) -> Iterator[CardEntry]:
        with storage.vault_lock(self.root, write=False):
            rows = list(self.read_entries(kind, identifiers))
        yield from rows

    @overload
    def read_entries(
        self, kind: Literal["task"], identifiers: Collection[str] | None = None, *,
        on_error: Callable[[Path, Exception], None] | None = None, include_duplicates: bool = False,
    ) -> Iterator[TaskEntry]: ...

    @overload
    def read_entries(
        self, kind: str, identifiers: Collection[str] | None = None, *,
        on_error: Callable[[Path, Exception], None] | None = None, include_duplicates: bool = False,
    ) -> Iterator[CardEntry]: ...

    def read_entries(
        self, kind: str, identifiers: Collection[str] | None = None, *,
        on_error: Callable[[Path, Exception], None] | None = None, include_duplicates: bool = False,
    ) -> Iterator[CardEntry]:
        pending = plan_transaction.previous_versions(self.root)
        seen = set()
        fields = TASK_SCALARS if kind == "task" else PLAN_SCALARS
        paths: Iterable[Path] | None = None
        if identifiers is not None and not pending and on_error is None and not include_duplicates:
            paths = search_index.catalogue_paths(self.root, kind, FOLDERS[kind], identifiers)
        if paths is None:
            paths = storage.versioned_paths(self.root, (FOLDERS[kind],), pending)
        for path in paths:
            try:
                if identifiers is not None and path not in pending:
                    # Every header participates in the ID check; only selected bodies supply revisions.
                    with path.open("rb") as stream:
                        header = storage.read_header_from(stream)
                        record, _ = storage.parse_record(path, header, kinds=(kind,), optional_scalars=fields)
                        data = None
                        if record["id"] in identifiers:
                            body = stream.read()
                            data = header + body
                            content = storage.record_content(data, body)
                            record["body"], record["revision"] = content["body"], content["revision"]
                else:
                    data = storage.read_version(path, pending)
                    record, header = storage.parse_record(path, data, kinds=(kind,), optional_scalars=fields)
            except storage.UnmanagedMarkdown:
                continue
            except (OSError, ValueError) as error:
                if on_error is None:
                    raise
                on_error(path, error)
                continue
            identifier = record["id"]
            if identifier in seen and not include_duplicates:
                raise ValueError(f"Один ID найден в нескольких файлах: {identifier}")
            seen.add(identifier)
            if identifiers is None or identifier in identifiers:
                try:
                    state_store.apply_revision(self.root, record)
                except (OSError, ValueError) as error:
                    if on_error is None:
                        raise
                    on_error(path, error)
                    continue
                if data is None:
                    raise storage.ConflictError("Не удалось прочитать выбранную карточку.")
                yield path, data, record, header

    @overload
    def find(self, kind: Literal["task"], identifier: str) -> TaskEntry: ...

    @overload
    def find(self, kind: str, identifier: str) -> CardEntry: ...

    def find(self, kind: str, identifier: str) -> CardEntry:
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError("Укажите ID карточки.")
        matches = list(self.entries(kind, {identifier}))
        if not matches:
            raise FileNotFoundError(f"Карточка не найдена: {identifier}")
        return matches[0]

    def summary(self, path: Path, record: Mapping[str, Any]) -> dict[str, Any]:
        return {"id": record["id"], "type": record["type"], "title": record["title"],
                "path": path.relative_to(self.root).as_posix(), "revision": record["revision"]}

    def project_directions(
        self, records: Iterable[Mapping[str, Any]], *, catalog: storage.HeaderCatalog | None = None,
    ) -> dict[str, str | None]:
        projects = {r["project"] for r in records if r.get("project") and not r.get("direction")}
        directions = {}
        for parent in storage.record_headers(self.root, storage.KINDS, projects, catalog=catalog):
            if parent["type"] != "project":
                raise ValueError(f"Неоднозначная связь задачи с проектом: {parent['id']}")
            directions[parent["id"]] = parent.get("direction")
        return directions

    def task_summary(self, path: Path, record: Mapping[str, Any], directions: Mapping[str, str | None]) -> dict[str, Any]:
        project = record.get("project")
        return {**self.summary(path, record), "project": project,
                "kind": "milestone" if record.get("task_kind") == "milestone" else "task",
                "direction": record.get("direction") or (directions.get(project) if project else None),
                **({"status": record["status"], "statusLine": record["field_lines"]["status"]}
                   if record.get("status") else {}),
                "statusGroup": project_status_group(record.get("status")),
                "terminalState": task_terminal_state(record),
                "start": record.get("start"), "startLine": record["field_lines"].get("start"),
                **({"baseline": record["baseline"], "baselineLine": record["field_lines"]["baseline"]}
                   if record.get("baseline") else {}),
                "due": record.get("due"), "dueLine": record["field_lines"].get("due"),
                "forecast": record.get("forecast"), "forecastLine": record["field_lines"].get("forecast"),
                "completed": record.get("completed"), "completedLine": record["field_lines"].get("completed"),
                **({"resolutionStatus": record["resolution"]} if record.get("resolution") else {})}

    def task(self, task_id: str) -> dict[str, Any]:
        path, _, record, _ = self.find("task", task_id)
        return self.task_summary(path, record, self.project_directions([record]))

    def tasks(self) -> list[dict[str, Any]]:
        rows = [(path, record) for path, _, record, _ in self.entries("task")]
        directions = self.project_directions(record for _, record in rows)
        return [self.task_summary(path, record, directions) for path, record in rows]

    def plans(self) -> list[dict[str, Any]]:
        return [self.plan_summary(path, record, closed_metadata(record)) for path, _, record, _ in self.entries("plan")]

    def plan_summary(self, path: Path, record: Mapping[str, Any], closed: Mapping[str, Any] | None) -> dict[str, Any]:
        result = self.summary(path, record)
        period_raw = (
            closed.get(PLAN_PERIOD_FIELD)
            if closed is not None and PLAN_PERIOD_FIELD in closed
            else record.get(PLAN_PERIOD_FIELD)
        )
        start_raw = (
            closed.get(PLAN_START_FIELD)
            if closed is not None and PLAN_START_FIELD in closed
            else record.get(PLAN_START_FIELD)
        )
        end_raw = (
            closed.get(PLAN_END_FIELD)
            if closed is not None and PLAN_END_FIELD in closed
            else record.get(PLAN_END_FIELD)
        )
        period = validate_period(period_raw)
        start, end = validate_plan_bounds(start_raw, end_raw, period)
        extra: dict[str, Any] = {}
        if period is not None:
            extra[PLAN_PERIOD_FIELD] = period
        if start is not None:
            extra[PLAN_START_FIELD] = start
        if end is not None:
            extra[PLAN_END_FIELD] = end
        if closed is None:
            status = "draft" if record.get(PLAN_STATUS_FIELD) == "draft" else "active"
            return {**result, "status": status, "closedAt": None, **extra}
        return {**result, "title": closed["title"], "status": "closed", "closedAt": closed["closedAt"], **extra,
                **({"archiveDates": closed["archiveDates"]} if "archiveDates" in closed else {})}

    def card_paths(self) -> Iterator[Path]:
        for kind in FOLDERS:
            for path, _, _, _ in self.entries(kind):
                yield path


class PlanStore(PlanCards):
    """Combine stored plan membership with goal links and current task readiness."""

    def __init__(self, root: str | Path, readiness: Readiness) -> None:
        super().__init__(root)
        self.readiness = readiness

    def plans_for_task(self, task_id: str) -> list[dict[str, Any]]:
        return [summary for summary, members in self.active_memberships() if task_id in members]

    def active_memberships(self) -> Iterator[tuple[dict[str, Any], list[str]]]:
        return self.memberships(include_closed=False)

    def memberships(self, *, include_closed: bool) -> Iterator[tuple[dict[str, Any], list[str]]]:
        with storage.vault_lock(self.root, write=False):
            plans = [(path, record, closed_metadata(record)) for path, _, record, _ in self.entries("plan")]
            linked = self.readiness.plan_task_ids(self.root, {r["id"] for _, r, closed in plans if closed is None})
            memberships = []
            for path, record, closed in plans:
                if closed is None:
                    members = self.member_ids(record, linked.get(record["id"], ()))
                elif include_closed:
                    members = [row["id"] for row in frozen_rows(record, closed)]
                else:
                    continue
                summary = self.plan_summary(path, record, closed)
                memberships.append((summary, members))
        yield from memberships

    def member_ids(self, plan: Mapping[str, Any], linked_task_ids: Iterable[str] | None = None) -> list[str]:
        """Stable order and unique identities shared by the active plan views."""
        direct, _ = membership(plan["body"], root=self.root, record=plan)
        if linked_task_ids is None:
            linked_task_ids = self.readiness.plan_task_ids(self.root, {plan["id"]}).get(plan["id"], ())
        return list(dict.fromkeys([*direct, *linked_task_ids]))

    def initiative_ids(self, plan_id: str) -> set[str] | None:
        """Return directly linked tasks, or None for a plan without objectives."""
        ids = self.readiness.plan_task_ids(self.root, {plan_id}).get(plan_id)
        return set(ids) if ids is not None else None

    def view(self, plan_id: str) -> dict[str, Any]:
        with storage.vault_lock(self.root, write=False):
            path, _, plan, _ = self.find("plan", plan_id)
            return self.plan_view(path, plan)

    def plan_view(
        self, path: Path, plan: Mapping[str, Any], *, validate_dates: bool = False,
        linked_task_ids: Iterable[str] | None = None, tasks_by_id: Mapping[str, tuple[Path, Mapping[str, Any], bytes]] | None = None,
        project_directions: dict[str, str | None] | None = None, include_readiness: bool = False,
        catalog: storage.HeaderCatalog | None = None,
    ) -> dict[str, Any]:
        closed = closed_metadata(plan)
        result = self.plan_summary(path, plan, closed)
        if closed is not None:
            result["items"] = self.readiness.visible_snapshot(self.root, frozen_rows(plan, closed))
            if closed.get("exclusions"):
                result["exclusions"] = closed["exclusions"]
            if closed.get("includedProjects"):
                result["includedProjectCount"] = len(closed["includedProjects"])
            return result
        ids = self.member_ids(plan, linked_task_ids)
        if not ids:
            return {**result, "items": []}
        selected: dict[str, tuple[Path, Mapping[str, Any], bytes]]
        if tasks_by_id is None:
            needed = set(ids)
            selected = {record["id"]: (p, record, header) for p, _, record, header in self.entries("task", needed)}
        else:
            selected = {key: tasks_by_id[key] for key in ids if key in tasks_by_id}
        directions = project_directions
        if directions is None:
            directions = self.project_directions((record for _, record, _ in selected.values()), catalog=catalog)
        items = []
        sources: dict[Path, Any] = {}
        for identifier in ids:
            if identifier in selected:
                member_path, record, header = selected[identifier]
                if validate_dates:
                    for field in ("start", "baseline", "due", "forecast", "completed"):
                        try:
                            current_field(record, header, field)
                        except ValueError as error:
                            raise ValueError(f"Проверьте {field} в {member_path.relative_to(self.root)}. {error}") from error
                task = self.task_summary(member_path, record, directions)
                if include_readiness:
                    task.update(due_fields(self.root, record, task["path"], provider=self.readiness, records=sources))
                    task["readiness"] = self.readiness.current_readiness(self.root, record, sources=sources)
                    res = self.readiness.current_resolution(self.root, record, kind="task", sources=sources)
                    if res is not None:
                        task["resolution"] = res
                        task["terminalState"] = task_terminal_state(task)
                items.append(task)
            else:
                items.append({"id": identifier, "type": "task", "kind": None, "missing": True, "title": None, "path": None,
                              "revision": None, "project": None, "direction": None, "start": None, "startLine": None,
                              "due": None, "dueLine": None, "forecast": None, "forecastLine": None,
                              "completed": None, "completedLine": None})
        parents = plan_tree_core.parent_links(plan["body"], root=self.root, plan_id=plan["id"])
        plan_tree_core.check_parents(parents)
        for row in items:
            if row["id"] in parents:
                row["parentId"] = parents[row["id"]]
        return {**result, "items": items}

    def group_titles(self, plan: dict[str, Any], *, catalog: storage.HeaderCatalog | None = None) -> None:
        parents = {row[field] for row in plan["items"] for field in ("project", "direction") if row.get(field)}
        titles = {r["id"]: r["title"] for r in storage.record_headers(self.root, ("project", "direction"), parents, catalog=catalog)}
        for row in plan["items"]:
            row.update(projectTitle=titles.get(row.get("project")), directionTitle=titles.get(row.get("direction")))

    def create_task(
        self, title: str, *, direction: str | None = None, project: str | None = None, due: str | None = None,
        request_id: str | None = None, kind: str = "task",
    ) -> dict[str, Any]:
        if kind not in ("task", "milestone"):
            raise ValueError("Выберите задачу или веху.")
        values = {"direction": direction, "project": project, "due": validate_due(due)}
        if kind == "milestone":
            values["task_kind"] = kind
        return self._create("task", title, values, request_id)

    def create_plan(
        self,
        title: str,
        *,
        period: str | None = None,
        start: str | None = None,
        end: str | None = None,
        status: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        options: dict[str, str | None] = {}
        if period is not None:
            options[PLAN_PERIOD_FIELD] = validate_period(period)
        clean_start, clean_end = validate_plan_bounds(start, end, period)
        if clean_start is not None:
            options[PLAN_START_FIELD] = clean_start
        if clean_end is not None:
            options[PLAN_END_FIELD] = clean_end
        clean_status = validate_plan_status(status)
        if clean_status is not None:
            options[PLAN_STATUS_FIELD] = clean_status
        return self._create("plan", title, options, request_id)

    def prepare_create(
        self, kind: str, title: str, options: Mapping[str, str | None], request_id: str | None,
    ) -> tuple[str, Path, bytes | None, Record]:
        """Validate and prepare bytes for a new task or plan under the caller's write lock."""
        if not isinstance(title, str) or not title.strip() or title.splitlines() != [title] or "\0" in title:
            raise ValueError("Укажите название карточки в одну строку.")
        if kind == "plan":
            validate_period(options.get(PLAN_PERIOD_FIELD))
            validate_plan_bounds(
                options.get(PLAN_START_FIELD),
                options.get(PLAN_END_FIELD),
                options.get(PLAN_PERIOD_FIELD),
            )
            validate_plan_status(options.get(PLAN_STATUS_FIELD))
        fields: dict[str, Any] = {"type": kind, "schema_version": 1, "title": title}
        fields.update({k: v for k, v in options.items() if v is not None})
        if request_id is None:
            identifier = str(uuid.uuid4())
        else:
            if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
                raise ValueError("Некорректный идентификатор запроса.")
            identifier = str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/{kind}/{request_id}"))
            fields["creation_hash"] = hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
        fields["id"] = identifier
        if request_id is not None:
            try:
                existing_path, _, previous, _ = self.find(kind, identifier)
            except FileNotFoundError:
                pass
            else:
                if previous.get("creation_hash") != fields["creation_hash"]:
                    raise storage.ConflictError("Идентификатор запроса уже использован с другими данными.")
                return identifier, existing_path, None, previous
        folder = storage.inside_vault(self.root, FOLDERS[kind])
        body = f"# {title}\n"
        if kind == "plan":
            body += f"\n{TASKS_HEADING}\n"
        else:
            for key in ("project", "direction"):
                if key not in fields:
                    continue
                storage.validate_fields({"direction": fields[key]})
                target = storage.find_record(self.root, fields[key])
                parent = storage.read_record(target)
                if parent["type"] != key:
                    raise ValueError("Проверьте тип указанного проекта или направления.")
                if key == "project" and parent["direction"]:
                    explicit = fields.pop("direction", None)
                    if explicit is not None and explicit != parent["direction"]:
                        raise ValueError("Указанное направление отличается от направления проекта.")
                body += "\n" + storage.markdown_link(parent["title"], target, folder) + "\n"
        folder.mkdir(exist_ok=True)
        path, data = storage.prepare_record_bytes(self.root, fields, body, kinds=FOLDERS)
        record, _ = storage.parse_record(path, data, kinds=(kind,), optional_scalars=TASK_SCALARS if kind == "task" else PLAN_SCALARS)
        state_store.apply_revision(self.root, record)
        return identifier, path, data, record

    def _create(self, kind: str, title: str, options: Mapping[str, str | None], request_id: str | None) -> dict[str, Any]:
        read_back = self.task if kind == "task" else self.view
        with storage.write_lock(self.root):
            identifier, path, data, _ = self.prepare_create(kind, title, options, request_id)
            if data is not None:
                storage.replace_bytes(path, None, data)
            return read_back(identifier)

    def create_task_in_plan(self, plan_id: str, title: str, *, direction: str | None = None, project: str | None = None, due: str | None = None,
                            request_id: str | None = None, kind: str = "task", expected_revision: str | None = None,
                            parent_id: str | None = None) -> dict[str, Any]:
        """Atomically create a task/milestone and include it in an active plan."""
        if kind not in ("task", "milestone"):
            raise ValueError("Выберите задачу или веху.")
        values = {"direction": direction, "project": project, "due": validate_due(due)}
        if kind == "milestone":
            values["task_kind"] = kind
        with storage.write_lock(self.root):
            plan_path, plan_data, plan, header = self.find("plan", plan_id)
            if closed_metadata(plan) is not None:
                raise storage.ConflictError("План уже закрыт. Добавьте веху в активный план.")
            if parent_id is not None:
                if kind != "task":
                    raise ValueError("Для инициативы выберите задачу.")
                parent = self.task(parent_id)
                values.update(project=parent["project"], direction=parent["direction"])
            identifier, task_path, task_data, task = self.prepare_create("task", title, values, request_id)
            self._include_member(
                (plan_path, plan_data, plan, header), task_path, task, task_data, expected_revision, parent_id,
            )
            return self.task(identifier)

    def add_task(
        self, plan_id: str, task_id: str, *, expected_revision: str | None = None, parent_id: str | None = None,
    ) -> dict[str, Any]:
        with storage.write_lock(self.root):
            entry = self.find("plan", plan_id)
            path, _, plan, _ = entry
            if closed_metadata(plan) is not None:
                frozen = self.plan_view(path, plan)
                if parent_id is None and any(row["id"] == task_id for row in frozen["items"]):
                    return frozen
                raise storage.ConflictError("План закрыт. Выберите активный план для добавления работы.")
            target, _, task, _ = self.find("task", task_id)
            self._include_member(entry, target, task, None, expected_revision, parent_id)
            return self.view(plan_id)

    def _include_member(
        self, entry: CardEntry, target: Path, task: Mapping[str, Any], task_data: bytes | None,
        expected_revision: str | None, parent_id: str | None,
    ) -> None:
        changes = self.prepare_inclusion(entry, target, task, task_data, expected_revision, parent_id)
        if len(changes) > 1:
            plan_transaction.publish(self.root, changes)
        elif changes:
            file_path, previous, current = changes[0][:3]
            storage.replace_bytes(file_path, previous, current)

    def prepare_inclusion(
        self, entry: CardEntry, target: Path, task: Mapping[str, Any], task_data: bytes | None,
        expected_revision: str | None, parent_id: str | None,
        *, extra_domains: Mapping[str, Any] | None = None,
    ) -> list[FileChange]:
        """Stage the card and plan links for publication under the caller's lock."""
        path, data, plan, header = entry
        task_id = task["id"]
        members, end = membership(plan["body"], root=self.root, record=plan, card_path=path)
        domains: dict[str, Any] = dict(extra_domains or {})
        if parent_id is not None:
            initiatives = self.initiative_ids(plan["id"])
            if not initiatives or parent_id not in initiatives or self.task(parent_id)["kind"] == "milestone":
                raise ValueError("Выберите инициативу, связанную с КР этого плана.")
            if task.get("task_kind") == "milestone":
                raise ValueError("Для инициативы выберите задачу.")
            parents = plan_tree_core.parent_links(plan["body"], root=self.root, plan_id=plan["id"])
            if parents.get(task_id) != parent_id:
                if task_id in parents:
                    raise storage.ConflictError("Работа уже входит в состав другой работы. Сначала отвяжите её.")
                domains["parents"] = plan_tree_core.attach_work(
                    parents, task_id, parent_id, initiatives, milestone=False,
                )
        if (domains or task_id not in members) and (parent_id is not None or expected_revision is not None):
            if expected_revision != plan["revision"]:
                raise storage.ConflictError("План изменился. Перечитайте его перед добавлением задачи.")
        changes: list[FileChange] = []
        if task_data is not None:
            changes.append((target, None, task_data))
        if task_id not in members:
            lines = plan["body"].splitlines(keepends=True)
            insert_task(lines, end, task, target, path, storage.header_newline(header))
            changes.append((path, data, header + "".join(lines).encode()))
            _, existing = state_store.get_domain(self.root, "plan", plan["id"], "members")
            domains["members"] = plan_core.build_members_state(
                self.root, path, lines, [*members, task_id], existing_state=existing,
                extra_paths={task_id: target.relative_to(self.root).as_posix()},
            )
        if domains:
            s_path, before, after = state_store.prepare_domains(self.root, "plan", plan["id"], domains)
            if state_store.effective_revision(
                self.root, "plan", plan["id"], plan["md_revision"], state_bytes=before,
            ) != plan["revision"]:
                raise storage.ConflictError("Изменилось состояние плана. Повторите предпросмотр.")
            if before != after:
                changes.append((s_path, before, after, path) if task_id not in members else (s_path, before, after))
        return changes

"""Tasks with one current due date, and Markdown plans that reference them by ID."""

from datetime import date
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import unquote
import uuid

from ..core import plan_transaction, state_store, storage
from . import plan_core, plan_tree_core
from ..search import search_index
from ..okr import okr_core, okr_readiness
from .cycle_snapshots import CYCLE_SEAL, closed_metadata, frozen_rows
from .plan_core import (
    FOLDERS,
    TASK_SCALARS,
    MEMBERS_BEGIN,
    MEMBERS_END,
    MEMBER_RE,
    current_field,
    insert_task,
    membership,
    validate_due,
)


class Planning:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        if not self.root.is_dir() or not any((self.root / folder).is_dir() for folder in storage.KINDS.values()):
            raise ValueError("Укажите существующее хранилище. Для новой папки сначала выполните init.")

    def entries(self, kind, identifiers=None):
        with storage.vault_lock(self.root, write=False):
            rows = list(self.read_entries(kind, identifiers))
        yield from rows

    def read_entries(self, kind, identifiers=None, *, on_error=None, include_duplicates=False):
        pending = plan_transaction.previous_versions(self.root) if kind == "task" else {}
        seen = set()
        fields = TASK_SCALARS if kind == "task" else (CYCLE_SEAL,)
        paths = None
        if identifiers is not None and not pending and on_error is None and not include_duplicates:
            paths = search_index.catalogue_paths(self.root, kind, FOLDERS[kind], identifiers)
        if paths is None:
            paths = storage.iter_markdown_paths(self.root, folders=(FOLDERS[kind],))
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
                            record.update(storage.record_content(data, body))
                else:
                    data = path.read_bytes()
                    if path in pending:
                        before, after_hash = pending[path]
                        if hashlib.sha256(data).hexdigest() == after_hash:
                            data = before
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
                state_store.apply_revision(self.root, record)
                yield path, data, record, header

    def find(self, kind, identifier):
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError("Укажите ID карточки.")
        matches = list(self.entries(kind, {identifier}))
        if not matches:
            raise FileNotFoundError(f"Карточка не найдена: {identifier}")
        return matches[0]

    def summary(self, path, record):
        return {"id": record["id"], "type": record["type"], "title": record["title"],
                "path": path.relative_to(self.root).as_posix(), "revision": record["revision"]}

    def project_directions(self, records):
        projects = {r["project"] for r in records if r.get("project") and not r.get("direction")}
        directions = {}
        for parent in storage.record_headers(self.root, storage.KINDS, projects):
            if parent["type"] != "project":
                raise ValueError(f"Неоднозначная связь задачи с проектом: {parent['id']}")
            directions[parent["id"]] = parent.get("direction")
        return directions

    def task_summary(self, path, record, directions):
        project = record.get("project")
        return {**self.summary(path, record), "project": project,
                "kind": "milestone" if record.get("task_kind") == "milestone" else "task",
                "direction": record.get("direction") or directions.get(project),
                **({"status": record["status"], "statusLine": record["field_lines"]["status"]}
                   if record.get("status") else {}),
                "start": record.get("start"), "startLine": record["field_lines"].get("start"),
                **({"baseline": record["baseline"], "baselineLine": record["field_lines"]["baseline"]}
                   if record.get("baseline") else {}),
                "due": record.get("due"), "dueLine": record["field_lines"].get("due"),
                "forecast": record.get("forecast"), "forecastLine": record["field_lines"].get("forecast"),
                "completed": record.get("completed"), "completedLine": record["field_lines"].get("completed"),
                **({"resolutionStatus": record["resolution"]} if record.get("resolution") else {})}

    def task(self, task_id):
        path, _, record, _ = self.find("task", task_id)
        return self.task_summary(path, record, self.project_directions([record]))

    def tasks(self):
        rows = [(path, record) for path, _, record, _ in self.entries("task")]
        directions = self.project_directions(record for _, record in rows)
        return [self.task_summary(path, record, directions) for path, record in rows]

    def plans(self):
        return [self.plan_summary(path, record, closed_metadata(record)) for path, _, record, _ in self.entries("plan")]

    def plan_summary(self, path, record, closed):
        result = self.summary(path, record)
        if closed is None:
            return {**result, "status": "active", "closedAt": None}
        return {**result, "title": closed["title"], "status": "closed", "closedAt": closed["closedAt"],
                **({"archiveDates": closed["archiveDates"]} if "archiveDates" in closed else {})}

    def card_paths(self):
        for kind in FOLDERS:
            for path, _, _, _ in self.entries(kind):
                yield path

    def plans_for_task(self, task_id):
        return [summary for summary, members in self.active_memberships() if task_id in members]

    def active_memberships(self):
        return self.memberships(include_closed=False)

    def memberships(self, *, include_closed):
        with storage.vault_lock(self.root, write=False):
            plans = [(path, record, closed_metadata(record)) for path, _, record, _ in self.entries("plan")]
            linked = okr_core.plan_task_ids(self.root, {r["id"] for _, r, closed in plans if closed is None})
            memberships = []
            for path, record, closed in plans:
                if closed is None:
                    members = self.member_ids(record, linked.get(record["id"], ()))
                elif include_closed:
                    members = [row["id"] for row in frozen_rows(record, closed)]
                else:
                    continue
                summary = self.summary(path, record) if closed is None else self.plan_summary(path, record, closed)
                memberships.append((summary, members))
        yield from memberships

    def member_ids(self, plan, linked_task_ids=None):
        """Stable order and unique identities shared by the active plan views."""
        direct, _ = membership(plan["body"], root=self.root, record=plan)
        if linked_task_ids is None:
            linked_task_ids = okr_core.plan_task_ids(self.root, {plan["id"]}).get(plan["id"], ())
        return list(dict.fromkeys([*direct, *linked_task_ids]))

    def view(self, plan_id):
        with storage.vault_lock(self.root, write=False):
            path, _, plan, _ = self.find("plan", plan_id)
            return self.plan_view(path, plan)

    def plan_view(self, path, plan, *, validate_dates=False, linked_task_ids=None,
              tasks_by_id=None, project_directions=None, include_readiness=False):
        closed = closed_metadata(plan)
        result = self.plan_summary(path, plan, closed)
        if closed is not None:
            result["items"] = frozen_rows(plan, closed)
            if closed.get("exclusions"):
                result["exclusions"] = closed["exclusions"]
            if closed.get("includedProjects"):
                result["includedProjectCount"] = len(closed["includedProjects"])
            return result
        ids = self.member_ids(plan, linked_task_ids)
        if not ids:
            return {**result, "items": []}
        if tasks_by_id is None:
            needed = set(ids)
            selected = {record["id"]: (p, record, header) for p, _, record, header in self.entries("task", needed)}
        else:
            selected = {key: tasks_by_id[key] for key in ids if key in tasks_by_id}
        directions = project_directions
        if directions is None:
            directions = self.project_directions(record for _, record, _ in selected.values())
        items = []
        sources = {}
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
                    task["readiness"] = okr_readiness.current_readiness(self.root, record, sources=sources)
                    res = okr_readiness.current_resolution(self.root, record, kind="task", sources=sources)
                    if res is not None:
                        task["resolution"] = res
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

    def group_titles(self, plan):
        parents = {row[field] for row in plan["items"] for field in ("project", "direction") if row.get(field)}
        titles = {r["id"]: r["title"] for r in storage.record_headers(self.root, ("project", "direction"), parents)}
        for row in plan["items"]:
            row.update(projectTitle=titles.get(row.get("project")), directionTitle=titles.get(row.get("direction")))

    def create_task(self, title, *, direction=None, project=None, due=None, request_id=None, kind="task"):
        if kind not in ("task", "milestone"):
            raise ValueError("Выберите задачу или веху.")
        values = {"direction": direction, "project": project, "due": validate_due(due)}
        if kind == "milestone":
            values["task_kind"] = kind
        return self._create("task", title, values, request_id)

    def create_plan(self, title, *, request_id=None):
        return self._create("plan", title, {}, request_id)

    def prepare_create(self, kind, title, options, request_id):
        """Validate and prepare bytes for a new task or plan under the caller's write lock."""
        if not isinstance(title, str) or not title.strip() or title.splitlines() != [title] or "\0" in title:
            raise ValueError("Укажите название карточки в одну строку.")
        fields = {"type": kind, "schema_version": 1, "title": title}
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
            body += "\n## Задачи\n"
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
        record, _ = storage.parse_record(path, data, kinds=(kind,), optional_scalars=TASK_SCALARS if kind == "task" else (CYCLE_SEAL,))
        state_store.apply_revision(self.root, record)
        return identifier, path, data, record

    def _create(self, kind, title, options, request_id):
        read_back = self.task if kind == "task" else self.view
        with storage.write_lock(self.root):
            identifier, path, data, _ = self.prepare_create(kind, title, options, request_id)
            if data is not None:
                storage.replace_bytes(path, None, data)
            return read_back(identifier)

    def create_task_in_plan(self, plan_id, title, *, direction=None, project=None, due=None,
                            request_id=None, kind="task", expected_revision=None):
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
            identifier, task_path, task_data, task = self.prepare_create("task", title, values, request_id)
            members, end = membership(plan["body"], root=self.root, record=plan, card_path=plan_path)
            changes = []
            if task_data is not None:
                changes.append((task_path, None, task_data))
            if identifier not in members:
                if expected_revision is not None and expected_revision != plan["revision"]:
                    raise storage.ConflictError("План изменился. Перечитайте его перед добавлением задачи.")
                newline = storage.header_newline(header)
                lines = plan["body"].splitlines(keepends=True)
                insert_task(lines, end, task, task_path, plan_path, newline)
                updated_plan = header + "".join(lines).encode()
                changes.append((plan_path, plan_data, updated_plan))
                _, existing_members_state = state_store.get_domain(self.root, "plan", plan["id"], "members")
                state_members = plan_core.build_members_state(
                    self.root, plan_path, lines, [*members, identifier],
                    existing_state=existing_members_state,
                    extra_paths={identifier: task_path.relative_to(self.root).as_posix()},
                )
                s_path, s_before, s_after = state_store.prepare_domains(
                    self.root, "plan", plan["id"], {"members": state_members}
                )
                if s_after != s_before:
                    changes.append((s_path, s_before, s_after, plan_path))
            if len(changes) > 1:
                plan_transaction.publish(self.root, changes)
            elif len(changes) == 1:
                path, before, after = changes[0]
                storage.replace_bytes(path, before, after)
            return self.task(identifier)

    def add_task(self, plan_id, task_id, *, expected_revision=None):
        with storage.write_lock(self.root):
            path, data, plan, header = self.find("plan", plan_id)
            if closed_metadata(plan) is not None:
                frozen = self.plan_view(path, plan)
                if any(row["id"] == task_id for row in frozen["items"]):
                    return frozen
                raise storage.ConflictError("План закрыт. Выберите активный план для добавления работы.")
            target, _, task, _ = self.find("task", task_id)
            members, end = membership(plan["body"], root=self.root, record=plan, card_path=path)
            if task_id in members:
                return self.view(plan_id)
            if expected_revision is not None and expected_revision != plan["revision"]:
                raise storage.ConflictError("План изменился. Перечитайте его перед добавлением задачи.")
            newline = storage.header_newline(header)
            lines = plan["body"].splitlines(keepends=True)
            insert_task(lines, end, task, target, path, newline)
            updated = header + "".join(lines).encode()
            _, existing_members_state = state_store.get_domain(self.root, "plan", plan["id"], "members")
            state_members = plan_core.build_members_state(
                self.root, path, lines, [*members, task_id],
                existing_state=existing_members_state,
                extra_paths={task_id: target.relative_to(self.root).as_posix()},
            )
            s_path, s_before, s_after = state_store.prepare_domains(
                self.root, "plan", plan["id"], {"members": state_members}
            )
            tx = [(path, data, updated)]
            if s_after != s_before:
                tx.append((s_path, s_before, s_after, path))
            plan_transaction.publish(self.root, tx)
            return self.view(plan_id)

"""Optional key results with measured evidence and references to existing tasks."""

from datetime import date as calendar_date
from decimal import Decimal
import hashlib
import json
import re
import uuid

from . import okr_core, okr_criteria, okr_links, okr_readiness
from ..core import (
    evidence,
    state_store,
    storage,
)
from ..planning import plan_core, plan_scope_rules, planning
from ..planning.cycle_snapshots import closed_metadata
from .okr_core import (
    AFTER_COUNT_OF,
    BOUND_AFTER,
    BOUND_BEFORE,
    CLAUSE_BREAK,
    COUNT_INTEGER,
    COUNT_MODIFIER,
    KR_FIELDS,
    GROUPED_INTEGER,
    KR_KINDS,
    KR_LABELS,
    OBJECTIVE_KINDS,
    QUANTITY_PATTERN,
    RETRACTED_PATTERN,
    RETRACTED_AFTER,
    RETRACTED_BEFORE,
    ROLE_PATTERN,
    TARGET_PATTERN,
    TRAILING_TARGET,
    UNATTAINED_PATTERN,
    UNGROUP_TRANS,
    ACTUAL_PATTERN,
    check_observation_date,
    check_quote,
    check_revision,
    count_in_quote,
    dated_observation,
    request_identity,
    is_reported_quantity,
    latest_observation,
    read_ledger,
    measured_date,
    measurement_to_state,
    parse_number,
    observation_replayed,
    parse_key_result,
    require_line,
    valid_revision,
)


class KeyResults:
    def __init__(self, root):
        self.planning = planning.Planning(root)
        self.root = self.planning.root

    def iter_objectives(self, plan_ids=None):
        seen = set()
        for path in storage.iter_markdown_paths(self.root, folders=KR_KINDS.values()):
            try:
                record, _ = storage.parse_record(path, path.read_bytes(), kinds=OBJECTIVE_KINDS,
                                                  optional_scalars=("plan_id",))
            except storage.UnmanagedMarkdown:
                continue
            identifier = record["id"]
            if identifier in seen:
                raise ValueError(f"Один ID цели найден в нескольких файлах: {identifier}")
            seen.add(identifier)
            if plan_ids is not None and record.get("plan_id") not in plan_ids:
                continue
            state_store.apply_revision(self.root, record)
            yield {"id": identifier, "title": record["title"], "planId": require_line(record.get("plan_id"), "ID плана"),
                   "direction": require_line(record.get("direction"), "ID направления"), "revision": record["revision"],
                   "path": path.relative_to(self.root).as_posix(), "creation_hash": record.get("creation_hash")}

    def card_paths(self):
        for path in storage.iter_markdown_paths(self.root, folders=KR_KINDS.values()):
            try:
                storage.parse_record(path, path.read_bytes(), kinds=("objective", "key_result"))
            except storage.UnmanagedMarkdown:
                continue
            yield path

    def objectives(self, plan_id=None):
        with storage.vault_lock(self.root, write=False):
            selected = {plan_id} if plan_id is not None else None
            return [{k: v for k, v in o.items() if k != "creation_hash"} for o in self.iter_objectives(selected)]

    def objective(self, identifier):
        found = [row for row in self.iter_objectives() if row["id"] == identifier]
        if not found:
            raise FileNotFoundError(f"Цель не найдена: {identifier}")
        return found[0]

    def active_plan(self, identifier, *, closed_message="План закрыт. Выберите активный план."):
        path, _, record, _ = self.planning.find("plan", identifier)
        if closed_metadata(record) is not None:
            raise storage.ConflictError(closed_message)
        return path, record

    def create_objective(self, title, *, plan_id, direction, request_id=None):
        fields = {"type": "objective", "schema_version": 1, "title": require_line(title, "название цели"),
                  "plan_id": require_line(plan_id, "ID плана"), "direction": require_line(direction, "ID направления")}
        identifier = request_identity("objective", request_id, fields, fields)
        fields["id"] = identifier
        with storage.write_lock(self.root):
            if request_id is not None:
                previous = next((o for o in self.iter_objectives() if o["id"] == identifier), None)
                if previous:
                    if previous.pop("creation_hash") != fields["creation_hash"]:
                        raise storage.ConflictError("Идентификатор запроса уже использован с другими данными.")
                    return previous
            plan_path, plan = self.active_plan(fields["plan_id"])
            area_path = storage.find_record(self.root, fields["direction"])
            area = storage.read_record(area_path)
            if area["type"] != "direction":
                raise ValueError("Укажите ID существующего направления.")
            folder = storage.inside_vault(self.root, OBJECTIVE_KINDS["objective"])
            body = [f'# {storage.markdown_label(fields["title"])}', '',
                    "План — " + storage.markdown_link(plan["title"], plan_path, folder), '',
                    "Направление — " + storage.markdown_link(area["title"], area_path, folder), '']
            folder.mkdir(parents=True, exist_ok=True)
            storage.publish_record(self.root, fields, "\n".join(body), kinds=OBJECTIVE_KINDS)
            result = self.objective(identifier)
            result.pop("creation_hash")
            return result

    def entries(self, objective_ids=None):
        seen = set()
        for path in storage.iter_markdown_paths(self.root, folders=KR_KINDS.values()):
            data = path.read_bytes()
            try:
                record, header = parse_key_result(path, data, objective_ids=objective_ids)
            except storage.UnmanagedMarkdown:
                continue
            if record["id"] in seen:
                raise ValueError(f'Один ID ключевого результата найден в нескольких файлах: {record["id"]}')
            seen.add(record["id"])
            if objective_ids is None or record.get("objective_id") in objective_ids:
                state_store.apply_revision(self.root, record)
                yield path, data, record, header

    def plan_task_ids(self, plan_ids):
        """Resolve only explicit parent IDs; a legacy goal title has no period."""
        if not plan_ids:
            return {}
        parents = {goal["id"]: goal["planId"] for goal in self.iter_objectives(plan_ids)}
        plan_tasks = {}
        if parents:
            for kr_path, _, record, _ in self.entries(parents):
                dest = plan_tasks.setdefault(parents[record["objective_id"]], {})
                dest.update(dict.fromkeys(plan_core.membership(record["body"], root=self.root, record=record, card_path=kr_path)[0]))
        return {plan_id: list(tasks) for plan_id, tasks in plan_tasks.items()}

    def active_board(self, path, plan, *, validate_dates=False):
        plan_id = plan["id"]
        goals = {o["id"]: o for o in self.iter_objectives({plan_id})}
        directions = {goal["direction"] for goal in goals.values()}
        names = {r["id"]: r["title"] for r in storage.record_headers(self.root, ("direction",), directions)}
        for goal in goals.values():
            goal["directionTitle"] = names.get(goal["direction"])
            goal.pop("creation_hash")
            goal["results"] = []
        linked = {}
        empty_results = []
        if goals:
            project_cache = {}
            for result_path, _, record, _ in self.entries(goals):
                goal = goals[record["objective_id"]]
                result = self.summarize(result_path, record, parent=goal, project_cache=project_cache)
                ids, _ = plan_core.membership(record["body"], root=self.root, record=record, card_path=result_path)
                goal["results"].append({**result, "taskIds": ids})
                linked.update(dict.fromkeys(ids))
                if not ids:
                    empty_results.append(result["id"])
        view = self.planning.plan_view(path, plan, validate_dates=validate_dates, linked_task_ids=linked,
                                   include_readiness=True)
        self.planning.group_titles(view)
        items = view["items"]
        gaps = {"unlinkedTaskIds": [t["id"] for t in items if t["id"] not in linked],
                "missingTaskIds": [t["id"] for t in items if t.get("missing")],
                "emptyObjectiveIds": [o["id"] for o in goals.values() if not o["results"]],
                "emptyResultIds": empty_results}
        structure = {"objectives": list(goals.values()), "gaps": gaps}
        exclusions = plan_scope_rules.decisions(plan, root=self.root)
        if exclusions:
            view["exclusions"] = exclusions
        okr_readiness.enrich_board(self.root, view, structure)
        return view, structure

    def board(self, plan_id):
        with storage.vault_lock(self.root, write=False):
            path, _, record, _ = self.planning.find("plan", plan_id)
            closed = closed_metadata(record)
            historical = closed is not None
            if historical:
                plan = self.planning.plan_view(path, record)
                structure = closed.get("okr")
                okr_readiness.enrich_frozen_contributions(plan["items"], structure)
            else:
                plan, structure = self.active_board(path, record)
            okr_readiness.add_board_shares(structure)
            items = plan.pop("items")
            empty = {"objectives": [], "gaps": {"unlinkedTaskIds": [], "emptyObjectiveIds": [],
                                                "missingTaskIds": [t["id"] for t in items if t.get("missing")],
                                                "emptyResultIds": []}}
            board = structure if structure is not None else empty
            needs_review = [row["id"] for row in items
                            if ((row.get("readiness") or {}).get("source") or {}).get("unavailable")]
            if needs_review:
                board["gaps"]["unavailableReadinessTaskIds"] = needs_review
            return {"plan": plan, "historical": historical, "hierarchyRecorded": structure is not None,
                    "items": items, **board}

    def find(self, identifier):
        matches = [row for row in self.entries() if row[2]["id"] == identifier]
        if not matches:
            raise FileNotFoundError(f"Ключевой результат не найден: {identifier}")
        return matches[0]

    def summarize(self, path, record, detailed=False, parent=None, project_cache=None):
        rows, _ = read_ledger(record, root=self.root)
        # Markdown shows the newest first. When two observations share a date,
        # the one added last sits above its predecessor.
        history = sorted((row for _, row in reversed(rows)), key=lambda row: row["date"])
        measurement = latest_observation(history)
        if not detailed:
            history = [measurement] if measurement else []
        for row in history:
            source = row["source"]
            try:
                row["source"] = evidence.resolve_source(self.root, source)
            except (ValueError, OSError):
                row["source"] = {**source, "unavailable": True}
        result = {k: record[k] for k in KR_LABELS}
        result.update(objectiveId=record.get("objective_id"), planId=None)
        if result["objectiveId"]:
            if parent is None:
                try:
                    parent = self.objective(result["objectiveId"])
                except FileNotFoundError:
                    result["missingObjective"] = True
            if parent is not None:
                result.update(objective=parent["title"], direction=parent["direction"], planId=parent["planId"])
        target = record.get("target")
        result.update(path=path.relative_to(self.root).as_posix(), revision=record["revision"],
                      target=target, targetLine=record["field_lines"]["target"] if target is not None else None,
                      measurement=measurement)
        if detailed:
            ids, _ = plan_core.membership(record["body"], root=self.root, record=record, card_path=path)
            needed = set(ids)
            tasks = {r["id"]: {"id": r["id"], "title": r["title"], "path": p.relative_to(self.root).as_posix()}
                     for p, _, r, _ in self.planning.entries("task") if r["id"] in needed} if ids else {}
            result["tasks"] = [tasks.get(k, {"id": k, "title": None, "path": None, "missing": True}) for k in ids]
            result["history"] = history
        result["contextProjects"] = okr_links.context_projects(self.root, record, project_cache)
        result.update(okr_criteria.summarize(self.root, record, history, detailed),
                      **okr_readiness.weight_fields(record, root=self.root))
        return result

    def add_criterion(self, identifier, **options):
        return okr_criteria.add_criterion(self, identifier, **options)

    def observe_criterion(self, identifier, criterion_id, **options):
        return okr_criteria.observe_criterion(self, identifier, criterion_id, **options)

    def set_criterion_target(self, identifier, criterion_id, **options):
        return okr_criteria.set_criterion_target(self, identifier, criterion_id, **options)

    def set_criterion_weight(self, identifier, criterion_id, **options):
        return okr_criteria.set_criterion_weight(self, identifier, criterion_id, **options)

    def resolve_criterion(self, identifier, criterion_id, **options):
        return okr_criteria.resolve_criterion(self, identifier, criterion_id, **options)

    def list(self, direction=None):
        with storage.vault_lock(self.root, write=False):
            parents = {o["id"]: o for o in self.iter_objectives()}
            results = []
            project_cache = {}
            for path, _, record, _ in self.entries():
                parent = parents.get(record.get("objective_id"))
                area = parent["direction"] if parent else record["direction"]
                if direction is None or direction == area:
                    results.append(self.summarize(path, record, parent=parent, project_cache=project_cache))
            return results

    def show(self, identifier):
        with storage.vault_lock(self.root, write=False):
            path, _, record, _ = self.find(identifier)
            return self.summarize(path, record, detailed=True)

    def show_objective(self, identifier):
        with storage.vault_lock(self.root, write=False):
            goal = self.objective(identifier)
            goal.pop("creation_hash", None)
            project_cache = {}
            results = []
            for result_path, _, record, _ in self.entries({goal["id"]}):
                summary = self.summarize(result_path, record, parent=goal, project_cache=project_cache)
                ids, _ = plan_core.membership(record["body"], root=self.root, record=record, card_path=result_path)
                results.append({**summary, "taskIds": ids, "tasksTotal": len(ids)})
            names = {r["id"]: r["title"] for r in storage.record_headers(self.root, ("direction",), {goal["direction"]})}
            return {
                "kind": "objective",
                **goal,
                "directionTitle": names.get(goal["direction"]),
                "keyResults": results,
                "keyResultsTotal": len(results),
            }

    def _task_link(self, directory, task_id):
        task = self.planning.task(task_id)
        link = storage.markdown_link(task["title"], self.root / task["path"], directory)
        return f"- {link}", task["path"]

    def create(self, title, *, unit=None, objective=None, objective_id=None, direction=None,
               target=None, task_ids=(), request_id=None):
        fields = {"type": "key_result", "schema_version": 1, "title": require_line(title, "название результата")}
        if objective_id is not None:
            if objective is not None or direction is not None:
                raise ValueError("Для цели по ID направление и название читаются из её карточки.")
            fields["objective_id"] = require_line(objective_id, "ID цели")
        else:
            fields["objective"] = require_line(objective, "цель")
        if unit is not None:
            fields["unit"] = require_line(unit, "единицу измерения")
        elif target is not None:
            raise ValueError("Для числового ориентира укажите единицу измерения.")
        if objective_id is None:
            fields["direction"] = require_line(direction, "ID направления")
        if target is not None:
            fields["target"] = parse_number(target)
        if not isinstance(task_ids, (tuple, list)):
            raise ValueError("Передайте список ID существующих задач.")
        ids = list(dict.fromkeys(require_line(k, "ID задачи") for k in task_ids))
        identifier = request_identity("key-result", request_id, fields, [fields, ids])
        fields["id"] = identifier
        with storage.write_lock(self.root):
            if request_id is not None:
                try:
                    path, _, existing, _ = self.find(identifier)
                except FileNotFoundError:
                    pass
                else:
                    if existing.get("creation_hash") != fields["creation_hash"]:
                        raise storage.ConflictError("Идентификатор запроса уже использован с другими данными.")
                    return self.summarize(path, existing, detailed=True)
            parent = None
            if objective_id is not None:
                parent = self.objective(fields["objective_id"])
                self.active_plan(parent["planId"])
                fields.update(objective=parent["title"], direction=parent["direction"])
            folder = storage.inside_vault(self.root, KR_KINDS["key_result"])
            direction_path = storage.find_record(self.root, fields["direction"])
            area = storage.read_record(direction_path)
            if area["type"] != "direction":
                raise ValueError("Укажите ID существующего направления.")
            task_links = [self._task_link(folder, task_id) for task_id in ids]
            body = [f'# {storage.markdown_label(fields["title"])}', '',
                    storage.markdown_link(area["title"], direction_path, folder), '',
                    *([storage.markdown_link(parent["title"], self.root / parent["path"], folder), ''] if parent else []),
                    "## Связанные работы", '',
                    *(line for line, _ in task_links), '']
            folder.mkdir(parents=True, exist_ok=True)
            created_path = storage.publish_record(self.root, fields, "\n".join(body), kinds=KR_KINDS)
            if ids:
                members_state = [{"id": tid, "path": tpath} for tid, (_, tpath) in zip(ids, task_links)]
                state_store.write_domain(self.root, "key_result", identifier, "members", members_state)
            return self.show(identifier)

    def _insert(self, entry, position, line):
        path, data, record, header = entry
        newline = storage.header_newline(header)
        lines = record["body"].splitlines(keepends=True)
        lines.insert(position, line + newline)
        updated = header + "".join(lines).encode()
        saved, _ = parse_key_result(path, updated)
        state_store.apply_revision(self.root, saved)
        result = self.summarize(path, saved, detailed=True)
        storage.replace_bytes(path, data, updated)
        return result

    def assign_objective(self, identifier, objective_id, revision):
        valid_revision(revision)
        objective_id = require_line(objective_id, "ID цели")
        with storage.write_lock(self.root):
            path, original, record, header = self.find(identifier)
            if record.get("objective_id") == objective_id:
                return self.summarize(path, record, detailed=True)
            if record.get("objective_id"):
                raise storage.ConflictError("Ключевой результат уже привязан к другой цели.")
            check_revision(record, revision)
            parent = self.objective(objective_id)
            self.active_plan(parent["planId"])
            if record["direction"] != parent["direction"]:
                raise ValueError("Выберите цель в том же направлении, что и ключевой результат.")
            header = storage.patch_header(header, record, {"objective_id": objective_id})
            newline = storage.header_newline(header)
            link = storage.markdown_link(parent["title"], self.root / parent["path"], path.parent)
            note = f"Цель плана — {link}"
            updated = header + (record["body"] + newline + newline + note + newline).encode()
            parsed, _ = parse_key_result(path, updated)
            state_store.apply_revision(self.root, parsed)
            result = self.summarize(path, parsed, detailed=True, parent=parent)
            storage.replace_bytes(path, original, updated)
            return result

    def link(self, identifier, task_id, revision):
        return okr_links.set_connection(self, identifier, task_id, kind="task", present=True, revision=revision)

    def unlink(self, identifier, task_id, revision):
        return okr_links.set_connection(self, identifier, task_id, kind="task", present=False, revision=revision)

    def context_project(self, identifier, project_id, *, present, revision):
        return okr_links.set_connection(self, identifier, project_id, kind="project", present=present, revision=revision)

    def measure(self, identifier, *, value, date, source, revision):
        valid_revision(revision)
        value, date = parse_number(value), measured_date(date, observed=True)
        with storage.write_lock(self.root):
            entry = self.find(identifier)
            path, _, record, _ = entry
            if not record["unit"]:
                raise ValueError("У этого результата нет основной числовой метрики. Выберите критерий.")
            checked, full_line = evidence.verify_source_line(self.root, source)
            check_quote(value, record["unit"], date, checked["quote"], full_line=full_line, allow_counts=True)
            rows, _ = read_ledger(record, root=self.root)
            observation = {"value": value, "date": date, "source": checked}
            if observation_replayed((past for _, past in rows), observation,
                                     fresh_revision=revision == record["revision"]):
                return self.summarize(path, record, detailed=True)
            check_revision(record, revision)
            chronological = [measurement_to_state(past) for _, past in reversed(rows)]
            chronological.append(measurement_to_state(observation))
            _, state_bytes = state_store.write_domain(self.root, "key_result", record["id"], "measurements", chronological)
            saved = dict(record)
            state_store.apply_revision(self.root, saved, state_bytes=state_bytes)
            return self.summarize(path, saved, detailed=True)

"""Optional key results with measured evidence and references to existing tasks."""

from datetime import date as calendar_date
from decimal import Decimal
import hashlib
import json
import re
import uuid

from . import (
    evidence,
    okr_core,
    okr_criteria,
    okr_links,
    okr_readiness,
    plan_scope_rules,
    planning,
    state_store,
    storage,
)
from .cycle_snapshots import closed_metadata
from .okr_core import (
    _AFTER_COUNT_OF,
    _BOUND_AFTER,
    _BOUND_BEFORE,
    _CLAUSE_BREAK,
    _COUNT_INTEGER,
    _COUNT_MODIFIER,
    _FIELDS,
    _GROUPED_INTEGER,
    _HISTORY_END,
    _HISTORY_START,
    _KINDS,
    _LABELS,
    _OBJECTIVE_KINDS,
    _QUANTITY,
    _RETRACTED,
    _RETRACTED_AFTER,
    _RETRACTED_BEFORE,
    _ROLE,
    _SOURCE,
    _TARGET,
    _TRAILING_TARGET,
    _UNATTAINED,
    _UNGROUP,
    _ACTUAL,
    _check_date,
    _check_quote,
    _check_revision,
    _count_in_quote,
    _dated_observation,
    _identity,
    _is_reported_quantity,
    _latest_observation,
    _ledger,
    _legacy_ledger,
    _measured_date,
    _measurement_to_state,
    _number,
    _observation_replayed,
    _parse_key_result,
    _text,
    _valid_revision,
)


class KeyResults:
    def __init__(self, root):
        self.planning = planning.Planning(root)
        self.root = self.planning.root

    def _objectives(self, plan_ids=None):
        seen = set()
        for path in storage.iter_markdown_paths(self.root, folders=_KINDS.values()):
            try:
                record, _ = storage._parse_record(path, path.read_bytes(), kinds=_OBJECTIVE_KINDS,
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
            yield {"id": identifier, "title": record["title"], "planId": _text(record.get("plan_id"), "ID плана"),
                   "direction": _text(record.get("direction"), "ID направления"), "revision": record["revision"],
                   "path": path.relative_to(self.root).as_posix(), "creation_hash": record.get("creation_hash")}

    def card_paths(self):
        for path in storage.iter_markdown_paths(self.root, folders=_KINDS.values()):
            try:
                storage._parse_record(path, path.read_bytes(), kinds=("objective", "key_result"))
            except storage.UnmanagedMarkdown:
                continue
            yield path

    def objectives(self, plan_id=None):
        with storage._vault_lock(self.root, write=False):
            selected = {plan_id} if plan_id is not None else None
            return [{k: v for k, v in o.items() if k != "creation_hash"} for o in self._objectives(selected)]

    def _objective(self, identifier):
        found = [row for row in self._objectives() if row["id"] == identifier]
        if not found:
            raise FileNotFoundError(f"Цель не найдена: {identifier}")
        return found[0]

    def _active_plan(self, identifier, *, closed_message="План закрыт. Выберите активный план."):
        path, _, record, _ = self.planning._find("plan", identifier)
        if closed_metadata(record) is not None:
            raise storage.ConflictError(closed_message)
        return path, record

    def create_objective(self, title, *, plan_id, direction, request_id=None):
        fields = {"type": "objective", "schema_version": 1, "title": _text(title, "название цели"),
                  "plan_id": _text(plan_id, "ID плана"), "direction": _text(direction, "ID направления")}
        identifier = _identity("objective", request_id, fields, fields)
        fields["id"] = identifier
        with storage._write_lock(self.root):
            if request_id is not None:
                previous = next((o for o in self._objectives() if o["id"] == identifier), None)
                if previous:
                    if previous.pop("creation_hash") != fields["creation_hash"]:
                        raise storage.ConflictError("Идентификатор запроса уже использован с другими данными.")
                    return previous
            plan_path, plan = self._active_plan(fields["plan_id"])
            area_path = storage.find_record(self.root, fields["direction"])
            area = storage.read_record(area_path)
            if area["type"] != "direction":
                raise ValueError("Укажите ID существующего направления.")
            folder = storage._inside(self.root, _OBJECTIVE_KINDS["objective"])
            body = [f'# {storage.markdown_label(fields["title"])}', '',
                    "План — " + storage.markdown_link(plan["title"], plan_path, folder), '',
                    "Направление — " + storage.markdown_link(area["title"], area_path, folder), '']
            folder.mkdir(parents=True, exist_ok=True)
            storage._publish_record(self.root, fields, "\n".join(body), kinds=_OBJECTIVE_KINDS)
            result = self._objective(identifier)
            result.pop("creation_hash")
            return result

    def _entries(self, objective_ids=None):
        seen = set()
        for path in storage.iter_markdown_paths(self.root, folders=_KINDS.values()):
            data = path.read_bytes()
            try:
                record, header = _parse_key_result(path, data, objective_ids=objective_ids)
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
        parents = {goal["id"]: goal["planId"] for goal in self._objectives(plan_ids)}
        plan_tasks = {}
        if parents:
            for kr_path, _, record, _ in self._entries(parents):
                dest = plan_tasks.setdefault(parents[record["objective_id"]], {})
                dest.update(dict.fromkeys(planning._membership(record["body"], root=self.root, record=record, card_path=kr_path)[0]))
        return {plan_id: list(tasks) for plan_id, tasks in plan_tasks.items()}

    def _active_board(self, path, plan, *, validate_dates=False):
        plan_id = plan["id"]
        goals = {o["id"]: o for o in self._objectives({plan_id})}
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
            for result_path, _, record, _ in self._entries(goals):
                goal = goals[record["objective_id"]]
                result = self._summarize(result_path, record, parent=goal, project_cache=project_cache)
                ids, _ = planning._membership(record["body"], root=self.root, record=record, card_path=result_path)
                goal["results"].append({**result, "taskIds": ids})
                linked.update(dict.fromkeys(ids))
                if not ids:
                    empty_results.append(result["id"])
        view = self.planning._view(path, plan, validate_dates=validate_dates, linked_task_ids=linked,
                                   include_readiness=True)
        self.planning._group_titles(view)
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
        with storage._vault_lock(self.root, write=False):
            path, _, record, _ = self.planning._find("plan", plan_id)
            closed = closed_metadata(record)
            historical = closed is not None
            if historical:
                plan = self.planning._view(path, record)
                structure = closed.get("okr")
                okr_readiness.enrich_frozen_contributions(plan["items"], structure)
            else:
                plan, structure = self._active_board(path, record)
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

    def _find(self, identifier):
        matches = [row for row in self._entries() if row[2]["id"] == identifier]
        if not matches:
            raise FileNotFoundError(f"Ключевой результат не найден: {identifier}")
        return matches[0]

    def _summarize(self, path, record, detailed=False, parent=None, project_cache=None):
        rows, _ = _ledger(record, root=self.root)
        # Markdown shows the newest first. When two observations share a date,
        # the one added last sits above its predecessor.
        history = sorted((row for _, row in reversed(rows)), key=lambda row: row["date"])
        measurement = _latest_observation(history)
        if not detailed:
            history = [measurement] if measurement else []
        for row in history:
            source = row["source"]
            try:
                row["source"] = evidence.resolve_source(self.root, source)
            except (ValueError, OSError):
                row["source"] = {**source, "unavailable": True}
        result = {k: record[k] for k in _LABELS}
        result.update(objectiveId=record.get("objective_id"), planId=None)
        if result["objectiveId"]:
            if parent is None:
                try:
                    parent = self._objective(result["objectiveId"])
                except FileNotFoundError:
                    result["missingObjective"] = True
            if parent is not None:
                result.update(objective=parent["title"], direction=parent["direction"], planId=parent["planId"])
        target = record.get("target")
        result.update(path=path.relative_to(self.root).as_posix(), revision=record["revision"],
                      target=target, targetLine=record["field_lines"]["target"] if target is not None else None,
                      measurement=measurement)
        if detailed:
            ids, _ = planning._membership(record["body"], root=self.root, record=record, card_path=path)
            needed = set(ids)
            tasks = {r["id"]: {"id": r["id"], "title": r["title"], "path": p.relative_to(self.root).as_posix()}
                     for p, _, r, _ in self.planning._entries("task") if r["id"] in needed} if ids else {}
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
        with storage._vault_lock(self.root, write=False):
            parents = {o["id"]: o for o in self._objectives()}
            results = []
            project_cache = {}
            for path, _, record, _ in self._entries():
                parent = parents.get(record.get("objective_id"))
                area = parent["direction"] if parent else record["direction"]
                if direction is None or direction == area:
                    results.append(self._summarize(path, record, parent=parent, project_cache=project_cache))
            return results

    def show(self, identifier):
        with storage._vault_lock(self.root, write=False):
            path, _, record, _ = self._find(identifier)
            return self._summarize(path, record, detailed=True)

    def show_objective(self, identifier):
        with storage._vault_lock(self.root, write=False):
            goal = self._objective(identifier)
            goal.pop("creation_hash", None)
            project_cache = {}
            results = []
            for result_path, _, record, _ in self._entries({goal["id"]}):
                summary = self._summarize(result_path, record, parent=goal, project_cache=project_cache)
                ids, _ = planning._membership(record["body"], root=self.root, record=record, card_path=result_path)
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
        fields = {"type": "key_result", "schema_version": 1, "title": _text(title, "название результата")}
        if objective_id is not None:
            if objective is not None or direction is not None:
                raise ValueError("Для цели по ID направление и название читаются из её карточки.")
            fields["objective_id"] = _text(objective_id, "ID цели")
        else:
            fields["objective"] = _text(objective, "цель")
        if unit is not None:
            fields["unit"] = _text(unit, "единицу измерения")
        elif target is not None:
            raise ValueError("Для числового ориентира укажите единицу измерения.")
        if objective_id is None:
            fields["direction"] = _text(direction, "ID направления")
        if target is not None:
            fields["target"] = _number(target)
        if not isinstance(task_ids, (tuple, list)):
            raise ValueError("Передайте список ID существующих задач.")
        ids = list(dict.fromkeys(_text(k, "ID задачи") for k in task_ids))
        identifier = _identity("key-result", request_id, fields, [fields, ids])
        fields["id"] = identifier
        with storage._write_lock(self.root):
            if request_id is not None:
                try:
                    path, _, existing, _ = self._find(identifier)
                except FileNotFoundError:
                    pass
                else:
                    if existing.get("creation_hash") != fields["creation_hash"]:
                        raise storage.ConflictError("Идентификатор запроса уже использован с другими данными.")
                    return self._summarize(path, existing, detailed=True)
            parent = None
            if objective_id is not None:
                parent = self._objective(fields["objective_id"])
                self._active_plan(parent["planId"])
                fields.update(objective=parent["title"], direction=parent["direction"])
            folder = storage._inside(self.root, _KINDS["key_result"])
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
            created_path = storage._publish_record(self.root, fields, "\n".join(body), kinds=_KINDS)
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
        saved, _ = _parse_key_result(path, updated)
        state_store.apply_revision(self.root, saved)
        result = self._summarize(path, saved, detailed=True)
        storage.replace_bytes(path, data, updated)
        return result

    def assign_objective(self, identifier, objective_id, revision):
        _valid_revision(revision)
        objective_id = _text(objective_id, "ID цели")
        with storage._write_lock(self.root):
            path, original, record, header = self._find(identifier)
            if record.get("objective_id") == objective_id:
                return self._summarize(path, record, detailed=True)
            if record.get("objective_id"):
                raise storage.ConflictError("Ключевой результат уже привязан к другой цели.")
            _check_revision(record, revision)
            parent = self._objective(objective_id)
            self._active_plan(parent["planId"])
            if record["direction"] != parent["direction"]:
                raise ValueError("Выберите цель в том же направлении, что и ключевой результат.")
            header = storage._patch_header(header, record, {"objective_id": objective_id})
            newline = storage.header_newline(header)
            link = storage.markdown_link(parent["title"], self.root / parent["path"], path.parent)
            note = f"Цель плана — {link}"
            updated = header + (record["body"] + newline + newline + note + newline).encode()
            parsed, _ = _parse_key_result(path, updated)
            state_store.apply_revision(self.root, parsed)
            result = self._summarize(path, parsed, detailed=True, parent=parent)
            storage.replace_bytes(path, original, updated)
            return result

    def link(self, identifier, task_id, revision):
        return okr_links.set_connection(self, identifier, task_id, kind="task", present=True, revision=revision)

    def unlink(self, identifier, task_id, revision):
        return okr_links.set_connection(self, identifier, task_id, kind="task", present=False, revision=revision)

    def context_project(self, identifier, project_id, *, present, revision):
        return okr_links.set_connection(self, identifier, project_id, kind="project", present=present, revision=revision)

    def measure(self, identifier, *, value, date, source, revision):
        _valid_revision(revision)
        value, date = _number(value), _measured_date(date, observed=True)
        with storage._write_lock(self.root):
            entry = self._find(identifier)
            path, _, record, _ = entry
            if not record["unit"]:
                raise ValueError("У этого результата нет основной числовой метрики. Выберите критерий.")
            checked, full_line = evidence.verify_source_line(self.root, source)
            _check_quote(value, record["unit"], date, checked["quote"], full_line=full_line, allow_counts=True)
            rows, _ = _ledger(record, root=self.root)
            observation = {"value": value, "date": date, "source": checked}
            if _observation_replayed((past for _, past in rows), observation,
                                     fresh_revision=revision == record["revision"]):
                return self._summarize(path, record, detailed=True)
            _check_revision(record, revision)
            chronological = [_measurement_to_state(past) for _, past in reversed(rows)]
            chronological.append(_measurement_to_state(observation))
            _, state_bytes = state_store.write_domain(self.root, "key_result", record["id"], "measurements", chronological)
            saved = dict(record)
            state_store.apply_revision(self.root, saved, state_bytes=state_bytes)
            return self._summarize(path, saved, detailed=True)

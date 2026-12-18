"""Optional key results with measured evidence and references to existing tasks."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Collection, Iterator, List, Mapping, Sequence

from .contracts import CardEntry, Objective
from .metric_bindings import metric_bindings
from .plan_outcomes import outcome_events, project_outcome
from . import okr_core, okr_criteria, okr_links, okr_readiness
from ..core.types import Record
from ..core import (
    state_store,
    storage,
)
from ..work import api as plan_core
from . import readiness_api
from ..work.api import closed_metadata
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
    def __init__(self, root: Path | str) -> None:
        self.planning = plan_core.PlanStore(root, readiness_api)
        self.root = self.planning.root

    def iter_objectives(self, plan_ids: Collection[str] | None = None) -> Iterator[Objective]:
        yield from okr_core.iter_objectives(self.root, plan_ids)

    def card_paths(self) -> Iterator[Path]:
        for path in storage.iter_markdown_paths(self.root, folders=KR_KINDS.values()):
            try:
                storage.parse_record(path, path.read_bytes(), kinds=("objective", "key_result"))
            except storage.UnmanagedMarkdown:
                continue
            yield path

    def objectives(self, plan_id: str | None = None) -> list[dict[str, Any]]:
        with storage.vault_lock(self.root, write=False):
            selected = {plan_id} if plan_id is not None else None
            return [{k: v for k, v in o.items() if k != "creation_hash"} for o in self.iter_objectives(selected)]

    def objective(self, identifier: str) -> Objective:
        found = [row for row in self.iter_objectives() if row["id"] == identifier]
        if not found:
            raise FileNotFoundError(f"Цель не найдена: {identifier}")
        return found[0]

    def active_plan(
        self, identifier: str, *, closed_message: str = "План закрыт. Выберите активный план.",
    ) -> tuple[Path, Record]:
        path, _, record, _ = self.planning.find("plan", identifier)
        if closed_metadata(record) is not None:
            raise storage.ConflictError(closed_message)
        return path, record

    def create_objective(
        self, title: str, *, plan_id: str, direction: str, request_id: str | None = None,
    ) -> Objective:
        fields: dict[str, Any] = {"type": "objective", "schema_version": 1, "title": require_line(title, "название цели"),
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
            state_store.create_record(self.root, fields, "\n".join(body), kinds=OBJECTIVE_KINDS)
            result = self.objective(identifier)
            result.pop("creation_hash")
            return result

    def entries(self, objective_ids: Collection[str] | None = None) -> Iterator[CardEntry]:
        yield from okr_core.iter_key_results(self.root, objective_ids)

    def plan_task_ids(self, plan_ids: Collection[str]) -> dict[str, list[str]]:
        return okr_core.plan_task_ids(self.root, plan_ids)

    def active_board(
        self, path: Path, plan: Mapping[str, Any], *, validate_dates: bool = False,
        metric_history: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        catalog = storage.HeaderCatalog()
        plan_id = plan["id"]
        goals = {o["id"]: o for o in self.iter_objectives({plan_id})}
        directions = {goal["direction"] for goal in goals.values()}
        names = {r["id"]: r["title"] for r in storage.record_headers(self.root, ("direction",), directions, catalog=catalog)}
        for goal in goals.values():
            goal["directionTitle"] = names.get(goal["direction"])
            goal.pop("creation_hash")
            goal["results"] = []
        linked = {}
        empty_results = []
        if goals:
            project_cache: dict[str, dict[str, Any]] = {}
            for result_path, _, record, _ in self.entries(goals):
                goal = goals[record["objective_id"]]
                result = self.summarize(result_path, record, parent=goal, project_cache=project_cache,
                                        catalog=catalog, metric_history=metric_history)
                ids, _ = plan_core.membership(record["body"], root=self.root, record=record, card_path=result_path)
                goal["results"].append({**result, "taskIds": ids})
                linked.update(dict.fromkeys(ids))
                if not ids:
                    empty_results.append(result["id"])
        view = self.planning.plan_view(path, plan, validate_dates=validate_dates, linked_task_ids=linked,
                                   include_readiness=True, catalog=catalog)
        self.planning.group_titles(view, catalog=catalog)
        items = view["items"]
        gaps = {"unlinkedTaskIds": [t["id"] for t in items if t["id"] not in linked],
                "missingTaskIds": [t["id"] for t in items if t.get("missing")],
                "emptyObjectiveIds": [o["id"] for o in goals.values() if not o["results"]],
                "emptyResultIds": empty_results}
        structure: dict[str, Any] = {"objectives": list(goals.values()), "gaps": gaps}
        outcomes = outcome_events(self.root, plan_id)
        if outcomes:
            for objective in structure["objectives"]:
                if entries := okr_core.effective_history(outcomes.get("objective/" + objective["id"], ()), "changedOn"):
                    objective["outcome"] = project_outcome(self.root, entries)
                for kr in objective["results"]:
                    if entries := okr_core.effective_history(outcomes.get("result/" + kr["id"], ()), "changedOn"):
                        kr["outcome"] = project_outcome(self.root, entries)
        # Metric ownership is part of scoring even in compact reads with no measurement history.
        bindings = metric_bindings(self.root, plan_id) if metric_history or outcomes else []
        if bindings:
            structure["metricBindings"] = bindings
        exclusions = plan_core.decisions(plan, root=self.root)
        if exclusions:
            view["exclusions"] = exclusions
        okr_readiness.enrich_board(self.root, view, structure)
        if not metric_history:
            structure.pop("metricBindings", None)
        return view, structure

    def board(self, plan_id: str, *, metric_history: bool = False) -> dict[str, Any]:
        with storage.vault_lock(self.root, write=False):
            path, _, record, _ = self.planning.find("plan", plan_id)
            closed = closed_metadata(record)
            historical = closed is not None
            if closed is not None:
                plan = self.planning.plan_view(path, record)
                # Board enrichment and history projection must not alter a cached sealed snapshot.
                structure = okr_core.visible_snapshot(self.root, closed.get("okr"), compact_metrics=not metric_history)
                okr_readiness.enrich_frozen_contributions(plan["items"], structure)
                if structure and not metric_history:
                    # Preserve the compact shape of ordinary OKR reads after closing a plan.
                    structure.pop("metricBindings", None)
            else:
                plan, structure = self.active_board(path, record, metric_history=metric_history)
            okr_readiness.add_board_shares(structure)
            items = plan.pop("items")
            empty: dict[str, Any] = {"objectives": [], "gaps": {"unlinkedTaskIds": [], "emptyObjectiveIds": [],
                                                "missingTaskIds": [t["id"] for t in items if t.get("missing")],
                                                "emptyResultIds": []}}
            board = structure if structure is not None else empty
            needs_review = [row["id"] for row in items
                            if ((row.get("readiness") or {}).get("source") or {}).get("unavailable")]
            if needs_review:
                board["gaps"]["unavailableReadinessTaskIds"] = needs_review
            return {"plan": plan, "historical": historical, "hierarchyRecorded": structure is not None,
                    "items": items, **board}

    def find(self, identifier: str) -> CardEntry:
        matches = [row for row in self.entries() if row[2]["id"] == identifier]
        if not matches:
            raise FileNotFoundError(f"Ключевой результат не найден: {identifier}")
        return matches[0]

    def standalone_entry(self, identifier: str) -> CardEntry:
        """A missing objective card never makes a plan result an independent result."""
        entry = self.find(identifier)
        if entry[2].get("objective_id"):
            raise storage.ConflictError("КР связан с целью. Укажите её план и перечитайте строку.")
        return entry

    def summarize(
        self, path: Path, record: Record, detailed: bool = False, parent: Objective | None = None,
        project_cache: dict[str, dict[str, Any]] | None = None, *, catalog: storage.HeaderCatalog | None = None,
        metric_history: bool = False, criteria: dict[str, dict[str, Any]] | None = None,
        ledger: list[tuple[None, dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        rows = read_ledger(record, root=self.root)[0] if ledger is None else ledger
        # Markdown shows the newest first. When two observations share a date,
        # the one added last sits above its predecessor.
        history = sorted((row for _, row in reversed(rows)), key=lambda row: row["date"])
        measurement = latest_observation(history)
        if criteria is None:
            criteria, _ = okr_criteria.read_criteria(record, root=self.root)
        primary_calendar = any(c.get("primary") and c.get("period") in ("month", "quarter") for c in criteria.values())
        if not detailed and not metric_history and not primary_calendar:
            history = [measurement] if measurement else []
        elif not detailed:
            history = okr_core.effective_history(history)
        records: dict[Path, Any] = {}
        for row in history:
            row["source"] = okr_core.observation_reference(self.root, row["source"], records=records)
        result: dict[str, Any] = {"id": record["id"], "title": record["title"], "objective": record["objective"],
                                  "direction": record["direction"], "unit": record["unit"]}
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
            tasks = {
                r["id"]: {"id": r["id"], "title": r["title"], "path": p.relative_to(self.root).as_posix(),
                          **({"project": r["project"]} if r.get("project") else {})}
                for p, _, r, _ in self.planning.entries("task", needed)
            } if ids else {}
            result["tasks"] = [tasks.get(k, {"id": k, "title": None, "path": None, "missing": True}) for k in ids]
            result["history"] = history
        result["contextProjects"] = okr_links.context_projects(self.root, record, project_cache, catalog=catalog)
        result.update(okr_criteria.summarize(self.root, record, history, detailed, include_history=metric_history,
                                             records=records, criteria=criteria),
                      **okr_readiness.weight_fields(record, root=self.root))
        primary = next((c for c in result["criteria"] if c.get("primary")), None)
        if primary and primary.get("status"):
            result["measurement"] = primary["measurement"]
        if metric_history and history and not any(c["primary"] for c in result["criteria"]):
            result["history"] = history
        return result

    def add_criterion(
        self, identifier: str, *, title: str, kind: str, revision: str, request_id: str,
        unit: str | None = None, operator: str | None = None, target: object = None, primary: bool = False,
        baseline: dict[str, Any] | None = None, weight: str | int | float | None = None,
        period: str = "point", mode: str = "once", ratio: bool = False,
        actor: str | None = None, owner_confirmed: bool = False, source: object = None, reason: str | None = None,
    ) -> dict[str, Any]:
        return okr_criteria.add_criterion(
            self, identifier, title=title, kind=kind, revision=revision, request_id=request_id, unit=unit,
            operator=operator, target=target, primary=primary, baseline=baseline, weight=weight,
            period=period, mode=mode, ratio=ratio,
            actor=actor, owner_confirmed=owner_confirmed, source=source, reason=reason,
        )

    def observe_criterion(
        self, identifier: str, criterion_id: str, *, value: object = None, date: str, source: object,
        revision: str, baseline: bool = False, numerator: object = None, denominator: object = None,
    ) -> dict[str, Any]:
        return okr_criteria.observe_criterion(
            self, identifier, criterion_id, value=value, date=date, source=source, revision=revision,
            baseline=baseline, numerator=numerator, denominator=denominator,
        )

    def set_criterion_target(
        self, identifier: str, criterion_id: str, *, operator: str, target: object, revision: str,
        unit: str | None = None, period: str | None = None, mode: str | None = None, ratio: bool | None = None,
        actor: str | None = None, owner_confirmed: bool = False, source: object = None, reason: str | None = None,
    ) -> dict[str, Any]:
        return okr_criteria.set_criterion_target(
            self, identifier, criterion_id, operator=operator, target=target, revision=revision,
            unit=unit, period=period, mode=mode, ratio=ratio,
            actor=actor, owner_confirmed=owner_confirmed, source=source, reason=reason,
        )

    def set_criterion_weight(
        self, identifier: str, criterion_id: str, *, weight: str | int | float | None, revision: str,
    ) -> dict[str, Any]:
        return okr_criteria.set_criterion_weight(
            self, identifier, criterion_id, weight=weight, revision=revision,
        )

    def resolve_criterion(
        self, identifier: str, criterion_id: str, *, resolution: str, date: str, revision: str,
        source: object = None, reason: str | None = None, actor: str = "manual", owner_confirmed: bool = True,
    ) -> dict[str, Any]:
        return okr_criteria.resolve_criterion(
            self, identifier, criterion_id, resolution=resolution, date=date, revision=revision, source=source,
            reason=reason, actor=actor, owner_confirmed=owner_confirmed,
        )

    def list(self, direction: str | None = None) -> list[dict[str, Any]]:
        with storage.vault_lock(self.root, write=False):
            parents = {o["id"]: o for o in self.iter_objectives()}
            results = []
            project_cache: dict[str, dict[str, Any]] = {}
            for path, _, record, _ in self.entries():
                parent = parents.get(record["objective_id"]) if record.get("objective_id") else None
                area = parent["direction"] if parent else record["direction"]
                if direction is None or direction == area:
                    results.append(self.summarize(path, record, parent=parent, project_cache=project_cache))
            return results

    def show(self, identifier: str) -> dict[str, Any]:
        with storage.vault_lock(self.root, write=False):
            path, _, record, _ = self.find(identifier)
            return self.summarize(path, record, detailed=True)

    def criterion_page(
        self, identifier: str, criterion_id: str, *, history: str | None = None, limit: int = 20, offset: int = 0,
    ) -> dict[str, Any]:
        with storage.vault_lock(self.root, write=False):
            path, _, record, _ = self.find(identifier)
            return okr_criteria.criterion_page(self.root, path, record, criterion_id, history, limit, offset)

    def show_objective(self, identifier: str) -> dict[str, Any]:
        with storage.vault_lock(self.root, write=False):
            goal = self.objective(identifier)
            goal.pop("creation_hash", None)
            project_cache: dict[str, dict[str, Any]] = {}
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

    def _task_link(self, directory: Path, task_id: str) -> tuple[str, str]:
        task = self.planning.task(task_id)
        link = storage.markdown_link(task["title"], self.root / task["path"], directory)
        return f"- {link}", task["path"]

    def create(
        self, title: str, *, unit: str | None = None, objective: str | None = None, objective_id: str | None = None,
        direction: str | None = None, target: object = None, task_ids: Sequence[str] = (),
        request_id: str | None = None,
    ) -> dict[str, Any]:
        fields: dict[str, Any] = {"type": "key_result", "schema_version": 1, "title": require_line(title, "название результата")}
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
                _, plan = self.active_plan(parent["planId"])
                okr_links.check_initiatives(self.root, plan, ids)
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
            members = [{"id": tid, "path": tpath} for tid, (_, tpath) in zip(ids, task_links)]
            state_store.create_record(
                self.root, fields, "\n".join(body), kinds=KR_KINDS, state={"members": members} if members else None,
            )
            return self.show(identifier)

    def _insert(self, entry: CardEntry, position: int, line: str) -> dict[str, Any]:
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

    def assign_objective(self, identifier: str, objective_id: str, revision: str) -> dict[str, Any]:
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
            _, plan = self.active_plan(parent["planId"])
            if record["direction"] != parent["direction"]:
                raise ValueError("Выберите цель в том же направлении, что и ключевой результат.")
            ids, _ = plan_core.membership(record["body"], root=self.root, record=record, card_path=path)
            okr_links.check_initiatives(self.root, plan, ids)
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

    def link(self, identifier: str, task_id: str, revision: str) -> dict[str, Any]:
        return okr_links.set_connection(self, identifier, task_id, kind="task", present=True, revision=revision)

    def unlink(self, identifier: str, task_id: str, revision: str) -> dict[str, Any]:
        return okr_links.set_connection(self, identifier, task_id, kind="task", present=False, revision=revision)

    def prepare_project_context(
        self, identifier: str, project_id: str, *, plan_id: str, revision: str, plan_changes: bool,
    ) -> tuple[str, List[plan_core.FileChange]]:
        return self._prepare_plan_link(identifier, project_id, plan_id=plan_id, revision=revision,
                                       kind="project", present=True, plan_changes=plan_changes)

    def prepare_task_link(
        self, identifier: str, task_id: str, *, plan_id: str, revision: str, present: bool,
    ) -> tuple[str, List[plan_core.FileChange]]:
        """Validate the exact KR and stage its task edge inside a locked plan edit."""
        return self._prepare_plan_link(identifier, task_id, plan_id=plan_id, revision=revision,
                                       kind="task", present=present, plan_changes=True)

    def _prepare_plan_link(
        self, identifier: str, linked_id: str, *, plan_id: str, revision: str, kind: str,
        present: bool, plan_changes: bool,
    ) -> tuple[str, List[plan_core.FileChange]]:
        valid_revision(revision)
        linked_id = require_line(linked_id, "ID связи")
        if type(present) is not bool:
            raise ValueError("Укажите добавление или снятие связи.")
        entry = self.find(require_line(identifier, "ID ключевого результата"))
        record = entry[2]
        objective = record.get("objective_id")
        if not objective or self.objective(objective)["planId"] != plan_id:
            raise storage.ConflictError("Ключевой результат не входит в выбранный план.")
        if plan_changes:
            # Even an existing KR link must still match the decision the owner read.
            self.active_plan(plan_id)
            check_revision(record, revision)
        prepared = okr_links.prepare_connection(
            self, entry, linked_id, kind=kind, present=present, revision=revision
        )
        if prepared is None:
            return record["revision"], []
        path, before, after, saved, state = prepared
        state_path, old_state, new_state = state
        state_store.apply_revision(self.root, saved, state_bytes=new_state)
        return saved["revision"], [(path, before, after), (state_path, old_state, new_state, path)]

    def context_project(self, identifier: str, project_id: str, *, present: bool, revision: str) -> dict[str, Any]:
        return okr_links.set_connection(self, identifier, project_id, kind="project", present=present, revision=revision)

    def measure(
        self, identifier: str, *, value: object = None, date: str, source: object, revision: str,
        numerator: object = None, denominator: object = None,
    ) -> dict[str, Any]:
        valid_revision(revision)
        with storage.write_lock(self.root):
            entry = self.find(identifier)
            path, _, record, _ = entry
            if not record["unit"]:
                raise ValueError("У этого результата нет основной числовой метрики. Выберите критерий.")
            criteria, _ = okr_criteria.read_criteria(record, root=self.root)
            primary = next((c for c in criteria.values() if c["primary"]), {"kind": "numeric", "unit": record["unit"]})
            observation = okr_criteria.check_observation(self.root, primary, value, date, source,
                                                         numerator=numerator, denominator=denominator)
            # Replay must also verify the saved excerpt without the surrounding source.
            if not primary.get("ratio"):
                check_quote(observation["value"], record["unit"], date, observation["source"]["quote"], allow_counts=True)
            else:
                okr_core.ratio_measurement(numerator, denominator, date, observation["source"]["quote"])
            rows, _ = read_ledger(record, root=self.root)
            if observation_replayed((past for _, past in rows), observation,
                                     fresh_revision=revision == record["revision"]):
                return self.summarize(path, record, detailed=True)
            check_revision(record, revision)
            chronological = [measurement_to_state(past) for _, past in reversed(rows)]
            chronological.append(measurement_to_state(observation))
            target, before, after = state_store.prepare_domains(
                self.root, "key_result", identifier, {"measurements": chronological},
            )
            saved = state_store.apply_revision(self.root, record.copy(), state_bytes=after)
            receipt = self.summarize(path, saved, detailed=True, ledger=[(None, observation), *rows])
            okr_core.check_write_base(self.root, entry, before)
            target.parent.mkdir(parents=True, exist_ok=True)
            storage.replace_bytes(target, before, after)
            return receipt

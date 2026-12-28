"""Resolve a fact's explicit addressees and the rows that inherit it from work."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Iterator

from ..core import evidence, link_sections, storage
from ..core.markdown_sections import prose_lines
from ..core.text_utils import normalize, require_line
from ..core.types import IntakeStepError, ReasonCode
from ..okr.api import KeyResults, has_project_context
from ..planning.api import Planning, board_tasks, membership, outline

KINDS = ("task", "key_result", "objective", "group", "plan", "project", "direction")
STREAMS = ("project", "direction")
TARGET_FIELDS = {"kind", "id", "plan_id", "text", "summary", "revision", "project_quote"}


def identity(target: dict[str, Any]) -> dict[str, Any]:
    return {key: target[key] for key in ("kind", "id", "plan_id") if target.get(key)}


def _key(target: dict[str, Any]) -> tuple[str, str, str]:
    return target["kind"], target["id"], target.get("plan_id", "") if target["kind"] == "group" else ""


def _check(condition: bool, reason_code: ReasonCode = "invalid_target_link") -> None:
    if not condition:
        raise IntakeStepError("Связь с направлением, проектом или указанной работой не подтверждена.", reason_code=reason_code)


def _contexts(result: dict[str, Any]) -> set[str]:
    return {row["id"] for row in result["contextProjects"] if not row.get("missing")}


def _linked_to(root: Path, destination: str, origin: str) -> bool:
    """Only an explicit incoming project link, outside generated histories and inline code."""
    path = storage.find_record(root, destination)
    lines = [text for _, text in prose_lines(storage.read_record(path)["body"].splitlines())
             if not text.startswith(("    ", "\t"))]
    for heading in ("## Связанные проекты", "## Related projects"):
        links, _ = link_sections.read_clean_bullet_links(
            root, path, lines, heading, allowed_kinds=("project",), target_prefixes=("Projects/",),
        )
        if origin in links:
            return True
    return False


def needs_joint_write(root: Path, action: dict[str, Any]) -> bool:
    """Include incomplete routes, so a missing project cannot leave one side updated."""
    targets = action.get("targets", [])
    if not isinstance(targets, list):
        raise IntakeStepError("Для targets укажите список объектов.", reason_code="invalid_target_link")
    cards = [t for t in targets if isinstance(t, dict) and t.get("kind") in ("project", "task")]
    if action["kind"] == "direction_event" and action.get("project"):
        raise IntakeStepError("Для события проекта укажите project_event.", reason_code="invalid_target_link")
    if action["kind"] == "project_event" and len(cards) == 1 and cards[0]["kind"] == "task":
        try:
            task = require_line(cards[0].get("id"), "ID работы")
            task_rec = Planning(root).task(task)
        except (ValueError, FileNotFoundError) as error:
            raise IntakeStepError(str(error), reason_code="invalid_target_link") from error
        if task_rec.get("project") != action.get("project"):
            raise IntakeStepError("Укажите проект затронутой работы и его основание в targets.", reason_code="invalid_target_link")
    return ("fact_key" in action and action["kind"] in ("project_event", "direction_event")
            or any("project_quote" in t for t in cards)
            or action["kind"] == "project_event" and any(
                t["kind"] == "project" and t.get("id") != action.get("project") for t in cards)
            or action["kind"] in ("project_event", "direction_event") and len(cards) > 1
            or "same_as" in action and (len(cards) > 1 or any(t["kind"] == "task" for t in cards)))


class LinkedTargets:
    """Membership is evidence of visibility, never permission to copy a fact to a sibling."""

    def __init__(self, root: Path, fact: dict[str, Any]) -> None:
        self.root = root
        self.direction = fact["direction"]
        self.okr = KeyResults(root)
        self.boards: dict[str, dict[str, Any]] = {}
        self.origin = fact.get("origin_id")
        self.project: str | None = None
        self.tasks: set[str] = set()
        self.parents: set[str] = set()
        self.requested: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._fact_sources: list[dict[str, Any]] = list(fact.get("sources") or ())
        self._quote_resolved_projects: set[str] = set()
        if self.origin:
            kind = "direction" if self.origin == self.direction else "project"
            if kind == "project":
                self.project = self.origin
            self.requested[kind, self.origin, ""] = {"kind": kind, "id": self.origin}
        # A proposed project target cannot establish the provenance of a direction
        # event. For same_as only the previously verified original supplies the ID.
        self.source_project = self.project
        if not self.origin and fact.get("same_as") is True:
            self.source_project = fact.get("corroborating_project_id")
        targets = fact.get("targets", [])
        if not isinstance(targets, list):
            raise IntakeStepError("Укажите список адресатов факта.", reason_code="invalid_target_link")
        for raw in targets:
            self._include(raw)
        if not self.requested:
            raise IntakeStepError("Укажите хотя бы одного адресата факта.", reason_code="invalid_target_link")
        self.project = self.source_project
        self.shared: dict[str, str] = {}
        self.task_ids = {row["id"] for row in self.requested.values() if row["kind"] == "task"}
        projects = [row for row in self.requested.values() if row["kind"] == "project"]
        extra = [row for row in projects if row["id"] != self.project]
        if not self.project and len(projects) + len(self.task_ids) > 1:
            addressed = {p["id"] for p in projects}
            parents = {r["project"] for _, _, r, _ in self.okr.planning.entries("task", self.task_ids)
                       if r.get("project")}
            if len(addressed | parents) > 1 and not parents <= addressed:
                raise IntakeStepError("Укажите каждый затронутый проект и его основание отдельно от работ.", reason_code="invalid_target_link")
        if extra and (self.project or len(extra) > 1 or any("project_quote" in t for t in extra)):
            self._confirm_projects(fact, extra)
        elif not self.project and fact.get("same_as") and len(projects) == 1:
            self.project = projects[0]["id"]

    def _project_cards_and_names(self) -> tuple[dict[str, dict[str, Any]], dict[str, set[str]]]:
        cards = {r["id"]: r for r in storage.record_headers(self.root, ("project",))}
        names: dict[str, set[str]] = {}
        for key, card in cards.items():
            for label in (card["title"], *card["aliases"]):
                names.setdefault(normalize(label), set()).add(key)
        return cards, names

    def _resolve_project_by_quote(self, name: str) -> str:
        _, names = self._project_cards_and_names()
        matched = names.get(normalize(name), set())
        if len(matched) > 1:
            raise IntakeStepError(
                "Название проекта неоднозначно. Укажите явный ID проекта.",
                reason_code="ambiguous_target",
            )
        if len(matched) != 1:
            raise IntakeStepError(
                "Для проекта без ID укажите однозначное название или алиас в project_quote.",
                reason_code="invalid_target_link",
            )
        token = re.compile(r"(?<!\w)" + re.escape(name) + r"(?!\w)")
        if not any(evidence.is_original_path(ref["path"]) and token.search(ref["quote"])
                   for ref in self._fact_sources):
            raise IntakeStepError(
                "Название проекта не найдено в проверенных общих цитатах оригинала.",
                reason_code="invalid_target_link",
            )
        return next(iter(matched))

    def _confirm_projects(self, fact: dict[str, Any], targets: list[dict[str, Any]]) -> None:
        cards, _ = self._project_cards_and_names()
        for target in targets:
            key = target["id"]
            if target.get("ambiguous"):
                raise IntakeStepError("Разные варианты записи для одной карточки.", reason_code="ambiguous_target")
            if key not in cards or not target.get("revision"):
                raise IntakeStepError("Для каждого проекта нужны его ID и ревизия.", reason_code="invalid_target_link")
            try:
                direction = require_line(cards[key].get("direction"), "направление проекта")
            except ValueError as error:
                raise IntakeStepError(str(error), reason_code="invalid_target_link") from error
            if direction != self.direction:
                if not self.source_project or not _linked_to(self.root, key, self.source_project):
                    raise IntakeStepError(
                        "В проекте другого направления нужна действующая ссылка на исходный проект.",
                        reason_code="invalid_target_link",
                    )
                if any(not evidence.is_original_path(s["path"]) for s in fact["sources"]):
                    raise IntakeStepError(
                        "Между направлениями используются только общие цитаты оригиналов.",
                        reason_code="invalid_target_link",
                    )
            self.shared[key] = direction

    def _include(self, raw: dict[str, Any]) -> None:
        if not isinstance(raw, dict) or raw.get("kind") not in KINDS:
            raise IntakeStepError(
                "Допустимы только карточки работ, КР, целей, групп, планов, проектов и направлений.",
                reason_code="invalid_target_link",
            )
        if set(raw) - TARGET_FIELDS or "project_quote" in raw and raw["kind"] != "project":
            raise IntakeStepError("Недопустимые поля адресата факта.", reason_code="invalid_target_link")
        try:
            target = {key: require_line(value, key) for key, value in raw.items() if value is not None}
            if target["kind"] == "project" and "id" not in target and "project_quote" in target:
                resolved_id = self._resolve_project_by_quote(target["project_quote"])
                target["id"] = resolved_id
                self._quote_resolved_projects.add(resolved_id)
            else:
                target["id"] = require_line(raw.get("id"), "ID адресата")
            if target["kind"] == "group":
                target["plan_id"] = require_line(raw.get("plan_id"), "план группы")
        except IntakeStepError:
            raise
        except ValueError as error:
            raise IntakeStepError(str(error), reason_code="invalid_target_link") from error
        previous = self.requested.setdefault(_key(target), {})
        plans = set(previous.get("plans", ()))
        if target["kind"] == "task" and target.get("plan_id"):
            plans.add(target.pop("plan_id"))
        if any(previous.get(k, v) != v for k, v in target.items()):
            previous["ambiguous"] = True
        previous.update(target, plans=plans)

    def board(self, plan_id: str) -> dict[str, Any]:
        if plan_id not in self.boards:
            self.boards[plan_id] = self.okr.board(plan_id)
        return self.boards[plan_id]

    def ordered(self) -> list[dict[str, Any]]:
        return sorted(self.requested.values(), key=lambda row: KINDS.index(row["kind"]))

    def _context_result(self, card: dict[str, Any], target: dict[str, Any]) -> None:
        """Only an explicit, live project link on this particular KR bridges directions."""
        project = self.source_project
        if not project or project not in _contexts(card):
            raise IntakeStepError(
                "Для КР другого направления нужна прямая связь с исходным проектом в контексте этого КР.",
                reason_code="invalid_target_link",
            )
        path, _, record, _ = self.okr.find(card["id"])
        if not has_project_context(self.root, path, record, project):
            raise IntakeStepError("Проверьте действующую связь проекта в карточке КР.", reason_code="invalid_target_link")
        target.update(contextProjectId=project, targetDirectionId=card["direction"])

    def resolve(self, target: dict[str, Any]) -> set[str]:
        """Validate one explicit card. Return work whose journal is visible on the row."""
        kind, identifier, plan = target["kind"], target["id"], target.get("plan_id")
        if target.get("ambiguous"):
            raise IntakeStepError("Разные варианты записи для одной карточки.", reason_code="ambiguous_target")
        if kind in STREAMS:
            headers = list(storage.record_headers(self.root, (kind,), {identifier}))
            _check(len(headers) == 1)
            record = headers[0]
            _check(plan is None)
            if kind == "direction":
                _check(identifier == self.direction)
            else:
                if identifier in self.shared:
                    self._shared_target(target, identifier, record.get("direction"))
                else:
                    _check(record.get("direction") == self.direction and self.project in (None, identifier))
                if self.task_ids and identifier not in (self.origin, self.source_project) and identifier not in self.shared:
                    _check(identifier in self.parents)
            return set()
        if kind == "task":
            try:
                task = self.okr.planning.task(identifier)
            except (ValueError, FileNotFoundError) as error:
                raise IntakeStepError(str(error), reason_code="invalid_target_link") from error
            if task.get("project") in self.shared:
                self._shared_target(target, task["project"], task.get("direction"))
            else:
                _check(task.get("direction") == self.direction)
                _check(self.project is None or task.get("project") == self.project)
            for pid in target.get("plans", ()):
                try:
                    board = self.board(pid)
                except (ValueError, FileNotFoundError) as error:
                    raise IntakeStepError(str(error), reason_code="invalid_target_link") from error
                _check(any(row["id"] == identifier for row in board_tasks(board, "plan", pid)))
            if task.get("project"):
                target["project"] = task["project"]
            return set()

        projects: set[str] = set()
        if kind in ("key_result", "objective"):
            try:
                card = self.okr.show(identifier) if kind == "key_result" else dict(self.okr.objective(identifier))
            except (ValueError, FileNotFoundError) as error:
                raise IntakeStepError(str(error), reason_code="invalid_target_link") from error
            _check(not card.get("missingObjective"))
            _check(plan is None or card["planId"] == plan)
            plan = target["plan_id"] = card["planId"]
            if card["direction"] != self.direction:
                _check(kind == "key_result")
                self._context_result(card, target)
            if kind == "key_result":
                projects.update(_contexts(card))
            if plan is None:
                rows = [row for row in card["tasks"] if not row.get("missing")]
                return self._members(rows, projects, target)
        elif kind == "plan":
            _check(plan is None or plan == identifier)
            plan = target["plan_id"] = identifier
        try:
            board = self.board(require_line(plan, "ID плана"))
        except (ValueError, FileNotFoundError) as error:
            raise IntakeStepError(str(error), reason_code="invalid_target_link") from error
        if board["historical"]:
            target["closed"] = True
            return set()
        rows = board_tasks(board, kind, identifier)
        if kind in ("objective", "plan"):
            goals = [goal for goal in board["objectives"] if goal.get("direction") == self.direction
                     and (kind == "plan" or goal["id"] == identifier)]
            for goal in goals:
                for result in goal["results"]:
                    projects.update(_contexts(result))
            _check(bool(goals) or any(row.get("direction") == self.direction for row in rows))
        elif kind == "group":
            _check(any(row.get("direction") == self.direction for row in rows))
        return self._members(rows, projects, target)

    def _shared_target(self, target: dict[str, Any], project: str, direction: str | None) -> None:
        _check(direction == self.shared[project] and bool(target.get("revision")))
        if direction != self.direction:
            target["targetDirectionId"] = direction

    def _members(self, rows: list[dict[str, Any]], projects: set[str], target: dict[str, Any]) -> set[str]:
        members = {row["id"] for row in rows}
        if "contextProjectId" in target:
            # The direct context link is sufficient. Task IDs only prevent duplicate display.
            return members
        if self.task_ids:
            _check(bool(self.tasks & members))
        elif self.project:
            _check(self.project in projects or any(row.get("project") == self.project for row in rows))
        return members

    def inherited(self, tasks: set[str]) -> Iterator[dict[str, Any]]:
        """Only report live task projections, including standalone results and multi-plan work."""
        if not tasks:
            return
        seen = set(self.requested)
        for path, _, result, _ in self.okr.entries():
            if result.get("objective_id") or result.get("direction") != self.direction:
                continue
            ids, _ = membership(result["body"], root=self.root, record=result, card_path=path)
            target = {"kind": "key_result", "id": result["id"]}
            if tasks.intersection(ids) and _key(target) not in seen:
                yield target
        for plan in self.okr.planning.plans():
            if plan["status"] != "active":
                continue
            pid = plan["id"]
            board = self.board(pid)
            rows = [row for row in board["items"] if row["id"] in tasks and not row.get("missing")]
            if not rows:
                continue
            candidates = [("plan", pid)]
            for row in rows:
                candidates.extend(("group", field + "/" + row[field]) for field in ("project", "direction") if row.get(field))
            tree = outline(board)
            branches = {row["resultId"] for row in tree
                        if row["kind"] == "task" and row["id"] in tasks and not row.get("contextOnly")}
            if None in branches and any(row["kind"] == "outside" for row in tree):
                candidates.append(("group", "outside"))
            for goal in board["objectives"]:
                results = [result["id"] for result in goal["results"] if result["id"] in branches]
                if goal.get("direction") == self.direction and results:
                    candidates.append(("objective", goal["id"]))
                    candidates.extend(("key_result", identifier) for identifier in results)
            for kind, identifier in candidates:
                target = {"kind": kind, "id": identifier, "plan_id": pid}
                if _key(target) in seen:
                    continue
                seen.add(_key(target))
                yield target

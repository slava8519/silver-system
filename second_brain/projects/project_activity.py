"""Catalogue of projects and period plans based on their explicit Markdown links."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..core import storage
from ..planning.api import closed_metadata, frozen_rows, membership
from ..okr.api import KeyResults, context_projects
from .direction_overview import project_status_group
from .project_membership import included_projects
from .card_api import CardReader


def _by_title(row: Mapping[str, Any]) -> tuple[str, str]:
    return (row.get("title") or "").casefold(), row["id"]


def _dated_work(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The span of recorded work dates, independent of a project's own deadline."""
    values = []
    completed = 0
    for row in rows:
        for field in ("start", "due", "forecast", "completed"):
            value = row.get(field)
            if not value:
                continue
            try:
                valid = isinstance(value, str) and date.fromisoformat(value).isoformat() == value
            except ValueError:
                valid = False
            if valid:
                values.append(value)
                completed += field == "completed"
    return {"taskCount": len(rows), "completedCount": completed,
            "start": min(values, default=None), "end": max(values, default=None)}


def _cards(root: Path) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    directions: dict[str, dict[str, Any]] = {}
    projects: dict[str, dict[str, Any]] = {}
    workspace = CardReader(root)
    folders = [storage.KINDS[k] for k in ("direction", "project")]
    for path in storage.iter_markdown_paths(root, folders=folders):
        try:
            record = storage.read_record(path)
        except storage.UnmanagedMarkdown:
            continue
        if record["type"] not in ("direction", "project"):
            continue
        key = record["id"]
        if key in projects or key in directions:
            raise ValueError(f"Один ID найден в нескольких карточках: {key}")
        summary = workspace.summary(path, record)
        row = {k: summary[k] for k in ("id", "title", "path")}
        if record["type"] == "direction":
            directions[key] = row
        else:
            state = ("status", "projectStart", "due", "nextStep")
            sources = summary["fieldSources"]
            if not isinstance(sources, dict):
                raise ValueError("Проверьте поля карточки проекта.")
            projects[key] = {**row, **{k: summary[k] for k in ("direction", *state)},
                             "statusGroup": project_status_group(summary.get("status")), "plans": [],
                             "stateSources": {k: sources[k] for k in state if k in sources}}
    for project in projects.values():
        project["directionTitle"] = directions.get(project["direction"], {}).get("title")
    return directions, projects


def _project_links(
    rows: Sequence[Mapping[str, Any]], results: Sequence[Mapping[str, Any]],
    projects: Mapping[str, Mapping[str, Any]], included: Sequence[Mapping[str, Any]], *, historical: bool,
) -> list[dict[str, Any]]:
    """Keep explicit inclusion, ownership of work and KR context independent."""
    links: dict[str, dict[str, Any]] = {}
    def link(identifier: str, title: str | None) -> dict[str, Any]:
        if identifier not in links:
            project = projects.get(identifier)
            name = title if historical else (project or {}).get("title")
            links[identifier] = {"id": identifier, "title": name, "missing": project is None,
                                 "explicitlyIncluded": False, "taskCount": 0, "okrTaskCount": 0, "contextResultCount": 0}
        elif not links[identifier]["title"] and title:
            links[identifier]["title"] = title
        return links[identifier]

    for project in included:
        link(project["id"], project["title"])["explicitlyIncluded"] = True
    contributing = {key for result in results for key in result["taskIds"]}
    for row in rows:
        if row.get("project"):
            entry = link(row["project"], row.get("projectTitle"))
            entry["taskCount"] += 1
            entry["okrTaskCount"] += row["id"] in contributing
    for result in results:
        for context in result.get("contextProjects", []):
            link(context["id"], context["title"])["contextResultCount"] += 1
    return sorted(links.values(), key=_by_title)


def _link_counts(links: list[dict[str, Any]], *, known: bool) -> dict[str, int | None]:
    """The union is distinct by project ID. The three sources of membership may overlap."""
    return {
        "distinct": len(links),
        "withTasks": sum(link["taskCount"] > 0 for link in links),
        "explicit": sum(link["explicitlyIncluded"] for link in links),
        "krContext": sum(link["contextResultCount"] > 0 for link in links) if known else None,
        "missingCards": sum(link["missing"] for link in links),
    }


class ProjectActivity:
    def __init__(self, root: Path | str) -> None:
        self.results = KeyResults(root)
        self.planning = self.results.planning
        self.root = self.results.root

    def catalog(self) -> dict[str, Any]:
        with storage.vault_lock(self.root, write=False):
            return self._catalog()

    def _catalog(self) -> dict[str, Any]:
        directions, projects = _cards(self.root)
        plans = list(self.planning.entries("plan"))
        plan_ids = {record["id"] for _, _, record, _ in plans}
        tasks, project_tasks = {}, defaultdict(list)
        inherited = {key: p["direction"] for key, p in projects.items()}
        for path, _, task, _ in self.planning.entries("task"):
            row = self.planning.task_summary(path, task, inherited)
            tasks[row["id"]] = row
            if row["project"] in projects:
                project_tasks[row["project"]].append(row)

        goals = {g["id"]: g for g in self.results.iter_objectives()}
        by_plan = defaultdict(list)
        for objective in goals.values():
            objective["results"] = []
            by_plan[objective["planId"]].append(objective)
        live_links = set()
        unassigned = []
        project_cache = {key: {k: p[k] for k in ("id", "title", "path")} for key, p in projects.items()}
        for path, _, record, _ in self.results.entries():
            ids, _ = membership(record["body"], root=self.root, record=record, card_path=path)
            live_links.update(ids)
            contexts = context_projects(self.root, record, project_cache)
            goal = goals.get(record["objective_id"]) if record.get("objective_id") else None
            if goal and goal["planId"] in plan_ids:
                goal["results"].append({"id": record["id"], "title": record["title"], "taskIds": ids, "contextProjects": contexts})
            else:
                scope = {tasks[key]["project"] for key in ids if key in tasks and tasks[key]["project"]}
                scope.update(p["id"] for p in contexts)
                unassigned.append({"id": record["id"], "title": record["title"], "path": path.relative_to(self.root).as_posix(),
                                   "direction": record.get("direction"),
                                   "directionTitle": directions.get(record.get("direction") or "", {}).get("title"),
                                   "objective": goal["title"] if goal else record.get("objective"),
                                   "missingObjective": bool(record.get("objective_id") and not goal),
                                   "missingPlan": bool(goal), "projectIds": sorted(scope)})

        summaries = []
        for path, _, record, _ in plans:
            closed = closed_metadata(record)
            plan = self.planning.plan_summary(path, record, closed)
            if closed is not None:
                rows = frozen_rows(record, closed)
                included = closed.get("includedProjects", [])
                structure = closed.get("okr")
                goal_rows = structure["objectives"] if structure is not None else []
                results = [r for g in goal_rows for r in g["results"]]
                known = structure is not None
            else:
                included = included_projects(self.root, record, projects)
                goal_rows = by_plan[plan["id"]]
                results = [r for g in goal_rows for r in g["results"]]
                direct, _ = membership(record["body"], root=self.root, record=record, card_path=path)
                linked = dict.fromkeys([*direct, *(key for r in results for key in r["taskIds"])])
                rows = [tasks.get(key, {"id": key, "missing": True}) for key in linked]
                known = True
            links = _project_links(rows, results, projects, included, historical=closed is not None)
            if not known:
                for link in links:
                    link.update(okrTaskCount=None, contextResultCount=None)
            areas = {row["direction"] for row in rows if row.get("direction")}
            areas.update(g["direction"] for g in goal_rows if g.get("direction"))
            areas.update(p["direction"] for p in included if p.get("direction"))
            plan.update(_dated_work(rows), objectiveCount=len(goal_rows) if known else None,
                        resultCount=len(results) if known else None, hierarchyRecorded=known,
                        results=[{"id": r["id"], "title": r["title"], "direction": g.get("direction")}
                                 for g in goal_rows for r in g["results"]],
                        missingTaskCount=sum(bool(row.get("missing")) for row in rows),
                        projectCounts=_link_counts(links, known=known),
                        directionIds=sorted(areas), projects=links)
            for link in links:
                if link["id"] in projects:
                    counts = {k: link[k] for k in ("explicitlyIncluded", "taskCount", "okrTaskCount", "contextResultCount")}
                    projects[link["id"]]["plans"].append(
                        {k: plan[k] for k in ("id", "title", "status", "closedAt", "archiveDates") if k in plan} | counts)
            summaries.append(plan)

        for key, project in projects.items():
            rows = project_tasks[key]
            project.update(_dated_work(rows), okrTaskCount=sum(t["id"] in live_links for t in rows))
            project["plans"].sort(key=_by_title)
        return {"name": self.root.name, "root": str(self.root), "directions": sorted(directions.values(), key=_by_title),
                "projects": sorted(projects.values(), key=_by_title), "plans": sorted(summaries, key=_by_title),
                "unassignedResults": sorted(unassigned, key=_by_title)}

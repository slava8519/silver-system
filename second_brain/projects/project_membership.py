"""A plan's explicitly chosen projects and the individual work selected from them."""

from pathlib import Path
import re

from ..core import link_sections, plan_transaction, state_store, storage
from ..planning import plan_core, planning
from . import project_feedback
from ..planning.cycle_snapshots import closed_metadata
from ..okr.api import (
    KeyResults,
    connections,
    remove_connection,
    require_line,
    strip_legacy_project_markers,
)
from ..people.api import check_revision, require_revision


_PROJECTS = ("<!-- plan-projects -->", "<!-- /plan-projects -->")
_PROJECTS_HEADING = "## Проекты плана"


def read_members(lines, *, root=None, plan=None, card_path=None):
    joined = "".join(lines) if lines and lines[0].endswith(("\n", "\r")) else "\n".join(lines)
    if _PROJECTS[0] in joined or _PROJECTS[1] in joined or "<!-- project-id:" in joined:
        return connections(lines, _PROJECTS, "project", location="плане")
    cpath = Path(card_path) if card_path is not None else (
        Path(plan["_path"]) if isinstance(plan, dict) and plan.get("_path") else None
    )
    state_items = None
    if root is not None and isinstance(plan, dict) and plan.get("id"):
        present, raw = state_store.get_domain(root, "plan", plan["id"], "includedProjects")
        if present:
            state_items = raw
    if root is not None and cpath is not None:
        rows, window = link_sections.read_clean_bullet_links(
            Path(root),
            cpath,
            lines,
            _PROJECTS_HEADING,
            allowed_kinds=("project",),
            target_prefixes=("Projects/",),
            state_items=state_items,
            location="плане",
        )
        if window is not None:
            return rows, window
    if isinstance(state_items, list) and state_items:
        return {
            item["id"]: (-1, item.get("path"))
            for item in state_items
            if isinstance(item, dict) and item.get("id")
        }, None
    return {}, None


def included_projects(root, plan, projects=None):
    identifiers, _ = read_members(plan["body"].splitlines(), root=root, plan=plan)
    if not identifiers:
        return []
    if projects is None:
        projects = {r["id"]: r for r in storage.record_headers(root, ("project",), identifiers)}
    return [{"id": key, "title": projects.get(key, {}).get("title"),
             "direction": projects.get(key, {}).get("direction")} for key in identifiers]


class ProjectMembership:
    def __init__(self, root):
        self.planning = planning.Planning(root)
        self.root = self.planning.root

    def _active_entry(self, plan_id, actor, revision):
        require_revision(revision)
        if actor not in ("manual", "ai"):
            raise ValueError("Укажите автора решения — manual или ai.")
        entry = self.planning.find("plan", plan_id)
        if closed_metadata(entry[2]) is not None:
            raise storage.ConflictError("План закрыт. Выберите активный план для изменения состава.")
        return entry

    def _project(self, project_id):
        path = storage.find_record(self.root, project_id)
        project = storage.read_record(path)
        if project["type"] != "project":
            raise ValueError("Выберите карточку проекта.")
        return path, project

    def _result(self, path, plan, project_id, *, present, changed):
        return {"planId": plan["id"], "projectId": project_id, "explicitlyIncluded": present,
                "path": path.relative_to(self.root).as_posix(), "revision": plan["revision"], "changed": changed}

    def _save(self, entry, lines, *, extra_domains=None, **event):
        path, original, record, header = entry
        relative = path.relative_to(self.root).as_posix()
        events = [{k: v for k, v in item.items() if k not in ("path", "line")}
                  for item in project_feedback.events_for(self.root, record, relative)]
        project_feedback.append_event(events, **event)
        updated = header + "".join(lines).encode()
        plan, _ = storage.parse_record(path, updated, kinds=("plan",))
        domains = {"projectChanges": events, **(extra_domains or {})}
        s_path, s_before, s_after = state_store.prepare_domains(
            self.root, "plan", plan["id"], domains
        )
        state_store.apply_revision(self.root, plan, state_bytes=s_after)
        plan_transaction.publish(self.root, [(path, original, updated), (s_path, s_before, s_after, path)])
        return plan

    def set(self, plan_id, project_id, *, present, revision, actor="ai"):
        project_id = require_line(project_id, "ID проекта")
        if type(present) is not bool:
            raise ValueError("Укажите включение или исключение проекта.")
        with storage.write_lock(self.root):
            entry = self._active_entry(plan_id, actor, revision)
            path, _, plan, header = entry
            lines = plan["body"].splitlines(keepends=True)
            is_legacy = _PROJECTS[0] in plan["body"] or _PROJECTS[1] in plan["body"] or "<!-- project-id:" in plan["body"]
            members, _ = read_members(lines, root=self.root, plan=plan, card_path=path)
            if (project_id in members) == present:
                return self._result(path, plan, project_id, present=present, changed=False)
            check_revision(revision, plan["revision"])
            newline = storage.header_newline(header)
            extra_paths = {}
            if present:
                project_path, project = self._project(project_id)
                title = project["title"]
                extra_paths[project_id] = project_path.relative_to(self.root).as_posix()
                if is_legacy:
                    strip_legacy_project_markers(lines, _PROJECTS)
                link = storage.markdown_link(title, project_path, path.parent)
                link_sections.insert_clean_link(lines, _PROJECTS_HEADING, f"- {link}", newline)
                new_ids = [*members.keys(), project_id]
            else:
                try:
                    _, project = self._project(project_id)
                    title = project["title"]
                except FileNotFoundError:
                    title = project_id
                if is_legacy:
                    remove_connection(lines, members[project_id])
                    strip_legacy_project_markers(lines, _PROJECTS)
                else:
                    idx, norm_rel = members[project_id]
                    if idx >= 0:
                        link_sections.remove_clean_link(lines, idx, root=self.root, card_dir=path.parent, norm_rel=norm_rel)
                new_ids = [pid for pid in members if pid != project_id]

            _, existing_inc = state_store.get_domain(self.root, "plan", plan["id"], "includedProjects")
            path_by_id = {}
            if isinstance(existing_inc, list):
                for item in existing_inc:
                    if isinstance(item, dict) and item.get("id") and item.get("path"):
                        path_by_id[item["id"]] = item["path"]
            path_by_id.update(extra_paths)
            for line in lines:
                for _, _, norm in link_sections.extract_line_links(self.root, path.parent, line.rstrip("\r\n")):
                    if norm.startswith("Projects/"):
                        pid = link_sections.read_card_id(self.root, norm, ("project",))
                        if pid:
                            path_by_id[pid] = norm
            included_state = [
                {"id": pid, **({"path": path_by_id[pid]} if pid in path_by_id else {})}
                for pid in dict.fromkeys(new_ids)
            ]
            saved = self._save(
                entry, lines, extra_domains={"includedProjects": included_state},
                project_id=project_id, title=title, present=present, actor=actor, newline=newline,
            )
            return self._result(path, saved, project_id, present=present, changed=True)

    def add_task(self, plan_id, project_id, task_id, *, revision, actor="ai"):
        project_id = require_line(project_id, "ID проекта")
        with storage.write_lock(self.root):
            entry = self._active_entry(plan_id, actor, revision)
            path, _, plan, header = entry
            lines = plan["body"].splitlines(keepends=True)
            members, _ = read_members(lines, root=self.root, plan=plan, card_path=path)
            if project_id not in members:
                raise storage.ConflictError("Сначала включите выбранный проект в план.")
            _, project = self._project(project_id)
            target, _, task, _ = self.planning.find("task", task_id)
            if task.get("project") != project_id:
                raise ValueError("Выбранная работа относится к другому проекту или направлению.")
            direct, end = plan_core.membership(plan["body"], root=self.root, record=plan, card_path=path)
            linked = KeyResults(self.root).plan_task_ids({plan_id})
            if task_id in direct or task_id in linked.get(plan_id, ()):
                return {**self._result(path, plan, project_id, present=True, changed=False), "taskId": task_id}
            check_revision(revision, plan["revision"])
            newline = storage.header_newline(header)
            plan_core.insert_task(lines, end, task, target, path, newline)
            _, existing_members_state = state_store.get_domain(self.root, "plan", plan["id"], "members")
            state_members = plan_core.build_members_state(
                self.root, path, lines, [*direct, task_id],
                existing_state=existing_members_state,
                extra_paths={task_id: target.relative_to(self.root).as_posix()},
            )
            saved = self._save(
                entry, lines, extra_domains={"members": state_members},
                project_id=project_id, title=project["title"], present=True,
                actor=actor, newline=newline, task_id=task_id, task_title=task["title"],
            )
            return {**self._result(path, saved, project_id, present=True, changed=True), "taskId": task_id}

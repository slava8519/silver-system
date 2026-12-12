"""A plan's explicitly chosen projects and the individual work selected from them."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from ..core.types import Record
from ..core import link_sections, plan_transaction, state_store, storage
from ..work import api as plan_core
from ..planning import work_api as planning
from ..work.api import closed_metadata
from ..okr.api import (
    KeyResults,
    remove_connection,
    require_line,
    strip_legacy_project_markers,
)
from ..people.api import check_revision, require_revision
from ..project_records.api import (
    PROJECTS_HEADING,
    PROJECTS_MARKERS,
    included_projects as included_projects,
    read_members as read_members,
)
from . import project_feedback


class ProjectMembership:
    def __init__(self, root: Path | str) -> None:
        self.planning = planning.Planning(root)
        self.root = self.planning.root

    def _active_entry(self, plan_id: str, actor: str, revision: str) -> tuple[Path, bytes, Record, bytes]:
        require_revision(revision)
        if actor not in ("manual", "ai"):
            raise ValueError("Укажите автора решения — manual или ai.")
        entry = self.planning.find("plan", plan_id)
        if closed_metadata(entry[2]) is not None:
            raise storage.ConflictError("План закрыт. Выберите активный план для изменения состава.")
        return entry

    def _project(self, project_id: str) -> tuple[Path, Record]:
        path = storage.find_record(self.root, project_id)
        project = storage.read_record(path)
        if project["type"] != "project":
            raise ValueError("Выберите карточку проекта.")
        return path, project

    def _result(
        self, path: Path, plan: Mapping[str, Any], project_id: str, *, present: bool, changed: bool,
    ) -> dict[str, Any]:
        return {"planId": plan["id"], "projectId": project_id, "explicitlyIncluded": present,
                "path": path.relative_to(self.root).as_posix(), "revision": plan["revision"], "changed": changed}

    def _save(
        self, entry: tuple[Path, bytes, Record, bytes], lines: list[str], *,
        extra_domains: Mapping[str, object] | None = None,
        related: Sequence[tuple[Path, bytes, bytes] | tuple[Path, bytes | None, bytes, Path]] = (), project_id: str,
        title: str, present: bool, actor: str, newline: str, task_id: str | None = None,
        task_title: str | None = None,
    ) -> Record:
        path, original, record, header = entry
        relative = path.relative_to(self.root).as_posix()
        events = [{k: v for k, v in item.items() if k not in ("path", "line")}
                  for item in project_feedback.events_for(self.root, record, relative)]
        project_feedback.append_event(events, project_id=project_id, title=title, present=present,
                                      actor=actor, newline=newline, task_id=task_id, task_title=task_title)
        updated = header + "".join(lines).encode()
        plan, _ = storage.parse_record(path, updated, kinds=("plan",))
        domains = {"projectChanges": events, **(extra_domains or {})}
        s_path, s_before, s_after = state_store.prepare_domains(
            self.root, "plan", plan["id"], domains
        )
        state_store.apply_revision(self.root, plan, state_bytes=s_after)
        plan_transaction.publish(self.root, [(path, original, updated), (s_path, s_before, s_after, path), *related])
        return plan

    def set(
        self, plan_id: str, project_id: str, *, present: bool, revision: str, actor: str = "ai",
        kr_id: str | None = None, kr_revision: str | None = None,
    ) -> dict[str, Any]:
        """Optionally include a project in a plan and one of its KRs in the same journal."""
        if (kr_id is None) != (kr_revision is None) or (kr_id is not None and not present):
            raise ValueError("Для включения проекта в план и КР укажите ID и версию КР.")
        project_id = require_line(project_id, "ID проекта")
        if type(present) is not bool:
            raise ValueError("Укажите включение или исключение проекта.")
        with storage.write_lock(self.root):
            entry = self._active_entry(plan_id, actor, revision)
            path, _, plan, header = entry
            lines = plan["body"].splitlines(keepends=True)
            is_legacy = PROJECTS_MARKERS[0] in plan["body"] or PROJECTS_MARKERS[1] in plan["body"] or "<!-- project-id:" in plan["body"]
            members, _ = read_members(lines, root=self.root, plan=plan, card_path=path)
            plan_changes = (project_id in members) != present
            related: list[tuple[Path, bytes, bytes] | tuple[Path, bytes | None, bytes, Path]] = []
            context = {}
            if kr_id is not None and kr_revision is not None:
                saved_revision, related = KeyResults(self.root).prepare_project_context(
                    kr_id, project_id, plan_id=plan_id, revision=kr_revision, plan_changes=plan_changes,
                )
                context = {"krId": kr_id, "krRevision": saved_revision}
            # A full replay is harmless. If either side changes, both inputs must be current.
            if plan_changes or related:
                check_revision(revision, plan["revision"])
            if not plan_changes:
                if related:
                    plan_transaction.publish(self.root, related)
                return {**self._result(path, plan, project_id, present=present, changed=bool(related)), **context}
            newline = storage.header_newline(header)
            extra_paths = {}
            if present:
                project_path, project = self._project(project_id)
                title = project["title"]
                extra_paths[project_id] = project_path.relative_to(self.root).as_posix()
                if is_legacy:
                    strip_legacy_project_markers(lines, PROJECTS_MARKERS)
                link = storage.markdown_link(title, project_path, path.parent)
                link_sections.insert_clean_link(lines, PROJECTS_HEADING, f"- {link}", newline)
                new_ids = [*members.keys(), project_id]
            else:
                try:
                    _, project = self._project(project_id)
                    title = project["title"]
                except FileNotFoundError:
                    title = project_id
                idx, marker = members[project_id]
                if isinstance(marker, re.Match):
                    remove_connection(lines, (idx, marker))
                    strip_legacy_project_markers(lines, PROJECTS_MARKERS)
                elif idx >= 0:
                    link_sections.remove_clean_link(lines, idx, root=self.root, card_dir=path.parent, norm_rel=marker)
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
                entry, lines, extra_domains={"includedProjects": included_state}, related=related,
                project_id=project_id, title=title, present=present, actor=actor, newline=newline,
            )
            return {**self._result(path, saved, project_id, present=present, changed=True), **context}

    def add_task(
        self, plan_id: str, project_id: str, task_id: str, *, revision: str, actor: str = "ai",
    ) -> dict[str, Any]:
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

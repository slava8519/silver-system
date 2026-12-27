"""Explicit finish-to-start links and forecast scenarios over shared task cards."""

from __future__ import annotations

from typing import Any, Collection, Mapping
from ..work import api as plan_core
from ..work.api import CardEntry, FileChange, remove_member_line, validate_due

from collections import defaultdict, deque
from datetime import date, datetime, timezone
from graphlib import CycleError, TopologicalSorter
import json
from pathlib import Path
import re
from urllib.parse import unquote

from ..core import link_sections, plan_transaction, state_store, storage
from . import schedule_entries as schedule
from .planning import Planning


_BEGIN = "<!-- brain-predecessors -->"
_END = "<!-- /brain-predecessors -->"
_EDGE = re.compile(r"^\s*[-*+]\s+.+\s+<!-- predecessor-id: ([A-Za-z0-9._~%\-]+) -->\s*$")
_CHANGE = " <!-- brain-dependency-change: "
_HEADINGS = ("## Предшественники", "## Зависимости")


class ManualForecastProtectedError(ValueError):
    """Raised when an automated forecast scenario touches a manual forecast."""

    code: str = "manual_forecast_protected"


def _infer_root_and_path(record: Mapping[str, Any], root: Path | None = None) -> tuple[Path | None, Path | None]:
    cpath = Path(record["_path"]) if isinstance(record, dict) and record.get("_path") else None
    if root is not None:
        return Path(root), cpath
    if cpath is not None:
        for parent in cpath.parents:
            if parent.name == "Tasks":
                return parent.parent, cpath
    return None, cpath


def predecessor_section(
    record: Mapping[str, Any], *, root: Path | None = None,
) -> tuple[list[str], dict[str, int], int | None]:
    lines = record["body"].splitlines(keepends=True)
    body = record["body"]
    if _BEGIN in body or _END in body or "<!-- predecessor-id:" in body:
        starts = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == _BEGIN]
        ends = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == _END]
        if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
            raise ValueError(f'Проверьте раздел предшественников в «{record["title"]}».')
        edges = {}
        for i in range(starts[0] + 1, ends[0]):
            if "<!-- predecessor-id:" not in lines[i]:
                continue
            match = _EDGE.fullmatch(lines[i])
            if not match:
                raise ValueError(f'Проверьте ссылку на предшественника в «{record["title"]}».')
            identifier = unquote(match[1], errors="strict")
            if identifier in edges:
                raise ValueError(f'Предшественник дважды указан в «{record["title"]}».')
            edges[identifier] = i
        return lines, edges, ends[0]

    resolved_root, cpath = _infer_root_and_path(record, root=root)
    state_items = None
    if resolved_root is not None and record.get("id"):
        present, raw = state_store.get_domain(resolved_root, "task", record["id"], "predecessors")
        if present:
            state_items = raw
    if resolved_root is not None and cpath is not None:
        for heading in _HEADINGS:
            rows, window = link_sections.read_clean_bullet_links(
                resolved_root,
                cpath,
                lines,
                heading,
                allowed_kinds=("task",),
                target_prefixes=("Tasks/",),
                state_items=state_items,
                location=f'«{record["title"]}»',
            )
            if window is not None:
                return lines, {k: v[0] for k, v in rows.items()}, None
    if isinstance(state_items, list) and state_items:
        return lines, {item["id"]: -1 for item in state_items if isinstance(item, dict) and item.get("id")}, None
    return lines, {}, None


def _strip_legacy_predecessor_markers(lines: list[str]) -> None:
    out = []
    for line in lines:
        stripped = line.rstrip("\r\n")
        if stripped in (_BEGIN, _END):
            continue
        ending = line[len(stripped):]
        cleaned = re.sub(r"\s+<!-- predecessor-id: [A-Za-z0-9._~%\-]+ -->\s*$", "", stripped)
        out.append(cleaned + ending)
    lines[:] = out


def predecessor_ids(record: Mapping[str, Any], *, root: Path | None = None) -> list[str]:
    return list(predecessor_section(record, root=root)[1])


def _markdown_line(record: Mapping[str, Any], index: int | None) -> int | None:
    return record["body_start"] + index if index is not None and index >= 0 else None


def predecessor_line(record: Mapping[str, Any], predecessor: str, *, root: Path | None = None) -> int | None:
    index = predecessor_section(record, root=root)[1].get(predecessor)
    return _markdown_line(record, index)


def project_predecessors(
    root: Path,
    row: Mapping[str, Any],
    record: Mapping[str, Any],
    cards: Mapping[str, tuple[Path, Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    _, links, _ = predecessor_section(record, root=root)
    out: list[dict[str, Any]] = []
    for key, index in links.items():
        edge: dict[str, Any] = {"id": key, "linkPath": row["path"], "linkLine": _markdown_line(record, index)}
        if key in cards:
            path, predecessor = cards[key]
            edge.update(
                title=predecessor["title"],
                path=path.relative_to(root).as_posix(),
                kind="milestone" if predecessor.get("task_kind") == "milestone" else "task",
                external=predecessor.get("project") != row["project"],
            )
        else:
            edge.update(title=key, path=None, kind=None, external=True, missing=True)
        out.append(edge)
    return out


def _validate_change(change: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(change, dict):
        raise ValueError
    if (change["action"] not in ("add", "remove") or change["actor"] not in ("ai", "manual")
            or not isinstance(change["predecessor"], str) or not change["predecessor"]
            or not isinstance(change["predecessorTitle"], str)
            or datetime.fromisoformat(change["updated"]).tzinfo is None):
        raise ValueError
    return change


def _legacy_dependency_history(record: Mapping[str, Any], path: str) -> list[dict[str, Any]]:
    entries = []
    for number, line in enumerate(record["body"].splitlines(), record["body_start"]):
        if _CHANGE not in line:
            continue
        try:
            if not line.startswith("- ") or not line.endswith(" -->"):
                raise ValueError
            change = _validate_change(json.loads(line.rsplit(_CHANGE, 1)[1][:-4]))
        except (KeyError, TypeError, ValueError) as error:
            conflict = storage.ConflictError(f"Проверьте запись истории связей в {path}, строка {number}.")
            setattr(conflict, "line", number)
            raise conflict from error
        entries.append({**change, "path": path, "line": number})
    return entries


def dependency_history(record: Mapping[str, Any], path: str, *, root: Path | None = None) -> list[dict[str, Any]]:
    present, raw = state_store.get_domain(root, "task", record.get("id"), "dependencyHistory")
    if present and root is not None:
        state_rel = state_store.relative_path(root, "task", record["id"])
        if not isinstance(raw, list):
            raise storage.ConflictError(f"Проверьте историю связей в {state_rel}.")
        entries = []
        for item in raw:
            try:
                change = _validate_change(item)
            except (KeyError, TypeError, ValueError) as error:
                raise storage.ConflictError(f"Проверьте запись истории связей в {state_rel}.") from error
            entries.append({**change, "path": path, "line": 0})
        return entries
    return _legacy_dependency_history(record, path)


def _change_to_state(entry: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in entry.items() if k not in ("path", "line")}


def _reachable(origins: Collection[str], adjacency: Mapping[str, list[str]]) -> set[str]:
    result = set()
    queue = deque(origins)
    while queue:
        key = queue.popleft()
        if key not in result:
            result.add(key)
            queue.extend(adjacency.get(key, ()))
    return result


class _Graph:
    def __init__(self, planning: Planning) -> None:
        self.root = planning.root
        self.cards = {}
        self.parents = {}
        self.children = defaultdict(list)
        for entry in planning.entries("task"):
            record = entry[2]
            key = record["id"]
            self.cards[key] = entry
            self.parents[key] = predecessor_ids(record, root=self.root)
            for parent in self.parents[key]:
                self.children[parent].append(key)

    def card(self, key: str) -> CardEntry:
        try:
            return self.cards[key]
        except KeyError as error:
            raise FileNotFoundError(f"Карточка не найдена: {key}") from error

    def describe(self, key: str) -> dict[str, Any]:
        if key not in self.cards:
            return {"id": key, "title": key, "kind": None, "path": None, "missing": True}
        path, _, record, _ = self.cards[key]
        return {"id": key, "title": record["title"], "path": path.relative_to(self.root).as_posix(),
                "kind": "milestone" if record.get("task_kind") == "milestone" else "task"}

    def order(self, subset: Collection[str]) -> list[str]:
        graph = {key: [p for p in self.parents.get(key, ()) if p in subset] for key in sorted(subset)}
        try:
            return list(TopologicalSorter(graph).static_order())
        except CycleError as error:
            path = " → ".join(self.describe(key)["title"] for key in error.args[1])
            raise ValueError(f"Цикл зависимостей: {path}.") from error

    def links(self, key: str) -> dict[str, Any]:
        revision = self.card(key)[2]["revision"]
        def linked(other: str, successor: str, predecessor: str) -> dict[str, Any]:
            record = self.cards[successor][2]
            return {**self.describe(other), "linkPath": self.describe(successor)["path"],
                    "linkLine": predecessor_line(record, predecessor, root=self.root)}
        return {"id": key, "revision": revision,
                "predecessors": [linked(p, key, p) for p in self.parents[key]],
                "successors": [linked(c, c, key) for c in self.children[key]]}


def _plan_memberships(planning: Planning, members: set[str]) -> dict[str, list[dict[str, Any]]]:
    plans = defaultdict(list)
    for summary, ids in planning.active_memberships():
        for key in members.intersection(ids):
            plans[key].append({k: summary[k] for k in ("id", "title", "path")})
    return plans


def _resolved(record: Mapping[str, Any]) -> bool:
    return record.get("resolution") in ("cancelled", "accepted_by_stakeholder")


def _finish(record: Mapping[str, Any], header: bytes) -> str | None:
    completed = plan_core.current_field(record, header, "completed")
    # A previous forecast on a cancelled task is no longer a lower bound.
    if completed or _resolved(record):
        return completed
    return plan_core.current_field(record, header, "forecast")


def date_impact(
    planning: Planning, record: Mapping[str, Any], field: str, value: str | None,
) -> dict[str, Any]:
    """Compare direct finish-to-start constraints. A single date never shifts another task."""
    graph = _Graph(planning)
    task_id = record["id"]
    proposed = {**record, field: value}

    def finish(card: Mapping[str, Any]) -> str | None:
        return card.get("completed") or (None if _resolved(card) else card.get("forecast"))

    def neighbor(key: str, predecessor: bool) -> dict[str, Any]:
        row = graph.describe(key)
        if key not in graph.cards:
            return {**row, "revision": None, "start": None, "finish": None, "conflict": None}
        other: Mapping[str, Any] = graph.card(key)[2]
        end = finish(other if predecessor else proposed)
        start = (proposed if predecessor else other).get("start")
        return {**row, "revision": other.get("revision"), "start": other.get("start"), "finish": finish(other),
                "conflict": end > start if end and start else None}

    return {"predecessors": [neighbor(key, True) for key in graph.parents[task_id]],
            "successors": [neighbor(key, False) for key in sorted(graph.children[task_id])]}


def _slack(due: str | None, finish: str | None) -> int | None:
    if due and finish:
        return (date.fromisoformat(due) - date.fromisoformat(finish)).days
    return None


def _independent_forecast(
    task_id: str, before: str | None, last: Mapping[str, Any] | None,
) -> str | None:
    """A prior calculation is not an independent lower bound on the next one."""
    if (before and last and last["after"] == before and last.get("scenarioRevision")
            and last.get("scenarioRoot") != task_id):
        return validate_due(last.get("independentForecast", last["before"]))
    return before


def _project_successor(
    record: Mapping[str, Any], kind: str, floor: str | None, finishes: list[str | None],
) -> tuple[str | None, str]:
    if any(value is None for value in finishes):
        return None, "Нужен прогноз или факт завершения каждого предшественника."
    earliest = max(value for value in finishes if value is not None)
    if kind == "milestone":
        return max(earliest, floor or earliest), "Веха возможна после завершения всех предшественников."
    start, due = validate_due(record.get("start")), validate_due(record.get("due"))
    if not start or not due or start > due:
        return None, "Для расчёта длительности нужны начало и согласованный срок задачи."
    # Use the recorded planned span every time; using a shifted forecast here
    # would incorrectly lengthen the task after each subsequent simulation.
    span = date.fromisoformat(due) - date.fromisoformat(start)
    if earliest <= start and floor and floor >= earliest:
        return floor, "Предшественники укладываются до начала задачи."
    try:
        end = (date.fromisoformat(max(earliest, start)) + span).isoformat()
    except OverflowError as error:
        raise ValueError("Расчёт выходит за пределы допустимых календарных дат.") from error
    return max(end, floor or end), f"После предшественников сохраняется длительность {span.days} календ. дн."


class Dependencies:
    def __init__(self, root: str | Path) -> None:
        self.planning = Planning(root)
        self.root = self.planning.root

    def links(self, task_id: str) -> dict[str, Any]:
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("Укажите ID работы.")
        return _Graph(self.planning).links(task_id)

    def edges_for(self, task_ids: Collection[str]) -> list[dict[str, Any]]:
        """Read all edges touching a proposed selection, with one scan of the task graph."""
        selected = set(task_ids)
        if not selected:
            return []
        with storage.vault_lock(self.root, write=False):
            graph = _Graph(self.planning)
            edges = {(p, key) for key in selected for p in graph.parents.get(key, ())}
            edges.update((key, s) for key in selected for s in graph.children.get(key, ()))
            return [{"from": graph.describe(parent), "to": graph.describe(child)}
                    for parent, child in sorted(edges)]

    def history(self, task_id: str) -> list[dict[str, Any]]:
        path, _, record, _ = self.planning.find("task", task_id)
        return dependency_history(record, path.relative_to(self.root).as_posix(), root=self.root)

    def link(
        self, successor_id: str, predecessor_id: str, *, remove: bool = False, actor: str = "ai",
        revision: str | None = None,
    ) -> dict[str, Any]:
        if not all(isinstance(key, str) and key.strip() for key in (successor_id, predecessor_id)):
            raise ValueError("Укажите ID работы и предшественника.")
        if type(remove) is not bool or actor not in ("ai", "manual"):
            raise ValueError("Выберите действие и укажите автора связи.")
        if revision is not None and (not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{64}", revision)):
            raise ValueError("Укажите прочитанную ревизию записи.")
        with storage.write_lock(self.root):
            graph = _Graph(self.planning)
            path, previous, record, header = graph.card(successor_id)
            if revision is not None and revision != record["revision"]:
                raise storage.ConflictError("Запись изменилась. Перечитайте её перед сохранением.")
            is_legacy = _BEGIN in record["body"] or _END in record["body"] or "<!-- predecessor-id:" in record["body"]
            lines, edges, end = predecessor_section(record, root=self.root)
            if not remove:
                parent, _, parent_record, _ = graph.card(predecessor_id)
            if (remove and predecessor_id not in edges) or (not remove and predecessor_id in edges):
                return graph.links(successor_id)
            newline = storage.header_newline(header)
            existing_history = dependency_history(record, path.relative_to(self.root).as_posix(), root=self.root)
            extra_paths = {}
            if remove:
                idx = edges[predecessor_id]
                if idx >= 0:
                    remove_member_line(self.root, path, lines, idx, legacy=is_legacy,
                                       newline=newline, marker_prefix="<!-- predecessor-id:")
                if is_legacy:
                    _strip_legacy_predecessor_markers(lines)
                new_ids = [pid for pid in edges if pid != predecessor_id]
            else:
                # Test the proposed edge before touching either Markdown card.
                graph.parents[successor_id].append(predecessor_id)
                graph.order(_reachable([successor_id], graph.parents))
                extra_paths[predecessor_id] = parent.relative_to(self.root).as_posix()
                if is_legacy:
                    _strip_legacy_predecessor_markers(lines)
                link = storage.markdown_link(parent_record["title"], parent, path.parent)
                heading = next((h for h in _HEADINGS if link_sections.section_window(lines, h)), _HEADINGS[0])
                link_sections.insert_clean_link(lines, heading, f"- {link}", newline)
                new_ids = [*edges.keys(), predecessor_id]
                staged = {**record, "body": "".join(lines)}
                if predecessor_ids(staged, root=self.root) != new_ids:
                    raise storage.ConflictError("Проверьте раздел предшественников. Изменение скроет прежние связи.")
            predecessor = graph.describe(predecessor_id)
            change = {"action": "remove" if remove else "add", "actor": actor,
                      "updated": datetime.now(timezone.utc).isoformat(),
                      "predecessor": predecessor["id"], "predecessorTitle": predecessor["title"]}
            state_entries = [_change_to_state(e) for e in existing_history] + [change]
            _, existing_preds = state_store.get_domain(self.root, "task", record["id"], "predecessors")
            path_by_id = {}
            if isinstance(existing_preds, list):
                for item in existing_preds:
                    if isinstance(item, dict) and item.get("id") and item.get("path"):
                        path_by_id[item["id"]] = item["path"]
            path_by_id.update(extra_paths)
            for line in lines:
                for _, _, norm in link_sections.extract_line_links(self.root, path.parent, line.rstrip("\r\n")):
                    if norm.startswith("Tasks/"):
                        cid = link_sections.read_card_id(self.root, norm, ("task",))
                        if cid:
                            path_by_id[cid] = norm
            preds_state = [
                {"id": pid, **({"path": path_by_id[pid]} if pid in path_by_id else {})}
                for pid in dict.fromkeys(new_ids)
            ]
            s_path, s_before, s_after = state_store.prepare_domains(
                self.root, "task", record["id"], {"dependencyHistory": state_entries, "predecessors": preds_state}
            )
            updated = header + "".join(lines).encode()
            plan_transaction.publish(self.root, [(path, previous, updated), (s_path, s_before, s_after, path)])
            return _Graph(self.planning).links(successor_id)

    def _scenario(self, graph: _Graph, task_id: str, forecast: str, actor: str) -> dict[str, Any]:
        _, _, origin, origin_header = graph.card(task_id)
        if plan_core.current_field(origin, origin_header, "completed"):
            raise ValueError("У работы уже записан факт завершения. Для сценария выберите открытую работу.")
        if _resolved(origin):
            raise ValueError("Для сценария выберите открытую работу.")
        affected = _reachable([task_id], graph.children)
        inputs = affected.union(*(graph.parents[key] for key in affected))
        order = [key for key in graph.order(_reachable(affected, graph.parents)) if key in affected]
        plans = _plan_memberships(self.planning, affected)
        ends = {}
        for key in inputs - affected:
            if key in graph.cards:
                _, _, record, header = graph.card(key)
                ends[key] = _finish(record, header)
        rows = []
        for key in order:
            _, _, record, header = graph.card(key)
            info = graph.describe(key)
            before = plan_core.current_field(record, header, "forecast")
            last = schedule.latest_forecast(schedule.read_entries(record, info["path"], root=self.root))
            floor = _independent_forecast(key, before, last)
            completed = plan_core.current_field(record, header, "completed")
            due = validate_due(record.get("due"))
            parents = graph.parents[key]
            finishes = [ends.get(p) for p in parents]
            result: str | None
            if key == task_id:
                if any(end and end > forecast for end in finishes):
                    raise ValueError("Предложенный прогноз раньше завершения предшественника.")
                result, reason = forecast, "Прогноз указан в сценарии."
                if None in finishes:
                    reason += " Для части предшественников ещё нет даты завершения или прогноза."
            elif completed:
                result, reason = before, "Работа уже завершена. Для следующих работ учтён факт."
            elif _resolved(record):
                result, reason = None, "Работа закрыта без даты завершения. Прогноз не меняется."
            else:
                result, reason = _project_successor(record, info["kind"], floor, finishes)
            ends[key] = completed or result
            if completed:
                status = "completed"
            elif result is None:
                status = "blocked"
            else:
                status = "changed" if result != before else "unchanged"
            rows.append({**info, "due": due, "completed": completed, "before": before,
                         "after": before if status == "blocked" else result,
                         "slackDays": _slack(due, ends[key]), "status": status,
                         "reason": reason, "independentForecast": floor, "plans": plans[key]})
            if status == "changed" and actor == "ai" and schedule.owner_date_protected(before, last):
                rows[-1]["protected"] = True
        versions = [(k, graph.card(k)[2]["revision"] if k in graph.cards else None) for k in sorted(inputs)]
        revision = schedule.payload_hash(["finish-to-start-v1", task_id, forecast, actor, versions, rows])
        return {"id": task_id, "forecast": forecast, "revision": revision, "rows": rows,
                "protectedTotal": sum(1 for row in rows if row.get("protected")),
                "changed": sum(row["status"] == "changed" for row in rows)}

    @staticmethod
    def _validate(task_id: str, forecast: str, actor: str) -> None:
        if not isinstance(task_id, str) or not task_id.strip() or not validate_due(forecast) or actor not in ("manual", "ai"):
            raise ValueError("Для сценария укажите задачу, дату прогноза и автора.")

    def preview(self, task_id: str, forecast: str, *, actor: str = "ai") -> dict[str, Any]:
        self._validate(task_id, forecast, actor)
        with storage.vault_lock(self.root, write=False):
            return self._scenario(_Graph(self.planning), task_id, forecast, actor)

    def _replayed(self, graph: _Graph, task_id: str, forecast: str, revision: str, actor: str) -> dict[str, Any] | None:
        rows = []
        expected_counts = set()
        # A receipt may be on a successor only, when the root already had the
        # requested date. Resolve by ID even if a card has since been renamed.
        rev_bytes = revision.encode("ascii")
        for key, (_, _, record, _) in graph.cards.items():
            raw_state = state_store.read_bytes(self.root, "task", key)
            if revision not in record["body"] and (raw_state is None or rev_bytes not in raw_state):
                continue
            info = graph.describe(key)
            for entry in schedule.schedule_history(record, info["path"], root=self.root):
                if entry.get("scenarioRevision") != revision:
                    continue
                if (entry.get("scenarioRoot"), entry.get("scenarioForecast"), entry["actor"]) != (task_id, forecast, actor):
                    raise storage.ConflictError("Эта версия принадлежит другому сценарию.")
                if "scenarioChanged" in entry:
                    expected_counts.add(entry["scenarioChanged"])
                current, due, completed = record.get("forecast"), record.get("due"), record.get("completed")
                rows.append({**info, "due": due, "completed": completed, "before": current, "after": current,
                             "appliedForecast": entry["after"], "status": "completed" if completed else "unchanged",
                             "slackDays": _slack(due, completed or current),
                             "reason": "Сценарий уже применён. Показаны текущие даты карточки.", "plans": []})
        if rows:
            if expected_counts and expected_counts != {len(rows)}:
                raise storage.ConflictError("В карточках сохранилась только часть записей сценария. Повторите расчёт.")
            plans = _plan_memberships(self.planning, {r["id"] for r in rows})
            for row in rows:
                row["plans"] = plans[row["id"]]
            return {"id": task_id, "forecast": forecast, "revision": revision, "changed": 0, "replayed": True, "rows": rows}
        return None

    def apply(self, task_id: str, forecast: str, revision: str, *, actor: str = "ai") -> dict[str, Any]:
        self._validate(task_id, forecast, actor)
        if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{64}", revision):
            raise ValueError("Укажите версию из предварительного расчёта.")
        with storage.write_lock(self.root):
            graph = _Graph(self.planning)
            replay = self._replayed(graph, task_id, forecast, revision, actor)
            if replay is not None:
                return replay
            try:
                proposal = self._scenario(graph, task_id, forecast, actor)
            except (ValueError, FileNotFoundError) as error:
                raise storage.ConflictError("Условия изменились. Повторите расчёт сценария.") from error
            if proposal["revision"] != revision:
                raise storage.ConflictError("Работы, связи или планы изменились. Повторите расчёт сценария.")
            if proposal["protectedTotal"]:
                raise ManualForecastProtectedError(
                    "Сценарий затрагивает ручной прогноз. Нужна отдельная правка по решению владельца."
                )
            changes: list[FileChange] = []
            stamp = datetime.now(timezone.utc).isoformat()
            for row in proposal["rows"]:
                if row["status"] != "changed":
                    continue
                key = row["id"]
                path, previous, record, header = graph.card(key)
                reason = f'Сценарий «{graph.describe(task_id)["title"]}» на {forecast}. ' + row["reason"]
                change = {"field": "forecast", "before": row["before"], "after": row["after"],
                          "actor": actor, "ownerConfirmed": False, "sources": [], "updated": stamp, "reason": reason,
                          "scenarioRevision": revision, "scenarioRoot": task_id, "scenarioForecast": forecast,
                          "scenarioChanged": proposal["changed"],
                          "independentForecast": row["independentForecast"],
                          "predecessors": graph.parents[key], "revision": schedule.payload_hash([revision, key]),
                          "requestHash": schedule.payload_hash(["scenario", revision, key])}
                entries = schedule.read_entries(record, row["path"], root=self.root)
                updated, (s_path, s_before, s_after) = schedule.prepare_change(self.root, record, header, change, entries)
                changes.append((path, previous, updated))
                changes.append((s_path, s_before, s_after, path))
            plan_transaction.publish(self.root, changes)
            return {**proposal, "replayed": False}

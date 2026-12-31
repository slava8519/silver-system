"""Read-only helpers and seal verification for closed plan snapshots."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from ..core import state_store, storage
from ..core.types import CYCLE_SEAL as CYCLE_SEAL
from .plan_core import CYCLE_HEADING as _CYCLE_HEADING

SNAPSHOT_META = "<!-- brain-cycle: "
SNAPSHOT_ROW = " <!-- brain-cycle-row: "
SNAPSHOT_END = "<!-- /brain-cycle -->"
_PROJECTS_HEADING = "### Проекты, включённые в план на момент закрытия"
_OKR_HEADING = "### Цели и ключевые результаты на момент закрытия"
SNAPSHOT_DATES = ("start", "due", "forecast", "completed")
SNAPSHOT_TABLE = "| Работа | Тип | Начало | Согласованный срок | Прогноз | Факт завершения | Карточка |"
SNAPSHOT_DIVIDER = "|---|---|---|---|---|---|---|"


def snapshot_digest(data: object) -> str:
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _infer_root(plan: Mapping[str, Any], root: Path | None = None) -> Path | None:
    if root is not None:
        return Path(root).resolve()
    raw_path = plan.get("_path") if isinstance(plan, dict) else None
    if raw_path:
        cpath = Path(raw_path).resolve()
        for parent in cpath.parents:
            if parent.name == "Plans":
                return parent.parent
    return None


def _load_state_snapshot(plan: Mapping[str, Any], *, root: Path | None = None) -> dict[str, Any] | None:
    override = plan.get("_closed_snapshot") if isinstance(plan, dict) else None
    if isinstance(override, dict):
        return override
    resolved = _infer_root(plan, root)
    if resolved is None or not isinstance(plan, dict) or not plan.get("id"):
        return None
    present, raw = state_store.get_domain(resolved, "plan", plan["id"], "closedSnapshot")
    if present and isinstance(raw, dict):
        return raw
    return None


def _validate_meta(plan: Mapping[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
    if (not isinstance(meta, dict)
            or meta.get("version") != 1 or meta.get("id") != plan["id"]
            or not isinstance(meta.get("title"), str)
            or not isinstance(meta.get("revision"), str)
            or not re.fullmatch("[0-9a-f]{64}", meta["revision"])
            or not re.fullmatch("[0-9a-f]{64}", plan.get(CYCLE_SEAL, ""))):
        raise ValueError("Invalid closed snapshot metadata")
    if datetime.fromisoformat(meta["closedAt"]).tzinfo is None:
        raise ValueError("closedAt must be timezone-aware")
    return meta


def closed_metadata(plan: Mapping[str, Any], *, root: Path | None = None) -> dict[str, Any] | None:
    """Older plans have neither a seal in YAML nor a reserved snapshot block."""
    body = plan["body"]
    if CYCLE_SEAL not in plan["field_lines"] and SNAPSHOT_META not in body and SNAPSHOT_END not in body:
        return None
    # Legacy mode: embedded <!-- brain-cycle: {...} --> comment in Markdown.
    if SNAPSHOT_META in body or SNAPSHOT_END in body:
        headers = [line for line in body.splitlines() if line.startswith(SNAPSHOT_META)]
        try:
            if len(headers) != 1 or not headers[0].endswith(" -->"):
                raise ValueError
            meta = json.loads(headers[0][len(SNAPSHOT_META):-4])
            return _validate_meta(plan, meta)
        except (ValueError, TypeError, KeyError) as error:
            raise storage.ConflictError("Проверьте отметку закрытия в файле плана.") from error
    # Pure CommonMark mode: read closedSnapshot from Settings/State/plans/<id>.json.
    try:
        snap = _load_state_snapshot(plan, root=root)
        if not isinstance(snap, dict) or not isinstance(snap.get("rows"), list):
            raise ValueError
        return _validate_meta(plan, snap["meta"])
    except (ValueError, TypeError, KeyError, storage.ConflictError) as error:
        raise storage.ConflictError("Проверьте отметку закрытия в файле плана.") from error


def row_cells(row: Mapping[str, Any]) -> str:
    title = storage.markdown_label(row.get("title") or row["id"]).replace("|", "&#124;")
    if row.get("exclusion"):
        title += " · Исключено · " + storage.markdown_label(row["exclusion"]["reason"]).replace("|", "&#124;")
    kind = "Нет карточки" if row.get("missing") else ("Веха" if row["kind"] == "milestone" else "Задача")
    return "| " + " | ".join([title, kind, *(row[k] or "—" for k in SNAPSHOT_DATES)]) + " | "


def project_lines(meta: dict[str, Any], *, legacy: bool = False) -> list[str]:
    projects = meta.get("includedProjects", [])
    if not projects:
        return []
    body = [_PROJECTS_HEADING, "",
            *["- " + storage.markdown_label(p["title"] or p["id"]) for p in projects], ""]
    if legacy:
        return ["<!-- brain-cycle-projects -->", *body[:-1], "<!-- /brain-cycle-projects -->", ""]
    return body


def okr_lines(meta: dict[str, Any], rows: list[dict[str, Any]], *, legacy: bool = False) -> list[str]:
    structure = meta.get("okr")
    if not structure or not structure["objectives"]:
        return []
    tasks = {row["id"]: row for row in rows}
    lines = ["<!-- brain-cycle-okr -->", _OKR_HEADING, ""] if legacy else [_OKR_HEADING, ""]

    def progress_text(entry: Mapping[str, Any]) -> str:
        progress = entry.get("progress")
        if not progress:
            return ""
        value = progress.get("value")
        if value is None:
            return " · готовность не рассчитана"
        return f" · готовность {value}%" + (" (с оценками)" if progress["hasEstimates"] else "")

    def observation_text(obs: Mapping[str, Any], unit: str | None) -> str:
        if not obs:
            return "нет записи"
        value = obs["value"]
        if type(value) is bool:
            value = "да" if value else "нет"
        source = obs["source"]
        label = f'{source["path"]}, строка {source["line"]}'
        link = storage.markdown_link(label, source["path"], str(PurePosixPath(meta["path"]).parent))
        return " ".join(filter(None, (str(value), unit, "·", obs["date"], "·", link)))

    if structure.get("progress"):
        lines.extend(["Период" + progress_text(structure), ""])
    for goal in structure["objectives"]:
        heading = "#### " + storage.markdown_label(goal["title"])
        if goal.get("directionTitle"):
            heading += " · " + storage.markdown_label(goal["directionTitle"])
        if goal.get("exclusion"):
            heading += " · Исключено · " + storage.markdown_label(goal["exclusion"]["reason"])
        lines.extend([heading + progress_text(goal), ""])
        for result in goal["results"]:
            unit = storage.markdown_label(result["unit"] or "")
            line = "- " + storage.markdown_label(result["title"])
            if result.get("exclusion"):
                line += " · Исключено · " + storage.markdown_label(result["exclusion"]["reason"])
            if result.get("weight") is not None:
                line += " · вес КР " + result["weight"]
            if result["target"] is not None:
                line += f' · ориентир {result["target"]} {unit}'
            last = result["measurement"]
            if last:
                line += f' · {last["date"]} · {last["value"]} {unit}'
                source = last["source"]
                label = f'{source["path"]}, строка {source["line"]}'
                link = storage.markdown_link(label, source["path"], str(PurePosixPath(meta["path"]).parent))
                line += " · " + link
            lines.append(line + progress_text(result))
            for project in result.get("contextProjects", []):
                title = storage.markdown_label(project.get("title") or project["id"])
                lines.append("  - Контекстный проект · " + title)
            for criterion in result.get("criteria", []):
                rule = "подтверждение" if criterion["kind"] == "boolean" else " ".join(
                    str(s) for s in (criterion["operator"], criterion["target"], criterion["unit"]) if s is not None)
                label = "  - " + storage.markdown_label(criterion["title"]) + " · " + storage.markdown_label(rule)
                unit_label = storage.markdown_label(criterion.get("unit") or "")
                if criterion.get("baseline"):
                    label += " · база " + observation_text(criterion["baseline"], unit_label)
                lines.append(label + " · факт " + observation_text(criterion.get("measurement"), unit_label))
            for task_id in result["taskIds"]:
                task = tasks[task_id]
                label = "  - " + storage.markdown_label(task.get("title") or task_id)
                weight = result.get("taskWeights", {}).get(task_id)
                if weight is not None:
                    label += " · вес " + weight
                if task.get("readiness"):
                    label += " · готовность " + task["readiness"]["value"] + "%"
                lines.append(label)
        lines.append("")
    if legacy:
        return [*lines, "<!-- /brain-cycle-okr -->", ""]
    return lines


def frozen_rows(plan: Mapping[str, Any], meta: dict[str, Any], *, root: Path | None = None) -> list[dict[str, Any]]:
    """Return original values with their *current* evidence line in the snapshot."""
    body = plan["body"]
    # Legacy mode: embedded <!-- brain-cycle --> / <!-- brain-cycle-row --> / <!-- /brain-cycle -->.
    if SNAPSHOT_META in body or SNAPSHOT_END in body:
        rows, numbers = [], []
        try:
            opened = ended = False
            for number, line in enumerate(body.splitlines(), plan["body_start"]):
                if line.startswith(SNAPSHOT_META):
                    opened = True
                elif line == SNAPSHOT_END:
                    if not opened or ended:
                        raise ValueError
                    ended = True
                elif opened and not ended and SNAPSHOT_ROW in line:
                    visible, encoded = line.rsplit(SNAPSHOT_ROW, 1)
                    if not encoded.endswith(" --> |"):
                        raise ValueError
                    row = json.loads(encoded[:-6])
                    if not visible.startswith(row_cells(row)):
                        raise ValueError
                    rows.append(row)
                    numbers.append(number)
                elif opened and not ended and line.strip() and line not in (SNAPSHOT_TABLE, SNAPSHOT_DIVIDER):
                    raise ValueError
            if not ended or snapshot_digest([meta, rows]) != plan[CYCLE_SEAL]:
                raise ValueError
            for expected in (project_lines(meta, legacy=True), okr_lines(meta, rows, legacy=True)):
                if expected:
                    lines = body.splitlines()
                    start = lines.index(expected[0])
                    if lines[start:start + len(expected) - 1] != expected[:-1]:
                        raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            raise storage.ConflictError("Содержимое снимка изменилось. Проверьте закрытый план в Markdown.") from error
        return [{**row, "snapshotLine": n} for row, n in zip(rows, numbers)]

    # Pure CommonMark mode: verify seal against Settings/State/plans/<id>.json AND rendered Markdown lines.
    try:
        snap = _load_state_snapshot(plan, root=root)
        if not isinstance(snap, dict) or not isinstance(snap.get("rows"), list):
            raise ValueError
        rows = snap["rows"]
        if snapshot_digest([meta, rows]) != plan[CYCLE_SEAL]:
            raise ValueError
        lines = body.splitlines()
        # Locate the snapshot table deterministically (imported closed plans may use custom headings above the table).
        table_idx = next(
            (i for i in range(len(lines) - 2, -1, -1)
             if lines[i] == SNAPSHOT_TABLE and lines[i + 1] == SNAPSHOT_DIVIDER),
            None,
        )
        if table_idx is None:
            raise ValueError
        row_start_idx = table_idx + 2
        numbers = []
        for offset, row in enumerate(rows):
            idx = row_start_idx + offset
            if idx >= len(lines):
                raise ValueError
            line = lines[idx]
            if not line.startswith(row_cells(row)) or not line.endswith(" |"):
                raise ValueError
            numbers.append(plan["body_start"] + idx)
        # Ensure no unexpected extra table row was appended after the sealed rows.
        after_idx = row_start_idx + len(rows)
        if after_idx < len(lines) and lines[after_idx].startswith("| "):
            raise ValueError
        for expected in (project_lines(meta, legacy=False), okr_lines(meta, rows, legacy=False)):
            if expected:
                trimmed = expected[:-1] if expected[-1] == "" else expected
                start = lines.index(trimmed[0])
                if lines[start:start + len(trimmed)] != trimmed:
                    raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError, storage.ConflictError) as error:
        raise storage.ConflictError("Содержимое снимка изменилось. Проверьте закрытый план в Markdown.") from error
    return [{**row, "snapshotLine": n} for row, n in zip(rows, numbers)]

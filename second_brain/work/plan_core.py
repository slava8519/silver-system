"""Shared low-level task/plan constants, date validation, and plan-membership parsing."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import unquote

from ..core import link_sections, state_store, storage
from ..core.types import (
    TASK_SCALARS as TASK_SCALARS,
    task_is_inactive as task_is_inactive,
    task_terminal_state as task_terminal_state,
)
from ..core.entry_dates import validate_due as validate_due

WORK_CARD_FOLDERS: dict[str, str] = {"task": "Tasks", "plan": "Plans"}
FOLDERS = WORK_CARD_FOLDERS
KR_KINDS: dict[str, str] = {"key_result": "Plans/OKR"}
OBJECTIVE_KINDS: dict[str, str] = {"objective": "Plans/OKR/Objectives"}
TASK_DATE_FIELDS = ("due", "forecast", "completed")
TASK_DATE_LABELS: dict[str, str] = {
    "start": "начало",
    "due": "согласованный срок",
    "forecast": "прогноз",
    "completed": "факт завершения",
}
TASKS_HEADING = "## Задачи"
LINKED_TASKS_HEADING = "## Связанные работы"
CYCLE_HEADING = "## Итог цикла"
TASK_ID_MARKER = link_sections.id_marker_prefix("task")
MEMBER_RE = re.compile(r"^\s*[-*+]\s+.+\s+<!-- task-id: ([A-Za-z0-9._~%\-]+) -->\s*$")
MEMBERS_BEGIN, MEMBERS_END = "<!-- plan-members -->", "<!-- /plan-members -->"
MEMBER_HEADINGS = (TASKS_HEADING, LINKED_TASKS_HEADING)


def current_field(record: Mapping[str, Any], header: bytes, field: str) -> str | None:
    return validate_due(storage.editable_scalar(record, header, field))


def _record_path(record: Mapping[str, Any] | None, card_path: Path | None) -> Path | None:
    if card_path is not None:
        return Path(card_path)
    if isinstance(record, dict) and record.get("_path"):
        return Path(record["_path"])
    return None


def _has_legacy_membership(body: str) -> bool:
    return MEMBERS_BEGIN in body or MEMBERS_END in body or TASK_ID_MARKER in body


def membership_lines(
    body: str, *, root: Path | None = None, record: Mapping[str, Any] | None = None,
    card_path: Path | None = None,
) -> tuple[list[str], dict[str, int], int | None, bool]:
    """Return (ordered_ids, line_by_id_0based, legacy_end_or_None, is_legacy)."""
    lines = body.splitlines(keepends=True)
    if _has_legacy_membership(body):
        starts = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == MEMBERS_BEGIN]
        ends = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == MEMBERS_END]
        if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
            raise ValueError("Проверьте границы списка задач в файле плана.")
        ids = []
        line_by_id = {}
        for idx in range(starts[0] + 1, ends[0]):
            line = lines[idx]
            if TASK_ID_MARKER not in line:
                continue
            match = MEMBER_RE.fullmatch(line)
            if not match:
                raise ValueError("Проверьте ссылку и ID задачи в списке плана.")
            identifier = unquote(match[1], errors="strict")
            if identifier in line_by_id:
                raise ValueError(f"Задача дважды указана в плане: {identifier}")
            ids.append(identifier)
            line_by_id[identifier] = idx
        return ids, line_by_id, ends[0], True

    cpath = _record_path(record, card_path)
    if root is not None and cpath is not None:
        root_p = Path(root)
        state_items = None
        if isinstance(record, dict) and record.get("type") in ("plan", "key_result") and record.get("id"):
            present, raw = state_store.get_domain(root_p, record["type"], record["id"], "members")
            if present:
                state_items = raw
        for heading in MEMBER_HEADINGS:
            rows, window = link_sections.read_clean_bullet_links(
                root_p,
                cpath,
                lines,
                heading,
                allowed_kinds=("task",),
                target_prefixes=("Tasks/",),
                state_items=state_items,
                location="плане",
            )
            if window is not None:
                return list(rows.keys()), {k: v[0] for k, v in rows.items()}, None, False
        if isinstance(state_items, list) and state_items:
            ids = [item["id"] for item in state_items if isinstance(item, dict) and item.get("id")]
            return list(dict.fromkeys(ids)), {}, None, False
    return [], {}, None, False


def membership(
    body: str, *, root: Path | None = None, record: Mapping[str, Any] | None = None,
    card_path: Path | None = None,
) -> tuple[list[str], int | None]:
    """Read only the plan's editable membership section; preserve all other prose."""
    ids, _, end, _ = membership_lines(body, root=root, record=record, card_path=card_path)
    return ids, end


def remove_member_line(
    root: Path, path: Path, lines: list[str], index: int, *, legacy: bool, newline: str,
    marker_prefix: str = TASK_ID_MARKER,
) -> None:
    """Unlink one task reference, retaining prose and other legacy ID markers."""
    raw = lines[index]
    if legacy:
        # The relationship reader has validated the marker and decoded the ID.
        marker = raw.rindex(marker_prefix)
        ending = raw[len(raw.rstrip("\r\n")):]
        lines[index] = raw[:marker].rstrip() + (ending or newline)
    links = [norm for _, _, norm in link_sections.extract_line_links(root, path.parent, lines[index])
             if norm.startswith("Tasks/")]
    if len(links) != 1:
        raise storage.ConflictError("Проверьте строку работы. Нужна одна ссылка на карточку задачи.")
    link_sections.remove_clean_link(lines, index, root=root, card_dir=path.parent, norm_rel=links[0])


def strip_legacy_member_markers(lines: list[str]) -> None:
    """Strip legacy <!-- plan-members --> wrappers and trailing <!-- task-id: ... --> from lines in-place."""
    out = []
    for line in lines:
        stripped = line.rstrip("\r\n")
        if stripped in (MEMBERS_BEGIN, MEMBERS_END):
            continue
        ending = line[len(stripped):]
        cleaned = re.sub(r"\s+<!-- task-id: [A-Za-z0-9._~%\-]+ -->\s*$", "", stripped)
        out.append(cleaned + ending)
    lines[:] = out


def _member_heading(lines: list[str], fallback: str) -> str:
    # Use the same priority as membership_lines, including older plans and KRs.
    return next((h for h in MEMBER_HEADINGS if link_sections.section_window(lines, h) is not None), fallback)


def build_members_state(
    root: Path, card_path: Path, lines: list[str], existing_ids: Iterable[str], *, existing_state: object = None,
    extra_paths: Mapping[str, str] | None = None,
) -> list[dict[str, str]]:
    """Build canonical Settings/State members list [{"id": tid, "path": rel}, ...]."""
    root_p = Path(root)
    path_by_id = {}
    if isinstance(existing_state, list):
        for item in existing_state:
            if isinstance(item, dict) and item.get("id") and item.get("path"):
                path_by_id[item["id"]] = item["path"]
    if extra_paths:
        path_by_id.update(extra_paths)
    # Also learn paths from any links currently in lines.
    for line in lines:
        for _, _, norm in link_sections.extract_line_links(root_p, Path(card_path).parent, line.rstrip("\r\n")):
            if norm.startswith("Tasks/"):
                cid = link_sections.read_card_id(root_p, norm, ("task",))
                if cid:
                    path_by_id[cid] = norm
    result = []
    for tid in dict.fromkeys(existing_ids):
        entry = {"id": tid}
        if tid in path_by_id:
            entry["path"] = path_by_id[tid]
        result.append(entry)
    if extra_paths:
        # A new Markdown section takes precedence over state-only or legacy
        # membership. Refuse publication if any earlier work would disappear.
        rows, _ = link_sections.read_clean_bullet_links(
            root_p, card_path, lines, _member_heading(lines, MEMBER_HEADINGS[0]),
            allowed_kinds=("task",), target_prefixes=("Tasks/",), state_items=result, location="плане или КР",
        )
        if list(rows) != [item["id"] for item in result]:
            raise storage.ConflictError("Проверьте список работ в плане или КР. Изменение скроет прежние связи.")
    return result


def review_token_path(root: Path, bucket: str, key: str) -> Path:
    """Return the vaulted path for a Settings/Reviews/<bucket>/<key>.txt token receipt."""
    return storage.inside_vault(root, f"Settings/Reviews/{bucket}/{key}.txt")


def read_review_token(root: Path, bucket: str, key: str) -> str | None:
    """Read an ASCII review receipt token from Settings/Reviews/<bucket>/<key>.txt, or None."""
    receipt = review_token_path(root, bucket, key)
    return receipt.read_text(encoding="ascii").strip() if receipt.exists() else None


def write_review_token(root: Path, bucket: str, key: str, token: str) -> None:
    """Atomically persist an ASCII review receipt token under Settings/Reviews/<bucket>/<key>.txt."""
    receipt = review_token_path(root, bucket, key)
    before = receipt.read_bytes() if receipt.exists() else None
    receipt.parent.mkdir(parents=True, exist_ok=True)
    storage.replace_bytes(receipt, before, (token + "\n").encode("ascii"))


def insert_task(
    lines: list[str], end: int | None, task: Mapping[str, Any], target: Path, plan_path: Path, newline: str, *,
    heading: str = TASKS_HEADING,
) -> None:
    link = storage.markdown_link(task["title"], target, plan_path.parent)
    member = f"- {link}"
    if end is not None or any(l.rstrip("\r\n") in (MEMBERS_BEGIN, MEMBERS_END) or TASK_ID_MARKER in l for l in lines):
        strip_legacy_member_markers(lines)
    link_sections.insert_clean_link(lines, _member_heading(lines, heading), member, newline)

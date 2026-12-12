"""Classify free-form project statuses for views and routing."""

from __future__ import annotations

import re


_CANCELLED_PROJECT_STATUS = re.compile(
    r"^(?:[\W_]*)(?:cancelled|canceled|отмен[её]н[аоы]?|отмена)(?:\b|$)",
    re.I,
)
_DONE_PROJECT_STATUS = re.compile(
    r"^(?:[\W_]*)(?:done|completed|complete|finished|closed|archived|"
    r"заверш[её]н[аоы]?|закрыт[аоы]?|выполнен[аоы]?|сдан[аоы]?|в\s+архиве|архив)(?:\b|$)",
    re.I,
)
_ON_HOLD_PROJECT_STATUS = re.compile(
    r"^(?:[\W_]*)(?:on[\s_-]*hold|hold|paused?|frozen|deferred|postponed|blocked|"
    r"на\s+паузе|пауза|заморожен[аоы]?|приостановлен[аоы]?|отложен[аоы]?|заблокирован[аоы]?|на\s+удержании)(?:\b|$)",
    re.I,
)
_PLANNED_PROJECT_STATUS = re.compile(
    r"^(?:[\W_]*)(?:planned|idea|draft|backlog|proposed|"
    r"идея|планируется|в\s+планах|черновик|бэклог)(?:\b|$)",
    re.I,
)


def project_status_group(value: object) -> str:
    """Classify a free-form project status into a canonical lifecycle bucket."""
    if not isinstance(value, str):
        return "active"
    text = value.strip()
    if not text:
        return "active"
    if _CANCELLED_PROJECT_STATUS.match(text):
        return "cancelled"
    if _DONE_PROJECT_STATUS.match(text):
        return "done"
    if _ON_HOLD_PROJECT_STATUS.match(text):
        return "on_hold"
    if _PLANNED_PROJECT_STATUS.match(text):
        return "planned"
    return "active"


def is_closed_project_status(value: object) -> bool:
    return project_status_group(value) in ("done", "cancelled")

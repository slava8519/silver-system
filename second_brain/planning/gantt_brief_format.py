"""Structural validation for the short brief written by AI for a Gantt summary row."""

from __future__ import annotations

import re

_SERVICE_MARKER = re.compile(r"<!--\s*/?(?:plan-|okr-|task-id:|task-readiness:)")


def validate_group_brief(text: str) -> None:
    if not isinstance(text, str) or not text.strip() or len(text.strip()) > 700:
        raise ValueError("Укажите сводку длиной до 700 знаков.")
    if _SERVICE_MARKER.search(text):
        raise ValueError("Текст строки не может содержать служебные метки плана или OKR.")

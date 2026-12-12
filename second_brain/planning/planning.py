"""Plan operations with the standard key-result and readiness provider."""

from __future__ import annotations

from pathlib import Path

from ..okr import readiness_api
from ..work.api import PlanStore


class Planning(PlanStore):
    def __init__(self, root: str | Path) -> None:
        super().__init__(root, readiness_api)

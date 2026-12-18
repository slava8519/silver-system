"""Test-only helpers for manipulating Settings/State/ JSON fixtures."""

from __future__ import annotations

from pathlib import Path

from second_brain.core import state_store


def delete_state(root: Path, kind: str, entity_id: str) -> bool:
    if kind not in state_store.BUCKETS or not entity_id:
        return False
    path = state_store.state_path(root, kind, entity_id)
    if not path.exists():
        return False
    state_store.parse_state(root, path, path.read_bytes(), expected_kind=kind, expected_id=entity_id)
    path.unlink()
    return True

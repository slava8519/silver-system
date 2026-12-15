"""Revalidate the selected vault for long-lived MCP and web sessions."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
import os
from pathlib import Path
import sqlite3

from ..gateway import api


def directory_binding(root: Path) -> str:
    """Use the same path and directory identity as Gateway and dashboard discovery."""
    return api.vault_key(root)


@dataclass(frozen=True)
class GatewayBinding:
    home: Path
    root: Path
    revision: str
    session: str
    restricted: bool

    def current(self) -> bool:
        try:
            path = api.local_root(self.home, self.revision, session=self.session)
            if path.resolve(strict=True) == self.root:
                return True
        except (ValueError, RuntimeError, OSError, sqlite3.Error):
            pass
        # A browser can observe a replacement and a rollback between two
        # Gateway heartbeats. Latch the invalidation for the entire session.
        if self.session:
            with suppress(ValueError, RuntimeError, OSError, sqlite3.Error):
                api.local_close(self.home, self.session)
        return False


def gateway_binding(root: Path) -> GatewayBinding | None:
    """Standalone MCP and web servers have no parent or shared lifetime."""
    if "SECOND_BRAIN_GATEWAY_REVISION" not in os.environ:
        return None
    home = Path(os.environ.get("SECOND_BRAIN_GATEWAY_HOME", ""))
    binding = GatewayBinding(
        home, root, os.environ["SECOND_BRAIN_GATEWAY_REVISION"],
        os.environ.get("SECOND_BRAIN_GATEWAY_SESSION", ""),
        os.environ.get("SECOND_BRAIN_GATEWAY_MODE") != "daily",
    )
    if not home.is_absolute() or not binding.current():
        raise ValueError("stale_profile")
    return binding

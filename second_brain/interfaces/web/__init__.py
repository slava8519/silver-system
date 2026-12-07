"""Web interface package for second_brain."""

from __future__ import annotations

from .webserver import serve as serve
from .webserver import server as server
from .webserver import start_background as start_background
from .webserver import stop_background as stop_background

__all__ = ["serve", "server", "start_background", "stop_background"]

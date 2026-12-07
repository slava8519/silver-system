"""Command-line interface package for second_brain."""

from __future__ import annotations

from .runner import command_line as command_line
from .runner import main as main
from .runner import run as run

__all__ = ["command_line", "main", "run"]

"""Run the file-based second brain from the project directory."""

from __future__ import annotations

import sys

from .interfaces.cli.runner import command_line as command_line
from .interfaces.cli.runner import list_records as list_records
from .interfaces.cli.runner import main as main
from .interfaces.cli.runner import run as run
from .interfaces.cli.runner import summary as summary

if __name__ == "__main__":
    sys.exit(main())

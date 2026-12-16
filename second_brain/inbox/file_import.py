"""Import a local file only through the shared bounded file reader."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..core.import_files import read_import
from .capture import Capture, MAX_FILE_BYTES


def import_file(root: Path, source: Path, *, allow_inbox: bool = False) -> dict[str, Any]:
    data = read_import(root, source, MAX_FILE_BYTES, allow_inbox=allow_inbox)
    return Capture(root).save_file(source.name, data)

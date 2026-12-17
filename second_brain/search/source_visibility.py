"""Line visibility for shared original excerpts, including identical source copies."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
import re
from typing import Any
from urllib.parse import unquote

from ..core import evidence
from ..inbox.api import private_source_lines as private_source_lines
from ..planning.api import redact_gantt_report


PRIVATE_MARKER = "[…]"
_CONTENT_ADDRESS = re.compile(r"Sources/Originals/([0-9a-f]{64})\.(?:txt|md)", re.IGNORECASE)


def original_matches(relative: str, source_id: str) -> bool:
    """A changed content-addressed original cannot inherit a different file's visibility."""
    match = _CONTENT_ADDRESS.fullmatch(relative)
    return not match or match[1].lower() == source_id


_WEEKLY_LINK = re.compile(r" · строка (\d+)\]\((?:\.\./)+(Sources/(?:Originals|Extracted)/[^)]+)\)")


def redact_report(root: Path, path: Path, raw: str) -> str:
    """Do not expose a closed event via the Markdown edition or its search result."""
    if path.parent.name == "Gantt" or 'type: "gantt_report"' in raw.partition("\n---\n")[0]:
        return redact_gantt_report(root, path, raw)
    if "weekly_review" not in raw or " · строка " not in raw:
        return raw
    records: dict[Path, Any] = {}
    masks: dict[str, set[int]] = {}
    rows = raw.splitlines(keepends=True)
    for i, row in enumerate(rows):
        for match in _WEEKLY_LINK.finditer(row):
            try:
                relative = PurePosixPath(unquote(match[2]))
                key, lines = evidence.original_identity_lines(root, relative, cache=records)
                if key not in masks:
                    masks[key] = private_source_lines(root, key, cache=records)
                number = int(match[1])
                if 1 <= number <= len(lines) and number not in masks[key]:
                    continue
            except (OSError, ValueError):
                pass
            rows[i] = PRIVATE_MARKER + row[len(row.rstrip("\r\n")):]
            break
    return "".join(rows)

"""JSON inside legacy Markdown comments, kept byte-compatible for revision checks."""

from __future__ import annotations

import json
from typing import Any, Mapping, cast


def format_marker(prefix: str, fields: Mapping[str, Any]) -> str:
    content = json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
    # The source text is allowed to contain literal HTML comment delimiters.
    return prefix + content.replace("<", "\\u003c").replace(">", "\\u003e") + " -->"


def parse_markup(line: str, prefix: str) -> dict[str, Any]:
    if not line.endswith(" -->"):
        raise ValueError("Повреждена служебная строка в карточке человека.")
    try:
        fields = json.loads(line[len(prefix):-4])
    except ValueError:
        fields = None
    if not isinstance(fields, dict):
        raise ValueError("Не удалось прочитать служебную строку в карточке человека.")
    return cast("dict[str, Any]", fields)

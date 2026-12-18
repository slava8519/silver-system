"""Append one visible paragraph without normalizing earlier Markdown."""

from __future__ import annotations

from . import storage
from .markdown_sections import prose_lines


def append_paragraph(body: str, header: bytes, text: str) -> tuple[str, int]:
    """Return the unchanged prefix plus one visible paragraph, and its zero-based body line."""
    if not text.strip() or text.splitlines() != [text] or text.startswith(("    ", "\t")):
        raise ValueError("Для добавления нужен непустой абзац обычного текста в одну строку.")
    newline = storage.markdown_newline(body, header)
    prefix = body
    if body and not body.endswith(("\r", "\n")):
        prefix += newline
    lines = prefix.splitlines()
    if lines and lines[-1].strip():
        # A final lone CR in a mixed file would absorb a new LF into CRLF.
        prefix += "\r\n" if prefix.endswith("\r") and newline == "\n" else newline
        lines.append("")
    # Look for the exact line in prose, including the candidate. A matching
    # example inside a code block or hidden comment is not a previous edit.
    lines.append(text)
    for index, visible in prose_lines(lines):
        if visible == text == lines[index]:
            if index < len(lines) - 1:
                return body, index
            return prefix + text + newline, index
    raise ValueError("Абзац скрыт кодом или комментарием. Проверьте разметку заметки.")

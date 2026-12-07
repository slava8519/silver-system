"""Shared HTML rendering for cited `.source-lines` blocks in web responses."""

from __future__ import annotations

from collections.abc import Iterable
from html import escape


def render_source_lines(
    lines: Iterable[tuple[int, str]],
    *,
    cited_line: int | None = None,
    language: str = "ru",
    include_range: bool = True,
    wrap_container: bool = True,
) -> str:
    """Render numbered Markdown source lines with optional cited-line highlight."""
    rows: list[str] = []
    for n, text in lines:
        attrs = (
            'class="source-line highlight" id="cited-line"'
            if cited_line is not None and n == cited_line
            else 'class="source-line"'
        )
        rows.append(
            f'<div {attrs}><span class="line-number">{n}</span>'
            f'<code class="line-text">{escape(text)}</code></div>'
        )
    body = "".join(rows)
    if wrap_container:
        body = f'<div class="source-lines">{body}</div>'
    if include_range and cited_line is not None:
        label = "Line" if language == "en" else "Строка"
        return f'<p class="source-range">{label} {cited_line}</p>{body}'
    return body

"""Markdown link sections backed by Settings/State/ graphs and legacy ID markers."""

from __future__ import annotations

from pathlib import Path
import posixpath
import re
from typing import Any
from urllib.parse import unquote, urlsplit

from . import plan_transaction, state_store, storage
from .markdown_sections import fenced_lines
from .text_utils import require_line


_INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)")
_LINK_RE = re.compile(
    r"""(?<!\\)\[(?:\\.|[^\[\]\\])*\]\(\s*(?:<([^<>\n]+)>|([^\s()]+|[^()\n]+?(?=\s+(?:"[^"\n]*"|'[^'\n]*')\s*\)|\s*\))))(?:\s+(?:"[^"\n]*"|'[^'\n]*'))?\s*\)"""
)
_GENERATED_BULLET = re.compile(r"^\s*[-*+]\s+\[(?:\\.|[^\]\\])*\]\([^)]+\)\s*$")
GENERATED_LABELED_RE = re.compile(r"^(?:Моя карточка|Моя команда)\s+—\s+\[(?:\\.|[^\]\\])*\]\([^)]+\)\s*$")


def marker_bounds(lines: list[str], markers: tuple[str, str]) -> tuple[int, int] | None:
    starts = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == markers[0]]
    ends = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == markers[1]]
    if not starts and not ends:
        return None
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise storage.ConflictError("Проверьте границы раздела связей в Markdown.")
    return starts[0], ends[0]


def connections(
    lines: list[str], markers: tuple[str, str], kind: str, *, location: str = "карточке КР",
) -> tuple[dict[str, tuple[int, re.Match[str]]], tuple[int, int] | None]:
    bounds = marker_bounds(lines, markers)
    rows = {}
    if bounds:
        prefix = f"<!-- {kind}-id:"
        pattern = re.compile(r"(?<=\s)" + re.escape(prefix) + r" ([A-Za-z0-9._~%\-]+) -->")
        for index in range(bounds[0] + 1, bounds[1]):
            line = lines[index]
            marker = pattern.search(line)
            if prefix in line and (not marker or line.count(prefix) != 1):
                raise storage.ConflictError(f"Проверьте ID связи в {location}.")
            if marker:
                identifier = require_line(unquote(marker[1], errors="strict"), "ID связи")
                if identifier in rows:
                    raise storage.ConflictError(f"Одна связь дважды указана в {location}.")
                rows[identifier] = (index, marker)
    return rows, bounds


def section_window(lines: list[str], heading: str) -> tuple[int, int, int] | None:
    """Return (heading_idx, body_start, section_end) for a level-2 heading, ignoring fenced code."""
    plain = [line.rstrip("\r\n") for line in lines]
    code, _ = fenced_lines(plain, comments=False)
    matches = [i for i, line in enumerate(plain) if i not in code and line == heading]
    if not matches:
        return None
    if len(matches) > 1:
        raise storage.ConflictError(f"Повтор раздела «{heading}» в Markdown.")
    start = matches[0]
    body_start = start + 1
    end = next(
        (i for i in range(body_start, len(plain)) if i not in code and re.match(r"^#{1,2}\s", plain[i])),
        len(plain),
    )
    return start, body_start, end


def resolve_relative_md(root: Path, card_dir: Path, raw_url: str) -> str | None:
    """Resolve a relative Markdown link URL against card_dir into a normalized vault POSIX path."""
    if not raw_url:
        return None
    try:
        parsed = urlsplit(raw_url)
    except ValueError:
        return None
    if parsed.scheme or parsed.netloc or not parsed.path or parsed.path.startswith("/"):
        return None
    try:
        decoded = unquote(parsed.path, errors="strict")
    except (ValueError, UnicodeDecodeError):
        return None
    if not decoded or "\\" in decoded or "\0" in decoded:
        return None
    src_rel = card_dir.relative_to(root).as_posix()
    joined = decoded if src_rel == "." else posixpath.join(src_rel, decoded)
    norm = posixpath.normpath(joined)
    if norm in (".", "..") or norm.startswith("../"):
        return None
    return norm


def extract_line_links(root: Path, card_dir: Path, line: str) -> list[tuple[int, int, str]]:
    """Return [(start, end, norm_rel), ...] for relative Markdown links outside inline code."""
    results: list[tuple[int, int, str]] = []
    # Mask inline code with equal-length spaces so match offsets stay exact.
    masked = _INLINE_CODE.sub(lambda m: " " * len(m.group(0)), line)
    for match in _LINK_RE.finditer(masked):
        raw_url = (match.group(1) or match.group(2) or "").strip()
        norm = resolve_relative_md(root, card_dir, raw_url)
        if norm is not None:
            results.append((match.start(), match.end(), norm))
    return results


def read_card_id(root: Path, norm_rel: str, allowed_kinds: tuple[str, ...]) -> str | None:
    """Fast header-only ID lookup for a Markdown card path (respecting pending rollback)."""
    if storage.is_personalization_path(norm_rel):
        return None
    try:
        path = storage.inside_vault(root, norm_rel)
    except ValueError:
        return None
    previous = plan_transaction.previous_versions(root)
    if path in previous:
        raw_bytes = previous[path][0]
        if raw_bytes is None:
            return None
        if raw_bytes.startswith(b"\xef\xbb\xbf"):
            raw_bytes = raw_bytes[3:]
        header_end = raw_bytes.find(b"\n---", 3)
        if header_end == -1:
            return None
        after_end = raw_bytes.find(b"\n", header_end + 4)
        header = raw_bytes[: after_end + 1] if after_end != -1 else raw_bytes
    else:
        if not path.is_file() or path.is_symlink():
            return None
        try:
            header = storage.read_header(path)
        except OSError:
            return None
    kind_val = None
    id_val = None
    for raw in header.splitlines()[1:-1]:
        if raw.startswith(b"type:"):
            try:
                kind_val = storage.parse_scalar(raw[5:].decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return None
        elif raw.startswith(b"id:"):
            try:
                id_val = storage.parse_scalar(raw[3:].decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return None
    if kind_val in allowed_kinds and isinstance(id_val, str) and id_val.strip():
        return id_val
    return None


def state_path_map(state_items: Any) -> dict[str, str]:
    """Build norm_rel -> id lookup from a Settings/State/ relationship array."""
    mapping: dict[str, str] = {}
    if isinstance(state_items, list):
        for item in state_items:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and isinstance(item.get("path"), str):
                mapping[item["path"]] = item["id"]
    elif isinstance(state_items, dict):
        for item in state_items.values():
            if isinstance(item, dict) and isinstance(item.get("id"), str) and isinstance(item.get("path"), str):
                mapping[item["path"]] = item["id"]
    return mapping


def _state_basename_map(state_items: Any) -> dict[str, str]:
    """Build unique basename -> id lookup for fallback when the containing card moved across folder depths."""
    counts: dict[str, set[str]] = {}
    items = state_items if isinstance(state_items, list) else (list(state_items.values()) if isinstance(state_items, dict) else [])
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("id"), str) and isinstance(item.get("path"), str):
            base = posixpath.basename(item["path"])
            if base:
                counts.setdefault(base, set()).add(item["id"])
    return {base: next(iter(ids)) for base, ids in counts.items() if len(ids) == 1}


def _extract_raw_relative_urls(line: str) -> list[str]:
    masked = _INLINE_CODE.sub(lambda m: " " * len(m.group(0)), line)
    urls: list[str] = []
    for match in _LINK_RE.finditer(masked):
        raw_url = (match.group(1) or match.group(2) or "").strip()
        if not raw_url:
            continue
        try:
            parsed = urlsplit(raw_url)
        except ValueError:
            continue
        if parsed.scheme or parsed.netloc or not parsed.path or parsed.path.startswith("/"):
            continue
        try:
            decoded = unquote(parsed.path, errors="strict")
        except (ValueError, UnicodeDecodeError):
            continue
        if decoded and "\\" not in decoded and "\0" not in decoded:
            urls.append(decoded)
    return urls


def read_clean_bullet_links(
    root: Path,
    card_path: Path,
    lines: list[str],
    heading: str,
    *,
    allowed_kinds: tuple[str, ...],
    target_prefixes: tuple[str, ...],
    state_items: Any = None,
    location: str = "карточке",
    allow_plain: bool = False,
) -> tuple[dict[str, tuple[int, str]], tuple[int, int, int] | None]:
    """Parse clean bullet (or optionally plain) links in `## <heading>` into {id: (line_index, norm_rel)}."""
    window = section_window(lines, heading)
    if window is None:
        return {}, None
    _, body_start, end = window
    plain = [line.rstrip("\r\n") for line in lines]
    code, _ = fenced_lines(plain, comments=False)
    fallback_by_path = state_path_map(state_items)
    fallback_by_base = _state_basename_map(state_items)
    rows: dict[str, tuple[int, str]] = {}
    for i in range(body_start, end):
        if i in code:
            continue
        raw = plain[i]
        if not allow_plain and not re.match(r"^\s*[-*+]\s+", raw):
            continue
        if allow_plain and not raw.strip():
            continue
        all_links = extract_line_links(root, card_path.parent, raw)
        links = [
            (s, e, norm) for s, e, norm in all_links
            if any(norm.startswith(pref) for pref in target_prefixes)
        ]
        # Resolve the first link matching target_prefixes (canonical link for this bullet).
        resolved_ids = []
        for _, _, norm in links:
            cid = read_card_id(root, norm, allowed_kinds) or fallback_by_path.get(norm)
            if cid:
                resolved_ids.append((cid, norm))
        if not resolved_ids and fallback_by_base:
            # Handle the case where the containing card itself was moved to a different folder depth.
            for decoded_url in _extract_raw_relative_urls(raw):
                base = posixpath.basename(decoded_url)
                cid = fallback_by_base.get(base)
                if cid:
                    resolved_ids.append((cid, decoded_url))
        if not resolved_ids:
            continue
        unique_ids = list(dict.fromkeys(cid for cid, _ in resolved_ids))
        if len(unique_ids) > 1:
            raise storage.ConflictError(f"Для каждой связи в {location} нужна отдельная строка.")
        cid, norm = resolved_ids[0]
        if cid in rows:
            raise storage.ConflictError(f"Одна связь дважды указана в {location}.")
        rows[cid] = (i, norm)
    return rows, window


def replace_section_content(
    lines: list[str],
    heading: str,
    content_lines: list[str] | None,
    newline: str,
    *,
    before_headings: tuple[str, ...] = (),
) -> None:
    """Replace or remove a pure CommonMark `## <heading>` section without touching other sections."""
    window = section_window(lines, heading)
    cleaned = [line.rstrip("\r\n") for line in (content_lines or []) if line.rstrip("\r\n").strip()]
    if not cleaned:
        if window is None:
            return
        start, _, end = window
        # Also trim one preceding blank line if present and not collapsing heading glue.
        trim_start = start
        if trim_start > 0 and not lines[trim_start - 1].strip():
            trim_start -= 1
        del lines[trim_start:end]
        return
    block = [heading + newline, newline, *(line + newline for line in cleaned)]
    if window is not None:
        start, _, end = window
        has_following = end < len(lines)
        if has_following:
            block.append(newline)
        lines[start:end] = block
        return
    # Insert before the earliest target heading if found, otherwise append at end.
    insert_at = None
    for target in before_headings:
        target_win = section_window(lines, target)
        if target_win is not None:
            pos = target_win[0]
            if insert_at is None or pos < insert_at:
                insert_at = pos
    if insert_at is not None:
        prefix = []
        if insert_at > 0 and lines[insert_at - 1].strip():
            if not lines[insert_at - 1].endswith(("\r", "\n")):
                lines[insert_at - 1] += newline
            prefix.append(newline)
        lines[insert_at:insert_at] = [*prefix, *block, newline]
        return
    if lines and not lines[-1].endswith(("\r", "\n")):
        lines[-1] += newline
    if lines and lines[-1].strip():
        lines.append(newline)
    lines.extend(block)


def insert_clean_link(lines: list[str], heading: str, link_line: str, newline: str) -> None:
    """Insert a clean Markdown link line inside `## <heading>` (creating the section if absent)."""
    window = section_window(lines, heading)
    if window is None:
        if lines and not lines[-1].endswith(("\r", "\n")):
            lines[-1] += newline
        if lines and lines[-1].strip():
            lines.append(newline)
        lines.extend([heading + newline, newline, link_line + newline])
        return
    _, body_start, end = window
    # Insert right after the last non-blank line inside the section.
    insert_at = end
    while insert_at > body_start and not lines[insert_at - 1].strip():
        insert_at -= 1
    if insert_at == body_start:
        # Ensure blank line after heading if section was empty.
        if body_start < end and not lines[body_start].strip():
            lines.insert(body_start + 1, link_line + newline)
        else:
            lines.insert(body_start, newline)
            lines.insert(body_start + 1, link_line + newline)
    else:
        if not lines[insert_at - 1].endswith(("\r", "\n")):
            lines[insert_at - 1] += newline
        lines.insert(insert_at, link_line + newline)


def remove_clean_link(
    lines: list[str], index: int, *, root: Path | None = None, card_dir: Path | None = None,
    norm_rel: str | None = None,
) -> None:
    """Remove a generated link line, or strip only the link when owner prose surrounds it."""
    raw = lines[index]
    ending = raw[len(raw.rstrip("\r\n")):]
    stripped = raw.rstrip("\r\n")
    if _GENERATED_BULLET.fullmatch(stripped) or GENERATED_LABELED_RE.fullmatch(stripped):
        lines[index] = ""
        return
    if root is not None and card_dir is not None and norm_rel is not None:
        for start, end, found_rel in extract_line_links(root, card_dir, stripped):
            if found_rel == norm_rel:
                before = stripped[:start].rstrip(" \t")
                after = stripped[end:]
                for prefix in ("Моя карточка —", "Моя команда —"):
                    if before == prefix:
                        before = ""
                        break
                cleaned = (before + after).strip()
                lines[index] = (cleaned + ending) if cleaned and cleaned not in ("-", "*", "+") else ""
                return
    lines[index] = ""

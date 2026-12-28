"""Shared constants, validation, card lookup, and link rewriting helpers for lifecycle operations."""

from __future__ import annotations

from contextlib import suppress
from itertools import count
import os
from pathlib import Path
import posixpath
import re
from typing import Iterable, NamedTuple
from unicodedata import normalize
from urllib.parse import SplitResult, quote, unquote, urlsplit, urlunsplit

from ...core import state_store, storage
from ...planning import api as planning
from ...planning.api import GROUP_FIELDS
from ...core.markdown_sections import fenced_lines
from ...okr.api import KR_FIELDS, parse_key_result
from ...core.types import PLAN_SCALARS, Record


MANAGED_FOLDERS: tuple[str, ...] = (*storage.KINDS.values(), "Tasks", "Plans")
MANAGED_KINDS: dict[str, str] = {
    **storage.KINDS,
    "task": "Tasks",
    "plan": "Plans",
    "objective": "Plans/OKR/Objectives",
    "key_result": "Plans/OKR",
}
ALL_CARD_FOLDERS: tuple[str, ...] = (*MANAGED_FOLDERS, "People")
EDITABLE_NAVIGATION = ("Settings/Intake", "Settings/Formats", "Home.md", "Start-Here.md")
# Versioned report templates are reference sources, but their saved contents are immutable.
NAVIGATION_SOURCES = (*EDITABLE_NAVIGATION, "Settings/Templates")
LINK_REWRITE_FOLDERS: tuple[str, ...] = (
    "Plans",
    "Tasks",
    "Projects",
    "Notes",
    "Directions",
    "People",
    "Settings/Owner.md",
    *EDITABLE_NAVIGATION,
)
ALL_TYPES: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(storage.KINDS, ()),
    "task": planning.TASK_SCALARS,
    "plan": PLAN_SCALARS,
    "objective": ("plan_id",),
    "key_result": KR_FIELDS,
    "report_issue": storage.REPORT_ISSUE_FIELDS,
    "gantt_group": GROUP_FIELDS,
    "person": (),
    "team": (),
}
LINK_PATTERN = (
    r'''(?<!\\)(?P<label>\[(?:\\.|[^\[\]\\])*\])\(\s*(?:(?P<bracketed><[^<>\n]+>)|'''
    r'''(?P<plain>[^\s()]+|[^()\n]+?(?=\s+(?:"[^"\n]*"|'[^'\n]*')\s*\)|\s*\))))'''
    r'''(?P<title>\s+(?:"[^"\n]*"|'[^'\n]*'))?\s*\)'''
)
INLINE_OR_LINK = re.compile(r"(?<!`)(?P<ticks>`+)(?!`).*?(?<!`)(?P=ticks)(?!`)|" + LINK_PATTERN)
LINKS_WITH_WIKI = re.compile(INLINE_OR_LINK.pattern + r"|(?<!\\)\[\[(?P<wiki>[^\[\]\n]+)\]\]")
SEALED_BLOCKS: tuple[tuple[str, str], ...] = (
    ("<!-- brain-cycle: ", "<!-- /brain-cycle -->"),
    ("<!-- brain-cycle-projects -->", "<!-- /brain-cycle-projects -->"),
    ("<!-- brain-cycle-okr -->", "<!-- /brain-cycle-okr -->"),
    ("<!-- brain-project-links -->", "<!-- /brain-project-entry -->"),
    ("<!-- brain-gantt-references -->", "<!-- /brain-gantt -->"),
    ("<!-- okr-criteria -->", "<!-- /okr-criteria -->"),
    ("<!-- people-history -->", "<!-- /people-history -->"),
)


def vault_root(root: Path) -> Path:
    resolved = Path(root).expanduser().resolve()
    if not resolved.is_dir():
        raise FileNotFoundError(f"Хранилище не найдено: {resolved}")
    return resolved


def validate_single_line(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or value.splitlines() != [value] or "\0" in value:
        raise ValueError(f"Укажите корректный {label}.")
    return value


def validate_bool(value: bool, label: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"Параметр {label} должен быть логическим значением.")
    return value


def validate_revision(revision: str) -> str:
    return validate_single_line(revision, "идентификатор ревизии")


def validate_title(new_title: str) -> str:
    if not isinstance(new_title, str) or not new_title.strip() or new_title.splitlines() != [new_title] or "\0" in new_title:
        raise ValueError("Укажите непустое название записи в одну строку.")
    return new_title.strip()


def iter_md_files(root: Path, folders: Iterable[str]) -> list[Path]:
    paths: list[Path] = []
    for folder in folders:
        start = storage.inside_vault(root, folder)
        if start.is_symlink():
            continue
        if start.is_file():
            if start.suffix.lower() == ".md":
                paths.append(start)
            continue
        if not start.is_dir():
            continue
        for current, dirs, files in os.walk(start):
            current_path = Path(current)
            dirs[:] = sorted(
                d for d in dirs
                if not d.startswith(".") and not (current_path / d).is_symlink()
            )
            for name in sorted(files):
                if name.startswith("."):
                    continue
                path = current_path / name
                if path.suffix.lower() != ".md" or path.is_symlink() or not path.is_file():
                    continue
                paths.append(path)
    return paths


def split_frontmatter(data: bytes) -> tuple[bytes, bytes]:
    lines = data.splitlines(keepends=True)
    if not lines or not storage.frontmatter_start(lines[0]):
        return b"", data
    end = next((i for i in range(1, len(lines)) if lines[i].rstrip(b"\r\n") in (b"---", b"...")), None)
    if end is None:
        return b"", data
    return b"".join(lines[:end + 1]), b"".join(lines[end + 1:])


def header_kind(header: bytes) -> str | None:
    if not header:
        return None
    for line in header.splitlines():
        if line.startswith(b"type:"):
            try:
                value = storage.parse_scalar(line[5:].decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            if value in ALL_TYPES:
                return str(value)
    return None


def parse_any_card(path: Path, data: bytes) -> Record | None:
    header, _ = split_frontmatter(data)
    kind = header_kind(header)
    if kind is None:
        return None
    try:
        record, _ = storage.parse_record(path, data, kinds=(kind,), optional_scalars=ALL_TYPES[kind])
        return record
    except (ValueError, UnicodeDecodeError):
        return None


def extract_heading(text: str) -> str | None:
    lines = text.splitlines()
    fenced, _ = fenced_lines(lines, comments=False)
    for index, line in enumerate(lines):
        if index in fenced:
            continue
        match = re.match(r"^\s*#\s+(.+?)\s*$", line)
        if match:
            return match[1]
    return None


def raw_header_scalars(header: bytes) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in header.splitlines()[1:-1]:
        key, sep, raw = line.partition(b":")
        if not sep:
            continue
        name = key.decode("utf-8", errors="replace").strip()
        if name in ("id", "type", "title", "direction", "project", "objective_id", "plan_id", "group_key"):
            with suppress(ValueError, UnicodeDecodeError):
                values[name] = str(storage.parse_scalar(raw.decode("utf-8")))
    return values


def locate_card_in_vault(
    root: Path,
    record_id: str,
    *,
    folders: Iterable[str] = ALL_CARD_FOLDERS,
) -> list[tuple[Path, bytes, Record, bytes]]:
    matches: list[tuple[Path, bytes, Record, bytes]] = []
    for path in iter_md_files(root, folders):
        header = storage.read_header(path)
        if not storage.header_matches(header, b"id:", {record_id}):
            continue
        data = path.read_bytes()
        record = parse_any_card(path, data)
        if record is not None and record["id"] == record_id:
            parsed_header, _ = split_frontmatter(data)
            matches.append((path, data, record, parsed_header))
    return matches


def locate_managed_card(root: Path, record_id: str) -> tuple[Path, bytes, Record, bytes]:
    matches: list[tuple[Path, bytes, Record, bytes]] = []
    for path in iter_md_files(root, MANAGED_FOLDERS):
        header = storage.read_header(path)
        if not storage.header_matches(header, b"id:", {record_id}):
            continue
        kind = header_kind(header)
        if kind not in MANAGED_KINDS:
            continue
        data = path.read_bytes()
        try:
            if kind == "key_result":
                record, parsed_header = parse_key_result(path, data)
            else:
                record, parsed_header = storage.parse_record(
                    path, data, kinds=MANAGED_KINDS, optional_scalars=ALL_TYPES[kind]
                )
        except storage.UnmanagedMarkdown:
            continue
        if record["id"] == record_id:
            # A matching revision alone does not establish that the JSON at
            # this path belongs to the card we are about to rename or remove.
            kind = record["type"]
            raw_state = state_store.read_bytes(root, kind, record_id)
            if raw_state is not None:
                state_store.parse_state(root, state_store.state_path(root, kind, record_id), raw_state,
                                        expected_kind=kind, expected_id=record_id)
            state_store.apply_revision(root, record, state_bytes=raw_state)
            matches.append((path, data, record, parsed_header))
    if len(matches) > 1:
        raise storage.ConflictError(storage.duplicate_message([p.relative_to(root) for p, _, _, _ in matches]))
    if not matches:
        other = locate_card_in_vault(root, record_id, folders=("Plans", "People"))
        if other:
            kind = other[0][2]["type"]
            raise ValueError(
                f"Операция не поддерживается для карточки типа «{kind}». "
                "Поддерживаются Directions/, Notes/, Projects/, Tasks/, Plans/, Plans/OKR/."
            )
        for r_path in iter_md_files(root, ("Reports",)):
            header = storage.read_header(r_path)
            if storage.header_matches(header, b"id:", {record_id}):
                scalars = raw_header_scalars(header)
                kind = scalars.get("type", "report")
                raise ValueError(
                    f"Операция не поддерживается для карточки типа «{kind}». "
                    "Поддерживаются Directions/, Notes/, Projects/, Tasks/, Plans/, Plans/OKR/."
                )
        raise FileNotFoundError(f"Запись не найдена: {record_id}")
    return matches[0]


def resolve_relative_link(root: Path, src_parent: Path, raw_url: str) -> tuple[str, SplitResult] | None:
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
    if not decoded or decoded.startswith("/") or "\\" in decoded or "\0" in decoded:
        return None
    src_rel = src_parent.relative_to(root).as_posix()
    joined = decoded if src_rel == "." else posixpath.join(src_rel, decoded)
    norm = posixpath.normpath(joined)
    if norm in (".", "..") or norm.startswith("../"):
        return None
    return norm, parsed


def points_to(root: Path, norm: str, target_rel: str, target_path: Path | None) -> bool:
    if norm == target_rel:
        return True
    if target_path is not None and target_path.exists():
        try:
            candidate = storage.inside_vault(root, norm)
            if candidate.exists() and not candidate.is_symlink() and os.path.samefile(candidate, target_path):
                return True
        except (OSError, ValueError):
            pass
    return False


class WikiTarget(NamedTuple):
    path: str
    local: bool
    has_suffix: bool
    tail: str

    def matches(self, root: Path, target_rel: str) -> bool:
        candidate = self.path if self.has_suffix else self.path + ".md"
        if candidate != target_rel:
            # A different spelling may name the same file on this volume.
            # Never conflate distinct files on a case-sensitive filesystem.
            if normalize("NFC", candidate).casefold() != normalize("NFC", target_rel).casefold():
                return False
            if not points_to(root, candidate, target_rel, root / target_rel):
                return False
        return self.has_suffix or _can_omit_md(root / candidate)


def _can_omit_md(path: Path) -> bool:
    # As in Navigation.candidates, an existing attachment wins over appending .md.
    stem = path.with_suffix("")
    return not (stem.name.lower().endswith(".md") or stem.is_symlink() or stem.is_file())


def _resolve_wiki(root: Path, src_parent: Path, wiki: str) -> WikiTarget | None:
    raw = wiki.lstrip()
    # A table cell may escape the alias separator. Preserve the entire suffix verbatim.
    path = re.split(r"\\?\||[#?]", raw, maxsplit=1)[0].rstrip()
    # Navigation resolves encoded separators before choosing a base directory.
    decoded = unquote(path)
    if "/" not in decoded or decoded.startswith("/"):
        return None
    local = decoded.startswith(("./", "../"))
    resolved = resolve_relative_link(root, src_parent if local else root, path)
    if resolved is None:
        return None
    norm = resolved[0]
    return WikiTarget(norm, local, norm.lower().endswith(".md"), raw[len(path):])


def match_wiki_target(root: Path, src_parent: Path, wiki: str, target_rel: str) -> WikiTarget | None:
    """Match only explicit vault paths or ./ and ../ paths. Never infer a card from its title."""
    target = _resolve_wiki(root, src_parent, wiki)
    return target if target and target.matches(root, target_rel) else None


def protected_body_lines(
    lines: list[str], *, skip_history: bool = True, fenced: set[int] | None = None
) -> set[int]:
    protected = fenced.copy() if fenced is not None else fenced_lines(lines, comments=False)[0]
    closer: str | None = None
    in_cycle_section = False
    blocks = SEALED_BLOCKS if skip_history else SEALED_BLOCKS[:-1]
    for index, line in enumerate(lines):
        if index in protected:
            continue
        stripped = line.rstrip("\r\n")
        if in_cycle_section:
            if stripped.startswith(("# ", "## ")):
                in_cycle_section = False
            else:
                protected.add(index)
                continue
        if stripped == "## Итог цикла":
            protected.add(index)
            in_cycle_section = True
            continue
        if closer is not None:
            protected.add(index)
            if stripped == closer:
                closer = None
            continue
        if stripped.startswith("<!-- brain-entry: ") and stripped.endswith(" -->"):
            protected.add(index)
            if index + 1 < len(lines) and lines[index + 1].strip():
                protected.add(index + 1)
                if (
                    index + 2 < len(lines)
                    and lines[index + 2].strip()
                    and not lines[index + 2].lstrip().startswith(("#", "<!--", "- "))
                ):
                    protected.add(index + 2)
            continue
        for start, end in blocks:
            if stripped.startswith(start) if start.endswith(" ") else stripped == start:
                protected.add(index)
                if stripped != end:
                    closer = end
                break
    return protected


def rewrite_links_in_text(
    data: bytes,
    root: Path,
    old_src_dir: Path,
    new_src_dir: Path,
    *,
    old_target_rel: str | None = None,
    old_target_path: Path | None = None,
    new_target_path: Path | None = None,
    rewrite_all_relative: bool = False,
    replacement_label: str | None = None,
) -> tuple[bytes, bool]:
    bom = data.startswith(storage.BOM_UTF8)
    raw_bytes = data[len(storage.BOM_UTF8):] if bom else data
    header_bytes, body_bytes = split_frontmatter(raw_bytes)
    header_text = header_bytes.decode("utf-8")
    body_lines = [line.decode("utf-8") for line in body_bytes.splitlines(keepends=True)]
    plain_body = [line.rstrip("\r\n") for line in body_lines]
    protected = protected_body_lines(plain_body, skip_history=True)
    changed = False

    def rewrite_line(content: str) -> str:
        def replace_match(match: re.Match[str]) -> str:
            nonlocal changed
            if match.group("ticks") is not None:
                return match.group(0)
            if match["wiki"]:
                wiki = _resolve_wiki(root, old_src_dir, match["wiki"])
                if wiki is None:
                    return match[0]
                if old_target_rel and new_target_path and wiki.matches(root, old_target_rel):
                    dest = new_target_path
                    if not wiki.has_suffix and _can_omit_md(dest):
                        dest = dest.with_suffix("")
                elif rewrite_all_relative and wiki.local:
                    dest = root / wiki.path
                else:
                    return match[0]
                updated = Path(os.path.relpath(dest, new_src_dir if wiki.local else root)).as_posix()
                if wiki.local and not updated.startswith("../"):
                    updated = "./" + updated
                updated = re.sub(r"[%#?|\[\]]", lambda part: quote(part[0]), updated)
                changed = True
                return f"[[{updated}{wiki.tail}]]"
            label_bracket = match.group("label")
            bracketed = match.group("bracketed")
            plain = match.group("plain")
            title_attr = match.group("title") or ""
            raw_url = (bracketed[1:-1] if bracketed else plain).strip()
            resolved = resolve_relative_link(root, old_src_dir, raw_url)
            if resolved is None:
                return match.group(0)
            norm, parsed = resolved
            if old_target_rel is not None and points_to(root, norm, old_target_rel, old_target_path):
                dest_path = new_target_path
                new_label = f"[{storage.markdown_label(replacement_label)}]" if replacement_label else label_bracket
            elif rewrite_all_relative:
                dest_path = root / norm
                new_label = label_bracket
            else:
                return match.group(0)
            if dest_path is None:
                return match.group(0)
            new_rel = Path(os.path.relpath(dest_path, start=new_src_dir)).as_posix()
            new_url = urlunsplit(("", "", quote(new_rel), parsed.query, parsed.fragment))
            rebuilt = f"{new_label}({new_url}{title_attr})"
            if rebuilt != match.group(0):
                changed = True
            return rebuilt

        return LINKS_WITH_WIKI.sub(replace_match, content)

    output = [header_text] if header_text else []
    for offset, raw_line in enumerate(body_lines):
        if offset in protected:
            output.append(raw_line)
            continue
        stripped = raw_line.rstrip("\r\n")
        ending = raw_line[len(stripped):]
        output.append(rewrite_line(stripped) + ending)
    if not changed:
        return data, False
    rebuilt = "".join(output).encode("utf-8")
    return (storage.BOM_UTF8 + rebuilt) if bom else rebuilt, True


def archive_target(root: Path, old_rel: str) -> Path:
    rel = Path(old_rel)
    base_dir = storage.inside_vault(root, Path("Archive") / rel.parent)
    candidate = base_dir / rel.name
    if not os.path.lexists(candidate):
        return candidate
    stem, suffix = rel.stem, rel.suffix
    for n in count(2):
        tag = f" ({n}){suffix}"
        max_stem = max(1, 240 - len(tag.encode("utf-8")))
        short_stem = stem.encode("utf-8")[:max_stem].decode("utf-8", errors="ignore")
        candidate = base_dir / f"{short_stem}{tag}"
        if not os.path.lexists(candidate):
            return candidate
    raise AssertionError("unreachable")

"""Safe lifecycle operations for managed vault cards and canonical people records."""

from __future__ import annotations

from contextlib import suppress
import hashlib
from itertools import count
import json
import os
from pathlib import Path
import posixpath
import re
import uuid
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from . import batch, cycles, entry_matcher, evidence, link_sections, okr, okr_progress, people, plan_scope, plan_transaction, plan_tree, planning, project_updates, state_store, storage, teams
from .gantt_group_cards import GROUP_FIELDS
from .markdown_sections import fenced_lines


_MANAGED_FOLDERS = (*storage.KINDS.values(), "Tasks")
_MANAGED_KINDS = {**storage.KINDS, "task": "Tasks"}
_ALL_CARD_FOLDERS = (*_MANAGED_FOLDERS, "Plans", "People")
_LINK_REWRITE_FOLDERS = (
    "Plans", "Tasks", "Projects", "Notes", "Directions", "People",
    "Settings/Intake", "Settings/Formats", "Settings/Owner.md", "Home.md",
)
_ALL_TYPES = {
    **dict.fromkeys(storage.KINDS, ()),
    "task": planning.TASK_SCALARS,
    "plan": (cycles.CYCLE_SEAL,),
    "objective": ("plan_id",),
    "key_result": okr._FIELDS,
    "gantt_group": GROUP_FIELDS,
    "person": (),
    "team": (),
}
_ID_MARKER = re.compile(
    r"<!-- (task|predecessor|member|person|team|owner|project|objective)-id: ([A-Za-z0-9._~%\-]+) -->"
)
_INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)")
_LINK_PATTERN = (
    r'''(?<!\\)(?P<label>\[(?:\\.|[^\[\]\\])*\])\(\s*(?:(?P<bracketed><[^<>\n]+>)|'''
    r'''(?P<plain>[^\s()]+|[^()\n]+?(?=\s+(?:"[^"\n]*"|'[^'\n]*')\s*\)|\s*\))))'''
    r'''(?P<title>\s+(?:"[^"\n]*"|'[^'\n]*'))?\s*\)'''
)
_INLINE_OR_LINK = re.compile(r"(?<!`)(?P<ticks>`+)(?!`).*?(?<!`)(?P=ticks)(?!`)|" + _LINK_PATTERN)
_SEALED_BLOCKS = (
    ("<!-- brain-cycle: ", "<!-- /brain-cycle -->"),
    ("<!-- brain-cycle-projects -->", "<!-- /brain-cycle-projects -->"),
    ("<!-- brain-cycle-okr -->", "<!-- /brain-cycle-okr -->"),
    ("<!-- brain-project-links -->", "<!-- /brain-project-entry -->"),
    ("<!-- brain-gantt-references -->", "<!-- /brain-gantt -->"),
    ("<!-- okr-criteria -->", "<!-- /okr-criteria -->"),
    ("<!-- people-history -->", "<!-- /people-history -->"),
)
_SOURCE_COMMENTS = {
    "<!-- okr-source: ": "single",
    "<!-- okr-criterion: ": "source_nested",
    "<!-- task-readiness: ": "source_nested",
    "<!-- brain-schedule: ": "sources_list",
    "<!-- brain-project-entry: ": "sources_list",
    "<!-- brain-gantt: ": "sources_list",
}


def _vault_root(root: Path) -> Path:
    resolved = Path(root).expanduser().resolve()
    if not resolved.is_dir():
        raise FileNotFoundError(f"Хранилище не найдено: {resolved}")
    return resolved


def _validate_single_line(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or value.splitlines() != [value] or "\0" in value:
        raise ValueError(f"Укажите корректный {label}.")
    return value


def _validate_bool(value: bool, label: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"Параметр {label} должен быть логическим значением.")
    return value


def _validate_revision(revision: str) -> str:
    return _validate_single_line(revision, "идентификатор ревизии")


def _validate_title(new_title: str) -> str:
    if not isinstance(new_title, str) or not new_title.strip() or new_title.splitlines() != [new_title] or "\0" in new_title:
        raise ValueError("Укажите непустое название записи в одну строку.")
    return new_title.strip()


def _iter_md_files(root: Path, folders) -> list[Path]:
    paths = []
    for folder in folders:
        start = storage._inside(root, folder)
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


def _split_frontmatter(data: bytes) -> tuple[bytes, bytes]:
    lines = data.splitlines(keepends=True)
    if not lines or not storage.frontmatter_start(lines[0]):
        return b"", data
    end = next((i for i in range(1, len(lines)) if lines[i].rstrip(b"\r\n") in (b"---", b"...")), None)
    if end is None:
        return b"", data
    return b"".join(lines[:end + 1]), b"".join(lines[end + 1:])


def _header_kind(header: bytes) -> str | None:
    if not header:
        return None
    for line in header.splitlines():
        if line.startswith(b"type:"):
            try:
                value = storage._scalar(line[5:].decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            if value in _ALL_TYPES:
                return value
    return None


def _parse_any_card(path: Path, data: bytes) -> dict | None:
    header, _ = _split_frontmatter(data)
    kind = _header_kind(header)
    if kind is None:
        return None
    try:
        record, _ = storage._parse_record(path, data, kinds=(kind,), optional_scalars=_ALL_TYPES[kind])
        return record
    except (ValueError, UnicodeDecodeError):
        return None


def _extract_heading(text: str) -> str | None:
    lines = text.splitlines()
    fenced, _ = fenced_lines(lines, comments=False)
    for index, line in enumerate(lines):
        if index in fenced:
            continue
        match = re.match(r"^\s*#\s+(.+?)\s*$", line)
        if match:
            return match[1]
    return None


def _raw_header_scalars(header: bytes) -> dict[str, str]:
    values = {}
    for line in header.splitlines()[1:-1]:
        key, sep, raw = line.partition(b":")
        if not sep:
            continue
        name = key.decode("utf-8", errors="replace").strip()
        if name in ("id", "type", "title", "direction", "project", "objective_id", "plan_id", "group_key"):
            with suppress(ValueError, UnicodeDecodeError):
                values[name] = storage._scalar(raw.decode("utf-8"))
    return values


def _locate_card_in_vault(root: Path, record_id: str, *, folders=_ALL_CARD_FOLDERS) -> list[tuple[Path, bytes, dict, bytes]]:
    matches = []
    for path in _iter_md_files(root, folders):
        header = storage.read_header(path)
        if not storage._header_matches(header, b"id:", {record_id}):
            continue
        data = path.read_bytes()
        record = _parse_any_card(path, data)
        if record is not None and record["id"] == record_id:
            parsed_header, _ = _split_frontmatter(data)
            matches.append((path, data, record, parsed_header))
    return matches


def _locate_managed_card(root: Path, record_id: str) -> tuple[Path, bytes, dict, bytes]:
    matches = []
    for path in _iter_md_files(root, _MANAGED_FOLDERS):
        header = storage.read_header(path)
        if not storage._header_matches(header, b"id:", {record_id}):
            continue
        kind = _header_kind(header)
        if kind not in _MANAGED_KINDS:
            continue
        data = path.read_bytes()
        optional = planning.TASK_SCALARS if kind == "task" else ()
        try:
            record, parsed_header = storage._parse_record(path, data, kinds=_MANAGED_KINDS, optional_scalars=optional)
        except storage.UnmanagedMarkdown:
            continue
        if record["id"] == record_id:
            state_store.apply_revision(root, record)
            matches.append((path, data, record, parsed_header))
    if len(matches) > 1:
        raise storage.ConflictError(storage.duplicate_message([p.relative_to(root) for p, _, _, _ in matches]))
    if not matches:
        other = _locate_card_in_vault(root, record_id, folders=("Plans", "People"))
        if other:
            kind = other[0][2]["type"]
            raise ValueError(
                f"Операция не поддерживается для карточки типа «{kind}». "
                "Поддерживаются Directions/, Notes/, Projects/, Tasks/."
            )
        for r_path in _iter_md_files(root, ("Reports",)):
            header = storage.read_header(r_path)
            if storage._header_matches(header, b"id:", {record_id}):
                scalars = _raw_header_scalars(header)
                kind = scalars.get("type", "report")
                raise ValueError(
                    f"Операция не поддерживается для карточки типа «{kind}». "
                    "Поддерживаются Directions/, Notes/, Projects/, Tasks/."
                )
        raise FileNotFoundError(f"Запись не найдена: {record_id}")
    return matches[0]


def _resolve_relative_link(root: Path, src_parent: Path, raw_url: str) -> tuple[str, object] | None:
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
    src_rel = src_parent.relative_to(root).as_posix()
    joined = decoded if src_rel == "." else posixpath.join(src_rel, decoded)
    norm = posixpath.normpath(joined)
    if norm in (".", "..") or norm.startswith("../"):
        return None
    return norm, parsed


def _points_to(root: Path, norm: str, target_rel: str, target_path: Path | None) -> bool:
    if norm == target_rel:
        return True
    if target_path is not None and target_path.exists():
        try:
            candidate = storage._inside(root, norm)
            if candidate.exists() and not candidate.is_symlink() and os.path.samefile(candidate, target_path):
                return True
        except (OSError, ValueError):
            pass
    return False


def _protected_body_lines(lines: list[str], *, skip_history: bool = True) -> set[int]:
    protected, _ = fenced_lines(lines, comments=False)
    closer = None
    in_cycle_section = False
    blocks = _SEALED_BLOCKS if skip_history else _SEALED_BLOCKS[:-1]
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
                if (index + 2 < len(lines) and lines[index + 2].strip()
                        and not lines[index + 2].lstrip().startswith(("#", "<!--", "- "))):
                    protected.add(index + 2)
            continue
        for start, end in blocks:
            if stripped.startswith(start) if start.endswith(" ") else stripped == start:
                protected.add(index)
                if stripped != end:
                    closer = end
                break
    return protected


def _rewrite_links_in_text(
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
    header_bytes, body_bytes = _split_frontmatter(raw_bytes)
    header_text = header_bytes.decode("utf-8")
    body_lines = [line.decode("utf-8") for line in body_bytes.splitlines(keepends=True)]
    plain_body = [line.rstrip("\r\n") for line in body_lines]
    protected = _protected_body_lines(plain_body, skip_history=True)
    changed = False

    def rewrite_line(content: str) -> str:
        nonlocal changed

        def replace_match(match: re.Match[str]) -> str:
            nonlocal changed
            if match.group("ticks") is not None:
                return match.group(0)
            label_bracket = match.group("label")
            bracketed = match.group("bracketed")
            plain = match.group("plain")
            title_attr = match.group("title") or ""
            raw_url = (bracketed[1:-1] if bracketed else plain).strip()
            resolved = _resolve_relative_link(root, old_src_dir, raw_url)
            if resolved is None:
                return match.group(0)
            norm, parsed = resolved
            if old_target_rel is not None and _points_to(root, norm, old_target_rel, old_target_path):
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

        return _INLINE_OR_LINK.sub(replace_match, content)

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


def _move_file(old_path: Path, old_bytes: bytes, new_path: Path, new_bytes: bytes) -> None:
    if old_path == new_path:
        storage.replace_bytes(old_path, old_bytes, new_bytes)
        return
    if os.path.lexists(new_path):
        if (not new_path.is_symlink() and not old_path.is_symlink()
                and new_path.exists() and os.path.samefile(old_path, new_path)):
            storage.replace_bytes(old_path, old_bytes, new_bytes)
            os.replace(old_path, new_path)
            return
        raise storage.ConflictError(f"Целевой файл уже существует: {new_path.name}")
    if old_path.is_symlink() or not old_path.is_file() or old_path.read_bytes() != old_bytes:
        raise storage.ConflictError(f"Файл изменился. Перечитайте запись: {old_path}")
    new_path.parent.mkdir(parents=True, exist_ok=True)
    with storage._staged(new_path, new_bytes) as staged:
        storage._link_exclusive(staged, new_path)
    if old_path.is_symlink() or not old_path.is_file() or old_path.read_bytes() != old_bytes:
        with suppress(OSError):
            new_path.unlink()
        raise storage.ConflictError(f"Файл изменился во время переноса: {old_path}")
    old_path.unlink()


def _archive_target(root: Path, old_rel: str) -> Path:
    rel = Path(old_rel)
    base_dir = storage._inside(root, Path("Archive") / rel.parent)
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


def _safe_id_suffix(record_id: str) -> str:
    if re.fullmatch(r"[\w.\-]+", record_id) and not record_id.startswith("."):
        return record_id
    return storage._filename(record_id)


def _rename_target(old_path: Path, new_title: str, record_id: str) -> Path:
    stem = storage._filename(new_title)
    candidate = old_path.parent / f"{stem}.md"
    if candidate == old_path:
        return candidate
    if os.path.lexists(candidate):
        if not candidate.is_symlink() and candidate.exists() and os.path.samefile(old_path, candidate):
            return candidate
        safe_id = _safe_id_suffix(record_id)
        candidate = old_path.parent / f"{stem} ({safe_id}).md"
        if candidate == old_path:
            return candidate
        if os.path.lexists(candidate):
            if not candidate.is_symlink() and candidate.exists() and os.path.samefile(old_path, candidate):
                return candidate
            for n in count(2):
                candidate = old_path.parent / f"{stem} ({safe_id}-{n}).md"
                if not os.path.lexists(candidate):
                    return candidate
    return candidate


def _comment_json_payload(line: str, prefix: str) -> dict | None:
    if not line.endswith(" -->"):
        return None
    idx = line.rfind(prefix)
    if idx < 0:
        return None
    try:
        parsed = json.loads(line[idx + len(prefix):-4])
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _source_comment_matches(line: str, record_id: str) -> bool:
    for prefix, mode in _SOURCE_COMMENTS.items():
        if prefix not in line:
            continue
        payload = _comment_json_payload(line, prefix)
        if payload is None:
            continue
        if mode == "single" and payload.get("id") == record_id:
            return True
        if mode == "source_nested" and isinstance(payload.get("source"), dict) and payload["source"].get("id") == record_id:
            return True
        if mode == "sources_list" and any(isinstance(s, dict) and s.get("id") == record_id for s in payload.get("sources") or ()):
            return True
    return False


def _scan_file_references(
    root: Path,
    src_path: Path,
    record_id: str,
    target_rel: str | None,
    target_path: Path | None,
    *,
    is_owner_profile: bool = False,
) -> dict | None:
    raw = src_path.read_bytes()
    text = raw.removeprefix(storage.BOM_UTF8).decode("utf-8", errors="replace")
    header_bytes, body_bytes = _split_frontmatter(raw)
    body_text = body_bytes.decode("utf-8", errors="replace") if header_bytes else text
    record = None if is_owner_profile else _parse_any_card(src_path, raw)
    reasons: list[str] = []

    if is_owner_profile:
        card_id = None
        card_type = "owner_profile"
        card_title = _extract_heading(text) or "Профиль владельца"
        header_fields = {}
    elif record is not None:
        card_id = record["id"]
        card_type = record["type"]
        card_title = record["title"]
        header_fields = record
    else:
        header_fields = _raw_header_scalars(header_bytes) if header_bytes else {}
        card_id = header_fields.get("id")
        card_type = header_fields.get("type") or "markdown"
        card_title = header_fields.get("title") or _extract_heading(text) or src_path.stem

    for field in ("direction", "project", "objective_id", "plan_id"):
        if header_fields.get(field) == record_id:
            reasons.append(f"YAML {field}")
    if header_fields.get("group_key") in (f"project/{record_id}", f"direction/{record_id}"):
        reasons.append("YAML group_key")

    lines = body_text.splitlines()
    fenced, _ = fenced_lines(lines, comments=False)
    in_history = False
    for index, line in enumerate(lines):
        if index in fenced:
            continue
        stripped = line.rstrip("\r\n")
        if stripped == "<!-- people-history -->":
            in_history = True
            continue
        if in_history:
            if stripped == "<!-- /people-history -->":
                in_history = False
            continue

        clean = _INLINE_CODE.sub("", line)
        for marker_match in _ID_MARKER.finditer(clean):
            with suppress(ValueError, UnicodeDecodeError):
                if unquote(marker_match[2], errors="strict") == record_id:
                    reasons.append(f"marker {marker_match[1]}-id")

        if people._FACT in line:
            fact_meta = _comment_json_payload(line, people._FACT)
            if fact_meta and fact_meta.get("direction") == record_id:
                reasons.append("fact direction")

        if " <!-- okr-edge-weight: " in line:
            weight_meta = _comment_json_payload(line, " <!-- okr-edge-weight: ")
            if weight_meta and weight_meta.get("id") == record_id:
                reasons.append("marker okr-edge-weight")

        if cycles._ROW in line:
            row_meta = _comment_json_payload(line, cycles._ROW)
            if row_meta and row_meta.get("id") == record_id:
                reasons.append("closed plan snapshot")

        if _source_comment_matches(line, record_id):
            reasons.append("source citation")

        if target_path is not None and target_rel is not None:
            for link_match in _INLINE_OR_LINK.finditer(line):
                if link_match.group("ticks") is not None:
                    continue
                bracketed = link_match.group("bracketed")
                plain = link_match.group("plain")
                raw_url = (bracketed[1:-1] if bracketed else plain).strip()
                resolved = _resolve_relative_link(root, src_path.parent, raw_url)
                if resolved and _points_to(root, resolved[0], target_rel, target_path):
                    reasons.append("markdown link")

    if record is not None and record["type"] == "plan":
        try:
            parents = plan_tree.parent_links(record["body"], root=root, plan_id=record["id"])
            matched_parent = record_id in parents or record_id in parents.values()
        except ValueError:
            matched_parent = None
        if matched_parent is True:
            reasons.append("marker brain-plan-parent")
        elif matched_parent is None and plan_tree._PARENT in body_text:
            for index, line in enumerate(lines):
                if index not in fenced and plan_tree._PARENT in line:
                    meta = _comment_json_payload(line, plan_tree._PARENT)
                    if meta and (meta.get("child") == record_id or meta.get("parent") == record_id):
                        reasons.append("marker brain-plan-parent")
                        break
    elif plan_tree._PARENT in body_text:
        for index, line in enumerate(lines):
            if index not in fenced and plan_tree._PARENT in line:
                meta = _comment_json_payload(line, plan_tree._PARENT)
                if meta and (meta.get("child") == record_id or meta.get("parent") == record_id):
                    reasons.append("marker brain-plan-parent")
                    break

    if record is not None and record["type"] == "plan":
        try:
            decisions = plan_scope._last_decisions(record, root=root)
            matched_scope = any(d["id"] == record_id and d["reason"] is not None for d in decisions.values())
        except storage.ConflictError:
            matched_scope = None
        if matched_scope is True:
            reasons.append("marker plan-scope")
        elif matched_scope is None and plan_scope._MARKER in body_text:
            for index, line in enumerate(lines):
                if index not in fenced and plan_scope._MARKER in line:
                    meta = _comment_json_payload(line, plan_scope._MARKER)
                    if meta and meta.get("id") == record_id and meta.get("reason") is not None:
                        reasons.append("marker plan-scope")
                        break
    elif plan_scope._MARKER in body_text:
        for index, line in enumerate(lines):
            if index not in fenced and plan_scope._MARKER in line:
                meta = _comment_json_payload(line, plan_scope._MARKER)
                if meta and meta.get("id") == record_id and meta.get("reason") is not None:
                    reasons.append("marker plan-scope")
                    break

    if record is not None and record["type"] == "key_result":
        present, raw_weights = state_store.get_domain(root, "key_result", record["id"], "weights")
        if present and isinstance(raw_weights, dict):
            if any(isinstance(raw_weights.get(k), dict) and record_id in raw_weights[k] for k in ("objective", "task")):
                reasons.append("marker okr-edge-weight")

    if record is not None and record["type"] in state_store.BUCKETS:
        state_data = None
        with suppress(storage.ConflictError, ValueError, OSError):
            state_data = state_store.read_state(root, record["type"], record["id"])
        if isinstance(state_data, dict):
            for single_domain in ("readiness", "measurements", "criteriaEvents"):
                rows = state_data.get(single_domain)
                if isinstance(rows, list):
                    for row in rows:
                        src = row.get("source") if isinstance(row, dict) else None
                        if isinstance(src, dict) and src.get("id") == record_id:
                            reasons.append("source citation")
                            break
            for list_domain, keys in (("ganttHistory", ("sources", "beforeSources")), ("scheduleHistory", ("sources",))):
                entries = state_data.get(list_domain)
                if isinstance(entries, list):
                    found_hist = False
                    for entry in entries:
                        if not isinstance(entry, dict):
                            continue
                        for key in keys:
                            refs = entry.get(key)
                            if isinstance(refs, list) and any(isinstance(s, dict) and s.get("id") == record_id for s in refs):
                                reasons.append("source citation")
                                found_hist = True
                                break
                        if found_hist:
                            break
            brief_entries = state_data.get("briefHistory")
            if isinstance(brief_entries, list):
                for entry in brief_entries:
                    prev = entry.get("before") if isinstance(entry, dict) else None
                    refs = prev.get("sources") if isinstance(prev, dict) else None
                    if isinstance(refs, list) and any(isinstance(s, dict) and s.get("id") == record_id for s in refs):
                        reasons.append("source citation")
                        break
            compact_entries = state_data.get("entries")
            if isinstance(compact_entries, dict):
                for entry in compact_entries.values():
                    refs = entry.get("sources") if isinstance(entry, dict) else None
                    if isinstance(refs, list) and any(isinstance(s, dict) and s.get("id") == record_id for s in refs):
                        reasons.append("source citation")
                        break
            res_entry = state_data.get("resolution")
            if isinstance(res_entry, dict):
                res_src = res_entry.get("source")
                if isinstance(res_src, dict) and res_src.get("id") == record_id:
                    reasons.append("source citation")
            for rel_domain in ("members", "contextProjects", "includedProjects", "predecessors"):
                rel_items = state_data.get(rel_domain)
                if isinstance(rel_items, list) and any(isinstance(it, dict) and it.get("id") == record_id for it in rel_items):
                    reasons.append(f"state {rel_domain}")
    if is_owner_profile:
        owner_state = None
        with suppress(storage.ConflictError, ValueError, OSError):
            owner_state = state_store.read_state(root, "owner", "profile")
        if isinstance(owner_state, dict):
            for key in ("owner", "team"):
                entry = owner_state.get(key)
                if isinstance(entry, dict) and entry.get("id") == record_id:
                    reasons.append(f"state {key}")

    if not reasons:
        return None
    return {
        "path": src_path.relative_to(root).as_posix(),
        "id": card_id,
        "type": card_type,
        "title": card_title,
        "reason": "; ".join(dict.fromkeys(reasons)),
    }


def find_references(root: Path, record_id: str) -> list[dict]:
    """Scan managed vault folders and Settings/Owner.md for incoming references to record_id."""
    root = _vault_root(root)
    record_id = _validate_single_line(record_id, "ID записи")
    with storage._vault_lock(root, write=False):
        targets = _locate_card_in_vault(root, record_id)
        if len(targets) > 1:
            raise storage.ConflictError(storage.duplicate_message([p.relative_to(root) for p, _, _, _ in targets]))
        target_path = targets[0][0] if targets else None
        target_rel = target_path.relative_to(root).as_posix() if target_path is not None else None

        references = []
        for src_path in _iter_md_files(root, _ALL_CARD_FOLDERS):
            if target_path is not None and (src_path == target_path or os.path.samefile(src_path, target_path)):
                continue
            item = _scan_file_references(root, src_path, record_id, target_rel, target_path)
            if item is not None:
                references.append(item)

        owner_path = storage._inside(root, teams._PROFILE)
        if owner_path.is_file():
            item = _scan_file_references(
                root, owner_path, record_id, target_rel, target_path, is_owner_profile=True
            )
            if item is not None:
                references.append(item)

    references.sort(key=lambda entry: (entry["path"], entry["id"] or ""))
    return references


def archive_record(
    root: Path,
    record_id: str,
    revision: str,
    *,
    force: bool = False,
    dry_run: bool = False,
) -> dict:
    """Safely archive a managed card in Directions/, Notes/, Projects/, or Tasks/ to Archive/."""
    root = _vault_root(root)
    record_id = _validate_single_line(record_id, "ID записи")
    revision = _validate_revision(revision)
    _validate_bool(force, "force")
    _validate_bool(dry_run, "dry_run")

    lock = storage._vault_lock(root, write=False) if dry_run else storage._write_lock(root)
    with lock:
        old_path, old_bytes, record, _ = _locate_managed_card(root, record_id)
        if record["revision"] != revision:
            raise storage.ConflictError(f"Файл изменился. Перечитайте запись: {old_path}")
        old_rel = old_path.relative_to(root).as_posix()
        references = find_references(root, record_id)
        if references and not force and not dry_run:
            raise storage.ConflictError(
                f"Невозможно архивировать запись: найдены входящие ссылки ({len(references)}). "
                "Используйте force=True для принудительного архивирования."
            )
        target_path = _archive_target(root, old_rel)
        target_rel = target_path.relative_to(root).as_posix()
        result = {
            "action": "archive",
            "dryRun": dry_run,
            "id": record_id,
            "from": old_rel,
            "to": target_rel,
            "references": references,
        }
        if dry_run:
            result["blocked"] = bool(references and not force)
            return result
        updated_bytes, _ = _rewrite_links_in_text(
            old_bytes,
            root,
            old_path.parent,
            target_path.parent,
            old_target_rel=old_rel,
            old_target_path=old_path,
            new_target_path=target_path,
            rewrite_all_relative=True,
        )
        _move_file(old_path, old_bytes, target_path, updated_bytes)
        if record["type"] in state_store.BUCKETS:
            archived_state = state_store.archive_state(root, record["type"], record_id)
            if archived_state is not None:
                result["archivedState"] = archived_state.relative_to(root).as_posix()
        return result


def delete_record(
    root: Path,
    record_id: str,
    revision: str,
    *,
    force: bool = False,
    dry_run: bool = False,
) -> dict:
    """Safely delete a managed card in Directions/, Notes/, Projects/, or Tasks/."""
    root = _vault_root(root)
    record_id = _validate_single_line(record_id, "ID записи")
    revision = _validate_revision(revision)
    _validate_bool(force, "force")
    _validate_bool(dry_run, "dry_run")

    lock = storage._vault_lock(root, write=False) if dry_run else storage._write_lock(root)
    with lock:
        old_path, old_bytes, record, _ = _locate_managed_card(root, record_id)
        if record["revision"] != revision:
            raise storage.ConflictError(f"Файл изменился. Перечитайте запись: {old_path}")
        old_rel = old_path.relative_to(root).as_posix()
        references = find_references(root, record_id)
        if references and not force and not dry_run:
            raise storage.ConflictError(
                f"Невозможно удалить запись: найдены входящие ссылки ({len(references)}). "
                "Используйте force=True для принудительного удаления."
            )
        result = {
            "action": "delete",
            "dryRun": dry_run,
            "id": record_id,
            "path": old_rel,
            "references": references,
        }
        if dry_run:
            result["blocked"] = bool(references and not force)
            return result
        if old_path.is_symlink() or not old_path.is_file() or old_path.read_bytes() != old_bytes:
            raise storage.ConflictError(f"Файл изменился перед удалением: {old_path}")
        old_path.unlink()
        if record["type"] in state_store.BUCKETS:
            state_store.delete_state(root, record["type"], record_id)
        return result


def rename_record(
    root: Path,
    record_id: str,
    revision: str,
    new_title: str,
    *,
    dry_run: bool = False,
) -> dict:
    """Rename a managed card in Directions/, Notes/, Projects/, or Tasks/ and update incoming Markdown links."""
    root = _vault_root(root)
    record_id = _validate_single_line(record_id, "ID записи")
    revision = _validate_revision(revision)
    new_title = _validate_title(new_title)
    _validate_bool(dry_run, "dry_run")

    lock = storage._vault_lock(root, write=False) if dry_run else storage._write_lock(root)
    with lock:
        old_path, old_bytes, record, header = _locate_managed_card(root, record_id)
        if record["revision"] != revision:
            raise storage.ConflictError(f"Файл изменился. Перечитайте запись: {old_path}")
        old_rel = old_path.relative_to(root).as_posix()
        new_path = _rename_target(old_path, new_title, record_id)
        new_rel = new_path.relative_to(root).as_posix()

        metadata = {"title": new_title} if new_title != record["title"] else {}
        new_header = storage._patch_header(header, record, metadata)
        _, body_bytes = _split_frontmatter(old_bytes)
        if body_bytes and not new_header.endswith((b"\r", b"\n")):
            new_header += storage.header_newline(new_header).encode("ascii")
        new_bytes = new_header + body_bytes

        if old_rel != new_rel:
            new_bytes, _ = _rewrite_links_in_text(
                new_bytes,
                root,
                old_path.parent,
                new_path.parent,
                old_target_rel=old_rel,
                old_target_path=old_path,
                new_target_path=new_path,
            )

        optional = planning.TASK_SCALARS if record["type"] == "task" else ()
        storage._parse_record(new_path, new_bytes, kinds=_MANAGED_KINDS, optional_scalars=optional)
        new_rev = state_store.effective_revision(
            root, record["type"], record_id, hashlib.sha256(new_bytes).hexdigest()
        )

        pending_link_updates: list[tuple[Path, bytes, bytes]] = []
        updated_links: list[str] = []
        rewritten_cards_by_id: dict[str, tuple[Path, bytes]] = {}
        if old_rel != new_rel:
            for ref_path in _iter_md_files(root, _LINK_REWRITE_FOLDERS):
                if ref_path == old_path or (old_path.exists() and os.path.samefile(ref_path, old_path)):
                    continue
                ref_before = ref_path.read_bytes()
                try:
                    ref_after, changed = _rewrite_links_in_text(
                        ref_before,
                        root,
                        ref_path.parent,
                        ref_path.parent,
                        old_target_rel=old_rel,
                        old_target_path=old_path,
                        new_target_path=new_path,
                    )
                except UnicodeDecodeError:
                    continue
                if changed:
                    pending_link_updates.append((ref_path, ref_before, ref_after))
                    updated_links.append(ref_path.relative_to(root).as_posix())
                    try:
                        ref_id = link_sections.read_card_id(
                            root, ref_path.relative_to(root).as_posix(),
                            ("direction", "project", "task", "plan", "objective", "key_result", "gantt_group", "person"),
                        )
                        if ref_id:
                            rewritten_cards_by_id[ref_id] = (ref_path, ref_after)
                    except ValueError:
                        pass
            for s_kind, s_path in state_store.iter_state_files(root):
                try:
                    s_before = s_path.read_bytes()
                    s_data = state_store.parse_state(root, s_path, s_before, expected_kind=s_kind)
                except (OSError, storage.ConflictError):
                    continue
                s_changed = False
                for single_domain in ("readiness", "measurements", "criteriaEvents"):
                    rows = s_data.get(single_domain)
                    if isinstance(rows, list):
                        for row in rows:
                            src = row.get("source") if isinstance(row, dict) else None
                            if isinstance(src, dict) and src.get("path") == old_rel:
                                src["path"] = new_rel
                                s_changed = True
                for list_domain, keys in (("ganttHistory", ("sources", "beforeSources")), ("scheduleHistory", ("sources",))):
                    entries = s_data.get(list_domain)
                    if isinstance(entries, list):
                        for entry in entries:
                            if not isinstance(entry, dict):
                                continue
                            for key in keys:
                                refs = entry.get(key)
                                if isinstance(refs, list):
                                    for src in refs:
                                        if isinstance(src, dict) and src.get("path") == old_rel:
                                            src["path"] = new_rel
                                            s_changed = True
                brief_entries = s_data.get("briefHistory")
                if isinstance(brief_entries, list):
                    for entry in brief_entries:
                        prev = entry.get("before") if isinstance(entry, dict) else None
                        refs = prev.get("sources") if isinstance(prev, dict) else None
                        if isinstance(refs, list):
                            for src in refs:
                                if isinstance(src, dict) and src.get("path") == old_rel:
                                    src["path"] = new_rel
                                    s_changed = True
                for entry_map_key, legacy_marker in (("entries", b"<!-- brain-entry:"), ("ganttEntries", b"<!-- brain-gantt:")):
                    compact_entries = s_data.get(entry_map_key)
                    if not isinstance(compact_entries, dict):
                        continue
                    owner_card_info = rewritten_cards_by_id.get(s_data.get("id"))
                    owner_is_clean = False
                    owner_dir = None
                    if owner_card_info is not None:
                        owner_dir = owner_card_info[0].parent
                        owner_is_clean = legacy_marker not in owner_card_info[1]
                    for entry in compact_entries.values():
                        if not isinstance(entry, dict):
                            continue
                        refs = entry.get("sources")
                        if isinstance(refs, list):
                            for src in refs:
                                if isinstance(src, dict) and src.get("path") == old_rel:
                                    src["path"] = new_rel
                                    s_changed = True
                        f_links = entry.get("footerLinks")
                        if isinstance(f_links, list) and old_rel in f_links:
                            entry["footerLinks"] = sorted(new_rel if x == old_rel else x for x in f_links)
                            s_changed = True
                        if owner_is_clean and owner_dir is not None and isinstance(entry.get("footer"), str) and entry["footer"]:
                            rewritten_f, f_changed = _rewrite_links_in_text(
                                entry["footer"].encode("utf-8"),
                                root,
                                owner_dir,
                                owner_dir,
                                old_target_rel=old_rel,
                                old_target_path=old_path,
                                new_target_path=new_path,
                            )
                            if f_changed:
                                new_footer = rewritten_f.decode("utf-8")
                                entry["footer"] = new_footer
                                base_dir = owner_dir.relative_to(root).as_posix()
                                entry["footerLinks"] = entry_matcher.extract_footer_links(
                                    new_footer, base_dir="" if base_dir == "." else base_dir
                                )
                                snap = entry.get("textSnapshot")
                                if isinstance(snap, str):
                                    entry["digest"] = hashlib.sha256(f"{snap}\0{new_footer}".encode("utf-8")).hexdigest()
                                    entry["textDigest"] = entry_matcher.text_digest(snap, new_footer)
                                if "footerDigest" in entry:
                                    entry["footerDigest"] = hashlib.sha256(new_footer.encode("utf-8")).hexdigest()
                                s_changed = True
                person_facts = s_data.get("facts")
                if isinstance(person_facts, dict):
                    for fact_meta in person_facts.values():
                        if not isinstance(fact_meta, dict):
                            continue
                        if fact_meta.get("sourcePath") == old_rel:
                            fact_meta["sourcePath"] = new_rel
                            s_changed = True
                        f_links = fact_meta.get("footerLinks")
                        if isinstance(f_links, list) and old_rel in f_links:
                            fact_meta["footerLinks"] = sorted(new_rel if x == old_rel else x for x in f_links)
                            s_changed = True
                res_entry = s_data.get("resolution")
                if isinstance(res_entry, dict):
                    res_src = res_entry.get("source")
                    if isinstance(res_src, dict) and res_src.get("path") == old_rel:
                        res_src["path"] = new_rel
                        s_changed = True
                for rel_domain in ("members", "contextProjects", "includedProjects", "predecessors"):
                    rel_items = s_data.get(rel_domain)
                    if isinstance(rel_items, list):
                        for item in rel_items:
                            if isinstance(item, dict) and item.get("path") == old_rel:
                                item["path"] = new_rel
                                s_changed = True
                for single_rel in ("owner", "team"):
                    rel_obj = s_data.get(single_rel)
                    if isinstance(rel_obj, dict) and rel_obj.get("path") == old_rel:
                        rel_obj["path"] = new_rel
                        s_changed = True
                if s_changed:
                    s_after = state_store.serialize(s_kind, s_data["id"], s_data)
                    pending_link_updates.append((s_path, s_before, s_after))
                    updated_links.append(s_path.relative_to(root).as_posix())

        result = {
            "action": "rename",
            "dryRun": dry_run,
            "id": record_id,
            "title": new_title,
            "from": old_rel,
            "to": new_rel,
            "updatedLinks": updated_links,
            "revision": new_rev,
        }
        if dry_run:
            return result

        case_only = False
        if old_path == new_path:
            tx_ops = [(old_path, old_bytes, new_bytes), *pending_link_updates]
        elif os.path.lexists(new_path):
            if (not new_path.is_symlink() and not old_path.is_symlink()
                    and new_path.exists() and os.path.samefile(old_path, new_path)):
                case_only = True
                tx_ops = [(old_path, old_bytes, new_bytes), *pending_link_updates]
            else:
                raise storage.ConflictError(f"Целевой файл уже существует: {new_path.name}")
        else:
            tx_ops = [(new_path, None, new_bytes), *pending_link_updates, (old_path, old_bytes, None)]
        if len(tx_ops) > 1:
            plan_transaction.publish(root, tx_ops)
        else:
            storage.replace_bytes(*tx_ops[0])
        if case_only:
            os.replace(old_path, new_path)
        return result


def _fact_versions(record: dict) -> dict[str, list[dict]]:
    versions: dict[str, list[dict]] = {}
    lines = record["body"].splitlines()
    for i, line in enumerate(lines):
        if line.startswith(people._VERSION):
            meta = people._markup(line, people._VERSION)
            versions.setdefault(meta["id"], []).append({
                "action": meta["action"],
                "text": lines[i + 1][2:],
            })
    return versions


def _direction_label_and_link(root: Path, direction_id: str, base_dir: Path, merge_record: dict, fact: dict) -> tuple[str, str | None]:
    try:
        direction_path = storage.find_record(root, direction_id)
        direction_record = storage.read_record(direction_path)
        if direction_record["type"] == "direction":
            rel_link = quote(os.path.relpath(direction_path, base_dir).replace(os.sep, "/"))
            return direction_record["title"], rel_link
    except (FileNotFoundError, ValueError):
        pass
    lines = merge_record["body"].splitlines()
    heading_idx = fact["cardLine"] - merge_record["body_start"] - 1
    if heading_idx >= 0 and lines[heading_idx].startswith("### "):
        parts = lines[heading_idx].split(" · ")
        if len(parts) >= 3:
            return " · ".join(parts[1:-1]), None
    return direction_id, None


def _replace_marker_and_link_on_line(
    line: str,
    root: Path,
    src_dir: Path,
    entity: str,
    old_id: str,
    new_id: str,
    old_rel: str,
    old_path: Path,
    new_path: Path,
    new_label: str,
) -> str:
    marker = teams._link_marker(line, entity)
    if marker is None:
        return line
    before = line[:marker.start()]
    after = line[marker.end():]
    rewritten_bytes, _ = _rewrite_links_in_text(
        before.encode("utf-8"),
        root,
        src_dir,
        src_dir,
        old_target_rel=old_rel,
        old_target_path=old_path,
        new_target_path=new_path,
        replacement_label=new_label,
    )
    new_before = rewritten_bytes.decode("utf-8")
    return new_before + storage.id_marker(entity, new_id) + after


def _rewrite_receipt_for_merge(
    receipt_before: bytes,
    root: Path,
    receipt_path: Path,
    keep_id: str,
    merge_id: str,
    keep_rel: str,
    merge_rel: str,
    merge_path: Path,
    keep_path: Path,
    fact_id_map: dict[str, str],
) -> tuple[bytes, bool]:
    text = receipt_before.removeprefix(storage.BOM_UTF8).decode("utf-8")
    bom = receipt_before.startswith(storage.BOM_UTF8)
    lines = text.splitlines(keepends=True)
    old_person_marker = storage.id_marker("person", merge_id)
    new_person_marker = storage.id_marker("person", keep_id)
    fact_marker_map = {
        storage.id_marker("fact", old_fid): storage.id_marker("fact", new_fid)
        for old_fid, new_fid in fact_id_map.items()
    }
    seen_person = False
    seen_facts = set()
    changed = False
    output = []

    for raw_line in lines:
        stripped = raw_line.rstrip("\r\n")
        ending = raw_line[len(stripped):]

        if stripped == new_person_marker:
            if seen_person:
                changed = True
                continue
            seen_person = True
            output.append(raw_line)
            continue

        if stripped == old_person_marker:
            changed = True
            if seen_person:
                continue
            seen_person = True
            output.append(new_person_marker + ending)
            continue

        if stripped in fact_marker_map:
            new_marker = fact_marker_map[stripped]
            changed = True
            if new_marker in seen_facts:
                continue
            seen_facts.add(new_marker)
            output.append(new_marker + ending)
            continue

        if stripped.startswith("<!-- fact-id: ") and stripped.endswith(" -->"):
            if stripped in seen_facts:
                changed = True
                continue
            seen_facts.add(stripped)
            output.append(raw_line)
            continue

        if stripped.startswith(batch._MARKER):
            event = people._markup(stripped, batch._MARKER)
            if event.get("op") == "step":
                step = event.get("result")
                if isinstance(step, dict) and step.get("kind") == "person" and step.get("person") == merge_id:
                    step["person"] = keep_id
                    if "path" in step:
                        step["path"] = keep_rel
                    output.append(people._marker(batch._MARKER, event) + ending)
                    changed = True
                    continue
            output.append(raw_line)
            continue

        rewritten, line_changed = _rewrite_links_in_text(
            raw_line.encode("utf-8"),
            root,
            receipt_path.parent,
            receipt_path.parent,
            old_target_rel=merge_rel,
            old_target_path=merge_path,
            new_target_path=keep_path,
        )
        if line_changed:
            changed = True
            output.append(rewritten.decode("utf-8"))
        else:
            output.append(raw_line)

    if not changed:
        return receipt_before, False
    rebuilt = "".join(output).encode("utf-8")
    return (storage.BOM_UTF8 + rebuilt) if bom else rebuilt, True


def _combine_aliases(keep_record: dict, merge_record: dict) -> list[str]:
    """Deduplicate aliases from keep and merge cards while excluding keep's canonical title."""
    seen_names = {keep_record["title"].strip().casefold()}
    combined = []
    for candidate in [*keep_record["aliases"], merge_record["title"], *merge_record["aliases"]]:
        clean = candidate.strip()
        if not clean:
            continue
        folded = clean.casefold()
        if folded in seen_names:
            continue
        seen_names.add(folded)
        combined.append(clean)
    return combined


def _transfer_merge_facts(
    root: Path,
    keep_path: Path,
    keep_record: dict,
    merge_record: dict,
) -> tuple[list[tuple[str, str]], dict[str, dict], dict[str, str], int, int, bool]:
    """Build fact blocks + state entries for merge_people and map old fact IDs to new ones."""
    keep_facts = people._parse_facts(keep_record, root=root)
    merge_facts = people._parse_facts(merge_record, root=root)
    merge_versions = _fact_versions(merge_record)
    merge_state_facts = people._load_state_facts(root, merge_record)
    keep_state_facts = people._load_state_facts(root, keep_record)
    keep_id = keep_record["id"]
    keep_is_legacy = people._FACT in keep_record["body"] or people._VERSION in keep_record["body"]
    base_dir = keep_path.parent.relative_to(root).as_posix()
    base_dir = "" if base_dir == "." else base_dir

    additions: list[tuple[str, str]] = []  # (visibility, block_text)
    fact_id_map: dict[str, str] = {}
    transferred_count = 0
    skipped_count = 0

    for old_fid, fact in merge_facts.items():
        new_fid = people.fact_id(keep_id, fact["sourceId"], fact)
        fact_id_map[old_fid] = new_fid
        if new_fid in keep_facts:
            if keep_facts[new_fid]["visibility"] != fact["visibility"]:
                raise storage.ConflictError("Этот факт уже сохранён с другой областью видимости.")
            skipped_count += 1
            continue

        dir_title, dir_link = _direction_label_and_link(
            root, fact["direction"], keep_path.parent, merge_record, fact
        )
        scope = people._AREAS[fact["visibility"]]
        role = people._KINDS[fact["kind"]]
        meta = {
            "id": new_fid,
            "kind": fact["kind"],
            "direction": fact["direction"],
            "visibility": fact["visibility"],
            "sourceId": fact["sourceId"],
            "sourcePath": fact["sourcePath"],
            "line": fact["line"],
            "quote": fact["quote"],
        }
        orig_link = quote(os.path.relpath(root / fact["sourcePath"], keep_path.parent).replace(os.sep, "/"))
        links_row = (f"[Направление]({dir_link}) · " if dir_link else "") + f"[Источник, строка {fact['line']}]({orig_link})"
        old_state_versions = list((merge_state_facts.get(old_fid) or {}).get("versions", ()))
        combined_versions = [*merge_versions.get(old_fid, ()), *old_state_versions]

        if keep_is_legacy:
            block = (
                f"\n### {role} · {dir_title} · {scope}\n"
                + people._marker(people._FACT, meta)
                + "\n> " + fact["text"] + "\n\n" + links_row + "\n"
            )
            prev_text = fact["quote"]
            for version in combined_versions:
                block += people._snapshot(meta, prev_text, version["text"], version["action"])
                prev_text = version["text"]
            additions.append((fact["visibility"], block))
        else:
            block = people._format_clean_fact_block(role, dir_title, fact["text"], links_row)
            additions.append((fact["visibility"], block))
            known_latest = combined_versions[-1]["text"] if combined_versions else fact["quote"]
            keep_state_facts[new_fid] = {
                **meta,
                "textSnapshot": known_latest,
                "textDigest": entry_matcher.text_digest(known_latest),
                "footerLinks": entry_matcher.extract_footer_links(links_row, base_dir=base_dir),
                "versions": combined_versions,
            }
        keep_facts[new_fid] = {**meta, "text": fact["text"]}
        transferred_count += 1

    return additions, keep_state_facts, fact_id_map, transferred_count, skipped_count, keep_is_legacy


def _prepare_group_updates(
    root: Path,
    keep_path: Path,
    keep_record: dict,
    merge_path: Path,
    merge_record: dict,
) -> tuple[list[tuple], list[str]]:
    """Prepare People/Groups edits replacing or deduplicating merge_id memberships and leads."""
    from datetime import datetime, timezone

    keep_id, merge_id = keep_record["id"], merge_record["id"]
    keep_rel = keep_path.relative_to(root).as_posix()
    merge_rel = merge_path.relative_to(root).as_posix()
    updates: list[tuple] = []
    updated_paths: list[str] = []
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for g_path, g_before, g_record, g_header in teams.Teams(root)._groups():
        g_lines = g_record["body"].splitlines(keepends=True)
        is_legacy = teams._ROSTER[0] in g_record["body"] or teams._ROSTER[1] in g_record["body"] or "<!-- person-id:" in g_record["body"]
        links, _ = teams.read_group_links(root, g_path, g_record)
        leads, _ = teams.read_group_leads(root, g_path, g_record)
        in_members = merge_id in links
        in_leads = merge_id in leads
        if not in_members and not in_leads:
            continue
        merge_link = storage.markdown_link(merge_record["title"], merge_path, g_path.parent)
        keep_link = storage.markdown_link(keep_record["title"], keep_path, g_path.parent)
        state_updates: dict = {}

        def _rewrite_or_remove_idx(idx, has_keep, legacy_marker=False):
            if idx < 0:
                return
            if has_keep:
                if legacy_marker and teams._link_marker(g_lines[idx], "person") is not None:
                    teams._remove_link(g_lines, idx, "person")
                else:
                    link_sections.remove_clean_link(g_lines, idx, root=root, card_dir=g_path.parent, norm_rel=merge_rel)
            else:
                if legacy_marker and teams._link_marker(g_lines[idx], "person") is not None:
                    g_lines[idx] = _replace_marker_and_link_on_line(
                        g_lines[idx], root, g_path.parent, "person",
                        merge_id, keep_id, merge_rel, merge_path, keep_path, keep_record["title"],
                    )
                else:
                    rewritten, _ = _rewrite_links_in_text(
                        g_lines[idx].encode("utf-8"), root, g_path.parent, g_path.parent,
                        old_target_rel=merge_rel, old_target_path=merge_path, new_target_path=keep_path,
                    )
                    line_txt = rewritten.decode("utf-8")
                    old_lbl = f"[{storage.markdown_label(merge_record['title'])}]("
                    new_lbl = f"[{storage.markdown_label(keep_record['title'])}]("
                    g_lines[idx] = line_txt.replace(old_lbl, new_lbl, 1)

        # Edit higher line indices first so removals don't shift indices of earlier sections.
        edits = []
        if in_members:
            edits.append((links[merge_id][1], "members"))
        if in_leads:
            edits.append((leads[merge_id][1], "leads"))
        for idx, section_kind in sorted(edits, key=lambda item: item[0], reverse=True):
            if section_kind == "members":
                _rewrite_or_remove_idx(idx, keep_id in links, legacy_marker=is_legacy)
            else:
                _rewrite_or_remove_idx(idx, keep_id in leads, legacy_marker=False)
        if is_legacy and in_members:
            teams._strip_legacy_team_markers(g_lines)
        g_after = g_header + "".join(g_lines).encode("utf-8")
        storage._parse_record(g_path, g_after, kinds=teams._GROUPS)
        updates.append((g_path, g_before, g_after))
        updated_paths.append(g_path.relative_to(root).as_posix())

        path_by_id = {keep_id: keep_rel}
        for line in g_lines:
            for _, _, norm in link_sections.extract_line_links(root, g_path.parent, line.rstrip("\r\n")):
                if norm.startswith("People/"):
                    cid = link_sections.read_card_id(root, norm, ("person",))
                    if cid:
                        path_by_id[cid] = norm
        if in_members:
            _, existing_mem = state_store.get_domain(root, "team", g_record["id"], "members")
            if isinstance(existing_mem, list):
                for item in existing_mem:
                    if isinstance(item, dict) and item.get("id") and item.get("path") and item["id"] not in path_by_id:
                        path_by_id[item["id"]] = item["path"]
            new_mem_ids = [pid for pid in links if pid != merge_id] if keep_id in links else [keep_id if pid == merge_id else pid for pid in links]
            state_updates["members"] = [
                {"id": pid, **({"path": path_by_id[pid]} if pid in path_by_id else {})}
                for pid in dict.fromkeys(new_mem_ids)
            ]
        if in_leads:
            _, existing_leads = state_store.get_domain(root, "team", g_record["id"], "leads")
            if isinstance(existing_leads, list):
                for item in existing_leads:
                    if isinstance(item, dict) and item.get("id") and item.get("path") and item["id"] not in path_by_id:
                        path_by_id[item["id"]] = item["path"]
            new_lead_ids = [pid for pid in leads if pid != merge_id] if keep_id in leads else [keep_id if pid == merge_id else pid for pid in leads]
            state_updates["leads"] = [
                {"id": pid, **({"path": path_by_id[pid]} if pid in path_by_id else {})}
                for pid in dict.fromkeys(new_lead_ids)
            ]
        _, existing_hist = state_store.get_domain(root, "team", g_record["id"], "history")
        hist = list(existing_hist) if isinstance(existing_hist, list) else []
        hist.append({
            "updated": stamp,
            "message": f"Объединён участник · {teams._identity_link(merge_link, merge_id)} → {teams._identity_link(keep_link, keep_id)}",
        })
        state_updates["history"] = hist
        s_path, s_before, s_after = state_store.prepare_domains(
            root, "team", g_record["id"], state_updates
        )
        if s_after != s_before:
            updates.append((s_path, s_before, s_after, g_path))
    return updates, updated_paths


def _prepare_person_manager_updates(
    root: Path,
    keep_path: Path,
    keep_record: dict,
    merge_path: Path,
    merge_record: dict,
) -> tuple[list[tuple], list[str]]:
    """Rewrite ## Руководитель links in other People/ cards pointing to merge_id."""
    keep_id, merge_id = keep_record["id"], merge_record["id"]
    keep_rel = keep_path.relative_to(root).as_posix()
    merge_rel = merge_path.relative_to(root).as_posix()
    updates: list[tuple] = []
    updated_paths: list[str] = []
    service = people.People(root)
    for p_path, p_before, p_record in service._cards():
        if p_record["id"] in (keep_id, merge_id):
            continue
        mgr_id, mgr_idx, _ = people.read_person_manager(root, p_path, p_record)
        if mgr_id != merge_id:
            continue
        p_header, p_body_bytes = _split_frontmatter(p_before)
        p_lines = p_body_bytes.decode("utf-8").splitlines(keepends=True)
        if mgr_idx is not None and mgr_idx >= 0 and mgr_idx < len(p_lines):
            rewritten, _ = _rewrite_links_in_text(
                p_lines[mgr_idx].encode("utf-8"), root, p_path.parent, p_path.parent,
                old_target_rel=merge_rel, old_target_path=merge_path, new_target_path=keep_path,
            )
            line_txt = rewritten.decode("utf-8")
            old_lbl = f"[{storage.markdown_label(merge_record['title'])}]("
            new_lbl = f"[{storage.markdown_label(keep_record['title'])}]("
            p_lines[mgr_idx] = line_txt.replace(old_lbl, new_lbl, 1)
        p_after = p_header + "".join(p_lines).encode("utf-8")
        storage._parse_record(p_path, p_after, kinds={"person"})
        if p_after != p_before:
            updates.append((p_path, p_before, p_after))
        s_path, s_before, s_after = state_store.prepare_domains(
            root, "person", p_record["id"], {"manager": {"id": keep_id, "path": keep_rel}}
        )
        if s_after != s_before:
            updates.append((s_path, s_before, s_after, p_path if p_after != p_before else None))
        updated_paths.append(p_path.relative_to(root).as_posix())
    return updates, updated_paths


def _prepare_owner_update(
    root: Path,
    keep_path: Path,
    keep_record: dict,
    merge_path: Path,
    merge_record: dict,
) -> list[tuple]:
    """Prepare Settings/Owner.md + Settings/State/owner/profile.json edit if owner points to merge_id."""
    from datetime import datetime, timezone

    owner_path = storage._inside(root, teams._PROFILE)
    if not owner_path.is_file():
        return []
    owner_before = owner_path.read_bytes()
    owner_text = owner_before.decode("utf-8")
    owner_lines = owner_text.splitlines(keepends=True)
    is_legacy = teams._CONTEXT[0] in owner_text or teams._CONTEXT[1] in owner_text or "<!-- owner-id:" in owner_text
    refs, _ = teams.read_owner_links(root, owner_path, owner_lines)
    keep_id, merge_id = keep_record["id"], merge_record["id"]
    if "owner" not in refs or refs["owner"][0] != merge_id:
        return []
    idx = refs["owner"][1]
    keep_rel = keep_path.relative_to(root).as_posix()
    merge_rel = merge_path.relative_to(root).as_posix()
    merge_link = storage.markdown_link(merge_record["title"], merge_path, owner_path.parent)
    keep_link = storage.markdown_link(keep_record["title"], keep_path, owner_path.parent)
    if idx >= 0:
        if is_legacy and teams._link_marker(owner_lines[idx], "owner") is not None:
            owner_lines[idx] = _replace_marker_and_link_on_line(
                owner_lines[idx], root, owner_path.parent, "owner",
                merge_id, keep_id, merge_rel, merge_path, keep_path, keep_record["title"],
            )
        else:
            rewritten, _ = _rewrite_links_in_text(
                owner_lines[idx].encode("utf-8"), root, owner_path.parent, owner_path.parent,
                old_target_rel=merge_rel, old_target_path=merge_path, new_target_path=keep_path,
            )
            line_txt = rewritten.decode("utf-8")
            old_lbl = f"[{storage.markdown_label(merge_record['title'])}]("
            new_lbl = f"[{storage.markdown_label(keep_record['title'])}]("
            owner_lines[idx] = line_txt.replace(old_lbl, new_lbl, 1)
    if is_legacy:
        teams._strip_legacy_owner_markers(owner_lines)
    owner_after = "".join(owner_lines).encode("utf-8")
    existing_state = state_store.read_state(root, "owner", "profile") or {}
    hist = list(existing_state.get("history", [])) if isinstance(existing_state.get("history"), list) else []
    hist.append({
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "message": f"Моя карточка (объединение) · {teams._identity_link(merge_link, merge_id)} → {teams._identity_link(keep_link, keep_id)}",
    })
    team_entry = existing_state.get("team")
    if team_entry is None and "team" in refs:
        team_entry = {"id": refs["team"][0]}
    s_path, s_before, s_after = state_store.prepare_domains(
        root, "owner", "profile",
        {"owner": {"id": keep_id, "path": keep_rel}, "team": team_entry, "history": hist},
    )
    ops: list[tuple] = [(owner_path, owner_before, owner_after)]
    if s_after != s_before:
        ops.append((s_path, s_before, s_after, owner_path))
    return ops


def _prepare_receipt_updates(
    root: Path,
    keep_path: Path,
    keep_id: str,
    merge_path: Path,
    merge_id: str,
    fact_id_map: dict[str, str],
) -> tuple[list[tuple], list[str]]:
    """Prepare Sources/Processed + Settings/State/receipts/ edits updating person/fact IDs to keep_id."""
    keep_rel = keep_path.relative_to(root).as_posix()
    merge_rel = merge_path.relative_to(root).as_posix()
    updates: list[tuple] = []
    updated_paths: list[str] = []
    for r_path in _iter_md_files(root, ("Sources/Processed",)):
        r_before = r_path.read_bytes()
        r_changed = False
        try:
            r_after, r_changed = _rewrite_receipt_for_merge(
                r_before, root, r_path, keep_id, merge_id,
                keep_rel, merge_rel, merge_path, keep_path, fact_id_map,
            )
        except (ValueError, UnicodeDecodeError):
            r_after = r_before
        if r_changed:
            updates.append((r_path, r_before, r_after))
            updated_paths.append(r_path.relative_to(root).as_posix())
        # Also update companion Settings/State/receipts/<digest>.json if present.
        digest = r_path.stem
        if re.fullmatch(r"[0-9a-f]{64}", digest):
            s_path = state_store.state_path(root, "receipt", digest)
            if s_path.is_file() and not s_path.is_symlink():
                try:
                    s_before = s_path.read_bytes()
                    s_data = state_store.parse_state(root, s_path, s_before, expected_kind="receipt")
                except (OSError, storage.ConflictError):
                    continue
                s_changed = False
                if isinstance(s_data.get("participants"), list) and merge_id in s_data["participants"]:
                    s_data["participants"] = list(dict.fromkeys(
                        keep_id if p == merge_id else p for p in s_data["participants"]
                    ))
                    s_changed = True
                if isinstance(s_data.get("facts"), list) and any(f in fact_id_map for f in s_data["facts"]):
                    s_data["facts"] = list(dict.fromkeys(
                        fact_id_map.get(f, f) for f in s_data["facts"]
                    ))
                    s_changed = True
                if isinstance(s_data.get("events"), list):
                    for ev in s_data["events"]:
                        if not isinstance(ev, dict):
                            continue
                        if ev.get("op") == "step" and isinstance(ev.get("result"), dict):
                            res = ev["result"]
                            if res.get("kind") == "person":
                                if res.get("person") == merge_id:
                                    res["person"] = keep_id
                                    s_changed = True
                                if res.get("path") == merge_rel:
                                    res["path"] = keep_rel
                                    s_changed = True
                        elif ev.get("op") == "begin" and isinstance(ev.get("actions"), list):
                            for act in ev["actions"]:
                                if isinstance(act, dict) and act.get("kind") == "person":
                                    p_choice = act.get("person")
                                    if isinstance(p_choice, dict) and p_choice.get("id") == merge_id:
                                        p_choice["id"] = keep_id
                                        s_changed = True
                if s_changed:
                    s_after = state_store.serialize("receipt", digest, s_data)
                    updates.append((s_path, s_before, s_after, r_path if r_changed else None))
                    if r_path.relative_to(root).as_posix() not in updated_paths:
                        updated_paths.append(r_path.relative_to(root).as_posix())
    return updates, updated_paths


def merge_people(
    root: Path,
    keep_id: str,
    merge_id: str,
    keep_revision: str,
    merge_revision: str,
    *,
    dry_run: bool = False,
) -> dict:
    """Merge two canonical People/ cards, updating facts, versions, groups, Owner.md, and receipts."""
    root = _vault_root(root)
    keep_id = _validate_single_line(keep_id, "ID основной карточки")
    merge_id = _validate_single_line(merge_id, "ID объединяемой карточки")
    if keep_id == merge_id:
        raise ValueError("Укажите две разные карточки людей для объединения.")
    keep_revision = _validate_revision(keep_revision)
    merge_revision = _validate_revision(merge_revision)
    _validate_bool(dry_run, "dry_run")

    lock = storage._vault_lock(root, write=False) if dry_run else storage._write_lock(root)
    with lock:
        service = people.People(root)
        keep_path, keep_before, keep_record = service._locate(keep_id)
        merge_path, merge_before, merge_record = service._locate(merge_id)
        if keep_record["revision"] != keep_revision:
            raise storage.ConflictError(f"Основная карточка человека изменилась. Перечитайте её: {keep_path}")
        if merge_record["revision"] != merge_revision:
            raise storage.ConflictError(f"Объединяемая карточка человека изменилась. Перечитайте её: {merge_path}")

        combined_aliases = _combine_aliases(keep_record, merge_record)
        additions, keep_state_facts, fact_id_map, transferred_count, skipped_count, keep_is_legacy = _transfer_merge_facts(
            root, keep_path, keep_record, merge_record
        )

        keep_header, keep_body_bytes = _split_frontmatter(keep_before)
        newline = storage.header_newline(keep_header)
        header_patch = {"aliases": combined_aliases} if combined_aliases != keep_record["aliases"] else {}
        new_keep_header = storage._patch_header(keep_header, keep_record, header_patch)
        keep_body = keep_body_bytes.decode("utf-8")
        clear_keep_manager = False
        keep_mgr_id, _, _ = people.read_person_manager(root, keep_path, keep_record)
        if keep_mgr_id == merge_id:
            # Avoid creating a self-manager cycle when keep's manager is being merged into keep.
            kb_lines = keep_body.splitlines(keepends=True)
            link_sections.replace_section_content(kb_lines, people._MANAGER_HEADING, None, newline)
            keep_body = "".join(kb_lines)
            clear_keep_manager = True
        if additions:
            if keep_is_legacy:
                if keep_body and not keep_body.endswith(("\r", "\n")):
                    keep_body += newline
                keep_body += "".join(block for _, block in additions).replace("\n", newline)
            else:
                for vis, block in additions:
                    keep_body = people._insert_fact_into_section(keep_body, vis, block, newline)
        if keep_body and not new_keep_header.endswith((b"\r", b"\n")):
            new_keep_header += newline.encode("ascii")
        keep_after = new_keep_header + keep_body.encode("utf-8")
        parsed_keep, _ = storage._parse_record(keep_path, keep_after, kinds={"person"})
        keep_state_ops = []
        keep_state_bytes = state_store._UNSET
        keep_state_updates = {}
        if not keep_is_legacy and keep_state_facts:
            keep_state_updates["facts"] = keep_state_facts
        if clear_keep_manager:
            keep_state_updates["manager"] = None
        if keep_state_updates:
            s_path, s_before, s_after = state_store.prepare_domains(
                root, "person", keep_id, keep_state_updates
            )
            if s_after != s_before:
                keep_state_ops.append((s_path, s_before, s_after, keep_path))
            keep_state_bytes = s_after
        state_store.apply_revision(root, parsed_keep, state_bytes=keep_state_bytes)

        keep_rel = keep_path.relative_to(root).as_posix()
        merge_rel = merge_path.relative_to(root).as_posix()
        archive_path = _archive_target(root, merge_rel)
        archive_rel = archive_path.relative_to(root).as_posix()
        merge_archived_bytes, _ = _rewrite_links_in_text(
            merge_before, root, merge_path.parent, archive_path.parent,
            old_target_rel=merge_rel, old_target_path=merge_path,
            new_target_path=archive_path, rewrite_all_relative=True,
        )

        group_updates, updated_groups = _prepare_group_updates(root, keep_path, keep_record, merge_path, merge_record)
        manager_updates, updated_managers = _prepare_person_manager_updates(root, keep_path, keep_record, merge_path, merge_record)
        owner_updates = _prepare_owner_update(root, keep_path, keep_record, merge_path, merge_record)
        receipt_updates, updated_receipts = _prepare_receipt_updates(
            root, keep_path, keep_id, merge_path, merge_id, fact_id_map
        )

        result = {
            "action": "merge_people",
            "dryRun": dry_run,
            "keepId": keep_id,
            "mergeId": merge_id,
            "keepPath": keep_rel,
            "archivedFrom": merge_rel,
            "archivedTo": archive_rel,
            "aliases": combined_aliases,
            "transferredFacts": transferred_count,
            "skippedFacts": skipped_count,
            "updatedGroups": updated_groups,
            "updatedOwner": bool(owner_updates),
            "updatedReceipts": updated_receipts,
            "revision": parsed_keep["revision"],
        }
        if updated_managers:
            result["updatedManagers"] = updated_managers
        if dry_run:
            return result

        if os.path.lexists(archive_path):
            raise storage.ConflictError(f"Целевой файл уже существует: {archive_path.name}")
        tx_ops = [
            (keep_path, keep_before, keep_after),
            *keep_state_ops,
            *group_updates,
            *manager_updates,
            *owner_updates,
            *receipt_updates,
            (archive_path, None, merge_archived_bytes),
            (merge_path, merge_before, None),
        ]
        plan_transaction.publish(root, tx_ops)
        state_store.archive_state(root, "person", merge_id)
        return result


def promote_to_project(
    root: Path,
    direction_id: str,
    revision: str,
    title: str,
    *,
    entry_ids: list[str] | None = None,
    desk_texts: list[str] | None = None,
    summary: str | None = None,
    status: str | None = None,
    due: str | None = None,
    project_start: str | None = None,
    next_step: str | None = None,
    close_desk_items: bool = True,
    dry_run: bool = False,
    request_id: str | None = None,
) -> dict:
    """Create a project card under a direction from selected desk items and/or events with source verification."""
    root = _vault_root(root)
    direction_id = _validate_single_line(direction_id, "ID направления")
    revision = _validate_revision(revision)
    title = _validate_title(title)
    _validate_bool(close_desk_items, "close_desk_items")
    _validate_bool(dry_run, "dry_run")
    if entry_ids is not None and (not isinstance(entry_ids, list) or not all(isinstance(v, str) and v.strip() for v in entry_ids)):
        raise ValueError("Параметр entry_ids должен быть списком непустых ID записей.")
    if desk_texts is not None and (not isinstance(desk_texts, list) or not all(isinstance(v, str) and v.strip() for v in desk_texts)):
        raise ValueError("Параметр desk_texts должен быть списком непустых формулировок «На столе».")
    if summary is not None:
        summary = project_updates._text(summary)
    storage._validate_project_dates("project", {}, {
        **({"project_start": project_start} if project_start is not None else {}),
        **({"due": due} if due is not None else {}),
    })

    if request_id is not None and (not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128):
        raise ValueError("Некорректный идентификатор запроса.")

    lock = storage._vault_lock(root, write=False) if dry_run else storage._write_lock(root)
    with lock:
        if request_id is not None:
            candidate_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "second-brain/create/" + request_id))
            try:
                storage.find_record(root, candidate_id)
            except FileNotFoundError:
                pass
            else:
                raise storage.ConflictError("Идентификатор запроса уже использован для другой записи.")
        dir_path, _, dir_record, _ = _locate_managed_card(root, direction_id)
        if dir_record["type"] != "direction":
            raise ValueError("Для выделения проекта укажите ID существующего направления.")
        if dir_record["revision"] != revision:
            raise storage.ConflictError(f"Направление изменилось. Перечитайте запись: {dir_path}")

        _, live_rows, _ = project_updates._layout(dir_record, strict=True, root=root)
        live_entries = [row for row, _, _ in live_rows]
        live_by_id = {row["entryId"]: row for row in live_entries if row.get("entryId")}
        archived_by_id = None

        selected_desk: list[dict] = []
        selected_events: list[dict] = []
        seen_keys: set[tuple] = set()

        def _register(entry: dict, *, from_live: bool):
            key = ("id", entry["entryId"]) if entry.get("entryId") else ("text", entry["field"], entry["text"], entry.get("line"))
            if key in seen_keys:
                return
            seen_keys.add(key)
            item = {**entry, "_from_live": from_live}
            if entry["field"] == "desk":
                selected_desk.append(item)
            elif entry["field"] == "event":
                selected_events.append(item)

        for eid in (entry_ids or []):
            eid = eid.strip()
            found = live_by_id.get(eid)
            if found is not None:
                _register(found, from_live=True)
                continue
            if archived_by_id is None:
                archived_by_id = {
                    ev["entryId"]: ev
                    for ev in project_updates.archived_events(root, dir_path, dir_record)
                    if ev.get("entryId")
                }
            archived = archived_by_id.get(eid)
            if archived is None:
                raise FileNotFoundError(f"Запись {eid} не найдена в направлении.")
            _register(archived, from_live=False)

        live_desk = [row for row in live_entries if row["field"] == "desk"]
        for raw_text in (desk_texts or []):
            needle = raw_text.strip()
            found = next((row for row in live_desk if row["text"] == needle), None)
            if found is None:
                raise FileNotFoundError(f"Пункт «{needle}» не найден в разделе «На столе».")
            _register(found, from_live=True)

        warnings: list[str] = []

        def _verify_entry_sources(entry: dict) -> list[dict]:
            verified = []
            for src in entry.get("sources") or []:
                try:
                    resolved = project_updates._source(root, src, resolve=True)
                    verified.append({"path": resolved["path"], "line": resolved["line"], "quote": resolved["quote"]})
                except (OSError, ValueError) as error:
                    warnings.append(f"Источник {src.get('path', '?')}:{src.get('line', '?')} недоступен: {error}")
            return verified

        prepared_desk = [(entry, _verify_entry_sources(entry)) for entry in selected_desk]
        prepared_events = [(entry, _verify_entry_sources(entry)) for entry in selected_events]
        # Preserve chronological order when copying events onto the new project (oldest written first so newest lands on top).
        prepared_events.sort(key=lambda pair: (pair[0].get("date") or "", pair[0].get("line") or 0))

        preview = {
            "action": "promote_to_project",
            "dryRun": dry_run,
            "directionId": direction_id,
            "directionTitle": dir_record["title"],
            "title": title,
            "selectedDesk": [
                {"entryId": e.get("entryId"), "text": e["text"], "date": e.get("date"), "verifiedSources": len(srcs)}
                for e, srcs in prepared_desk
            ],
            "selectedEvents": [
                {"entryId": e.get("entryId"), "text": e["text"], "date": e.get("date"), "verifiedSources": len(srcs)}
                for e, srcs in prepared_events
            ],
            "closeDeskItems": close_desk_items,
            **({"warnings": warnings} if warnings else {}),
        }
        if dry_run:
            return preview

        proj_path = storage.create(
            root, "project", title, body="", direction=direction_id,
            status=status, due=due, project_start=project_start, next_step=next_step,
            request_id=request_id,
        )
        proj_rec = storage.read_record(proj_path)
        proj_id = proj_rec["id"]
        proj_state = project_updates.read_updates(root, proj_id)
        proj_rev = proj_state["revision"]

        if summary is not None:
            proj_state = project_updates.write_update(
                root, proj_id, field="brief", text=summary, actor="manual", revision=proj_rev,
            )
            proj_rev = proj_state["revision"]

        def _can_use_ai(entry: dict, verified_sources: list[dict]) -> bool:
            if entry.get("manual") or not verified_sources:
                return False
            day = entry.get("date")
            if day and evidence.dated_quote(day, verified_sources) is None:
                return False
            return True

        migrated_desk = 0
        for entry, verified_sources in prepared_desk:
            use_ai = _can_use_ai(entry, verified_sources)
            proj_state = project_updates.write_update(
                root, proj_id, field="desk", text=entry["text"], date=entry.get("date"),
                actor="ai" if use_ai else "manual",
                sources=verified_sources,
                revision=proj_rev,
            )
            proj_rev = proj_state["revision"]
            migrated_desk += 1

        migrated_events = 0
        for entry, verified_sources in prepared_events:
            use_ai = _can_use_ai(entry, verified_sources)
            proj_state = project_updates.write_update(
                root, proj_id, field="event", text=entry["text"], date=entry.get("date"),
                actor="ai" if use_ai else "manual",
                sources=verified_sources,
                revision=proj_rev,
            )
            proj_rev = proj_state["revision"]
            migrated_events += 1

        dir_rev = dir_record["revision"]
        closed_desk = 0
        if close_desk_items:
            for entry, _ in prepared_desk:
                if not entry.get("_from_live"):
                    continue
                closed = project_updates.close_desk(
                    root, direction_id, revision=dir_rev,
                    entry_id=entry.get("entryId"),
                    text=None if entry.get("entryId") else entry["text"],
                    actor="manual", record_event=False,
                )
                dir_rev = closed["revision"]
                closed_desk += 1

        proj_link = storage.markdown_link(title, proj_path, dir_path.parent)
        dir_updated = project_updates.write_update(
            root, direction_id, field="event",
            text=f"Выделен проект {proj_link}.",
            actor="manual", revision=dir_rev,
        )
        return {
            "action": "promote_to_project",
            "dryRun": False,
            "directionId": direction_id,
            "directionRevision": dir_updated["revision"],
            "project": {
                "id": proj_id,
                "title": title,
                "path": proj_path.relative_to(root).as_posix(),
                "revision": proj_rev,
            },
            "migratedDeskCount": migrated_desk,
            "migratedEventCount": migrated_events,
            "closedDeskCount": closed_desk,
            **({"warnings": warnings} if warnings else {}),
        }

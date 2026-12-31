"""Read immutable quarterly project and monthly direction history parts linked by their owner card."""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path, PurePath
import re
from typing import Any, Iterator, Mapping, Sequence
from urllib.parse import quote, unquote

from . import state_store, storage
from . import project_layout
from .markdown_sections import fenced_lines


BASE = Path("Archive/ProjectHistory")
DIRECTION_BASE = Path("Archive/DirectionHistory")
ARCHIVE_BASES = (BASE, DIRECTION_BASE)
ARCHIVE_TYPES = ("project_history", "direction_history")
_QUARTER_PART = re.compile(r"[0-9]{4}-Q[1-4]-[0-9a-f]{64}\.md\Z")
_MONTH_PART = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])-[0-9a-f]{64}\.md\Z")
_PART = _QUARTER_PART
POINTER = "<!-- brain-history-archive: "
ORIGIN = "<!-- brain-history-origin: "


def base_for(owner_type: str) -> Path:
    return DIRECTION_BASE if owner_type == "direction" else BASE


def part_pattern_for(owner_type: str) -> re.Pattern[str]:
    return _MONTH_PART if owner_type == "direction" else _QUARTER_PART


def content_revision(raw: str) -> str:
    """Fingerprint all text and coordinates without depending on the archive's own digest."""
    lines = raw.splitlines(keepends=True)
    return sha256("".join(POINTER + line[len(line.rstrip("\r\n")):] if line.startswith(POINTER) else line
                          for line in lines).encode()).hexdigest()


def owner_folder(identifier: str) -> str:
    encoded = quote(identifier, safe="")
    return "%2E" + encoded[1:] if encoded.startswith(".") else encoded


def archive_kind(relative: str | PurePath) -> str | None:
    path = Path(relative)
    if len(path.parts) != 4 or owner_folder(unquote(path.parent.name)) != path.parent.name:
        return None
    if path.parent.parent == BASE and _QUARTER_PART.fullmatch(path.name) is not None:
        return "project_history"
    if path.parent.parent == DIRECTION_BASE and _MONTH_PART.fullmatch(path.name) is not None:
        return "direction_history"
    return None


def archive_path(relative: str | PurePath) -> bool:
    return archive_kind(relative) is not None


def archive_state_key(relative: str | PurePath) -> str:
    """Deterministic collision-free Archive/State/history/ key for an archive file path."""
    return sha256(Path(relative).as_posix().encode("utf-8")).hexdigest()


def _validate_pointer_item(
    owner: Mapping[str, Any],
    item: Any,
    expected_base: Path,
    result: dict[str, dict[str, Any]],
    counts: Counter[str],
    *,
    allow_identical_dup: bool = False,
) -> None:
    if not isinstance(item, dict):
        raise ValueError
    relative = item["path"]
    if not isinstance(relative, str) or not archive_path(relative):
        raise ValueError
    rel_path = Path(relative)
    if (rel_path.as_posix() != relative
            or rel_path.parent.parent != expected_base
            or rel_path.parent.name != owner_folder(owner["id"])
            or not re.fullmatch("[0-9a-f]{64}", item["sha256"])
            or not re.fullmatch("[0-9a-f]{64}", item["plan"])
            or any(type(item[k]) is not int or item[k] < 1 for k in ("parts", "entries"))):
        raise ValueError
    if "originSha256" in item and (not isinstance(item["originSha256"], str)
                                   or not re.fullmatch("[0-9a-f]{64}", item["originSha256"])):
        raise ValueError
    if relative in result:
        if allow_identical_dup and result[relative] == item:
            return
        raise ValueError
    result[relative] = item
    counts[item["plan"]] += 1


def pointers(owner: Mapping[str, Any], *, root: str | Path | None = None) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    counts: Counter[str] = Counter()
    owner_type = owner.get("type", "project")
    expected_base = base_for(owner_type)
    if root is not None and owner_type in ("project", "direction") and owner.get("id"):
        present, raw_list = state_store.get_domain(Path(root), owner_type, owner["id"], "historyArchives")
        if present:
            try:
                if not isinstance(raw_list, list):
                    raise ValueError
                for item in raw_list:
                    _validate_pointer_item(owner, item, expected_base, result, counts)
            except (ValueError, KeyError, TypeError) as exc:
                raise storage.ConflictError("Проверьте ссылку на архив истории в карточке.") from exc
    if POINTER in owner["body"]:
        lines = owner["body"].splitlines()
        code, _ = fenced_lines(lines)
        for i, line in enumerate(lines):
            if i in code or not line.startswith(POINTER):
                continue
            try:
                if not line.endswith(" -->"):
                    raise ValueError
                item = json.loads(line[len(POINTER):-4])
                _validate_pointer_item(owner, item, expected_base, result, counts, allow_identical_dup=True)
            except (ValueError, KeyError, TypeError) as exc:
                raise storage.ConflictError("Проверьте ссылку на архив истории в карточке.") from exc
    if not result:
        return {}
    if any(counts[item["plan"]] != item["parts"] for item in result.values()):
        raise storage.ConflictError("В карточке сохранилась только часть ссылок на архив.")
    return result


def original_lines(lines: Sequence[str], meta: Mapping[str, Any]) -> list[str]:
    """Restore bytes of citation lines before resolving old source hashes."""
    result = list(lines)
    for key, value in meta.get("originalLines", {}).items():
        number = int(key)
        if not (1 <= number <= len(result)) or not isinstance(value, str) or len(value.splitlines()) != 1:
            raise ValueError("Некорректная карта исходных строк архива.")
        result[number-1] = value
    return result


def original_citation(record: Mapping[str, Any], number: int, ref: str | None) -> str | None:
    """Return the authenticated pre-rotation wording when this hash requests it."""
    if not ref:
        return None
    original = record.get("archiveOrigin", {}).get("originalLines", {}).get(str(number))
    if isinstance(original, str):
        text = original.rstrip("\r\n")
        if sha256(text.encode()).hexdigest() == ref:
            return text
    return None


def verify_archive_origin_ranges(
    lines: Sequence[str],
    origin: Mapping[str, Any],
    *,
    source_lines: Sequence[str] | None = None,
    validate_entries: bool = True,
) -> None:
    """Verify non-overlapping archive origin ranges and SHA-256 digests against lines."""
    if validate_entries and "entries" in origin:
        project_layout.validate_entries(origin["entries"])
    original = original_lines(lines, origin)
    occupied: set[int] = set()
    for span in origin["ranges"]:
        a, b, at = (span[k] for k in ("start", "end", "archiveStart"))
        if any(type(n) is not int for n in (a, b, at)) or a < 1 or b < a or at < 2 or at + b - a > len(lines):
            raise ValueError("Некорректный диапазон строк архива.")
        segment = range(at, at + b - a + 1)
        moved = original[at - 1 : at + b - a]
        if occupied.intersection(segment):
            raise ValueError("Пересекающиеся диапазоны строк архива.")
        if source_lines is not None and moved != list(source_lines[a - 1 : b]):
            raise ValueError("Строки архива отличаются от исходной карточки.")
        if sha256("".join(moved).encode()).hexdigest() != span["sha256"]:
            raise ValueError("Контрольная сумма диапазона архива не совпадает.")
        occupied.update(segment)


def _read(
    root: Path, owner_path: Path, owner: Mapping[str, Any], relative: str, pointer: Mapping[str, Any],
) -> dict[str, Any]:
    raw = storage.inside_vault(root, relative).read_bytes()
    digest = sha256(raw).hexdigest()
    text = raw.decode("utf-8")
    lines = text.splitlines(keepends=True)
    try:
        if digest != pointer["sha256"] or not lines:
            raise ValueError
        header = lines[0].rstrip("\r\n")
        if header.startswith(ORIGIN):
            if not header.endswith(" -->"):
                raise ValueError
            origin = json.loads(header[len(ORIGIN):-4])
            body = "".join(lines[1:])
            body_start = 2
        else:
            origin_sha = pointer.get("originSha256")
            if not isinstance(origin_sha, str) or not re.fullmatch("[0-9a-f]{64}", origin_sha):
                raise ValueError
            state_key = archive_state_key(relative)
            arc_state_file = state_store.archive_state_path(root, "history", state_key)
            if not arc_state_file.exists() or arc_state_file.is_symlink() or not arc_state_file.is_file():
                raise ValueError
            arc_raw = state_store.pending_version(Path(root), arc_state_file, arc_state_file.read_bytes())
            if arc_raw is None or sha256(arc_raw).hexdigest() != origin_sha:
                raise ValueError
            state_doc = state_store.read_archive_state(root, "history", state_key)
            if (not isinstance(state_doc, dict) or state_doc.get("archivePath") != relative
                    or not isinstance(state_doc.get("origin"), dict)):
                raise ValueError
            origin = state_doc["origin"]
            body = text
            body_start = 1
        part = Path(relative)
        if origin["id"] != owner["id"] or origin["revision"] != part.stem[8:]:
            raise ValueError
        verify_archive_origin_ranges(lines, origin)
    except (IndexError, KeyError, TypeError, ValueError, OSError) as exc:
        raise storage.ConflictError(f"Не удалось подтвердить содержимое архива истории: {relative}") from exc
    kind = archive_kind(relative) or "project_history"
    return {"id": f"history:{owner['id']}:{part.stem}", "type": kind,
            "title": f"{owner['title']} · {part.name[:7]}", "aliases": [owner["title"], *owner["aliases"]],
            "project_id": owner["id"] if kind == "project_history" else None,
            "owner_id": owner["id"], "owner_type": owner["type"],
            "direction": owner["id"] if kind == "direction_history" else owner.get("direction"),
            "revision": digest, "path": relative, "originPath": owner_path.relative_to(root).as_posix(),
            "archiveOrigin": origin, "raw": text, "body": body, "body_start": body_start, "field_lines": {}}


def read_path(
    root: str | Path, path: str | PurePath, *, owner: tuple[Path, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    root = Path(root).resolve()
    path = Path(path)
    relative = (path.relative_to(root) if path.is_absolute() else path).as_posix()
    kind = archive_kind(relative)
    if kind is None:
        raise ValueError("Укажите архив истории проекта или направления.")
    if owner is None:
        owner_path = storage.find_record(root, unquote(Path(relative).parent.name))
        owner = (owner_path, storage.read_record(owner_path))
    owner_path, card = owner
    expected_owner_type = "direction" if kind == "direction_history" else "project"
    if card["type"] == expected_owner_type and not any(part.startswith(".") for part in owner_path.relative_to(root).parts):
        pointer = pointers(card, root=root).get(relative)
        if pointer is not None:
            return _read(root, owner_path, card, relative, pointer)
    raise FileNotFoundError("Ссылка на архив истории отсутствует в карточке.")


def is_archive_id(identifier: str) -> bool:
    if not identifier.startswith("history:"):
        return False
    owner, _, stem = identifier[len("history:"):].rpartition(":")
    return bool(owner and (_QUARTER_PART.fullmatch(stem + ".md") or _MONTH_PART.fullmatch(stem + ".md")))


def by_id(root: str | Path, identifier: str) -> dict[str, Any]:
    owner_id, stem = identifier[len("history:"):].rsplit(":", 1)
    base = DIRECTION_BASE if _MONTH_PART.fullmatch(stem + ".md") else BASE
    return read_path(root, base / owner_folder(owner_id) / (stem + ".md"))


def parts(
    root: str | Path, path: Path, owner: Mapping[str, Any], *, warnings: list[str] | None = None,
) -> Iterator[tuple[Path, dict[str, Any]]]:
    for relative, pointer in pointers(owner, root=root).items():
        try:
            archived = _read(Path(root), path, owner, relative, pointer)
        except (OSError, ValueError):
            if warnings is None:
                raise
            warnings.append(f"Часть истории недоступна. Проверьте архив {relative}.")
            continue
        yield Path(root) / relative, archived


def visible_lines(record: Mapping[str, Any]) -> dict[int, str]:
    state_entries = record.get("archiveOrigin", {}).get("entries")
    _, hidden = project_layout.projection(record, state_entries=state_entries)
    lines = record["body"].splitlines()
    first = record["body_start"]
    result = {}
    for span in record["archiveOrigin"]["ranges"]:
        at = span["archiveStart"]
        for n in range(at, at + span["end"] - span["start"] + 1):
            if n not in hidden:
                result[n] = lines[n - first]
    return result


def latest_plan(project: Mapping[str, Any], *, root: str | Path | None = None) -> str | None:
    """New rotations insert their pointers before the previously published parts."""
    first = next(iter(pointers(project, root=root).values()), {})
    plan = first.get("plan")
    return plan if isinstance(plan, str) else None


def _retained_line(span: Mapping[str, Any], number: int, candidates: Sequence[int], raw: Sequence[str]) -> int | None:
    """Locate a retained passage by hashing its complete, unmodified original range."""
    offset = number - span["start"]
    length = span["end"] - span["start"] + 1
    positions = []
    for candidate in candidates:
        start = candidate - 1 - offset
        if start >= 0 and start + length <= len(raw):
            digest = sha256("".join(raw[start:start + length]).encode()).hexdigest()
            if digest == span["sha256"]:
                positions.append(candidate)
    if len(positions) > 1:
        raise storage.ConflictError("Строка источника повторяется в одинаковых фрагментах карточки.")
    return positions[0] if len(positions) == 1 else None


def citation_line(
    root: Path,
    path: Path,
    project: Mapping[str, Any],
    number: int,
    ref: str,
    candidates: Sequence[int],
    archive_plan: str | None = None,
) -> tuple[Path, Mapping[str, Any], int]:
    """Follow old coordinates through rotations, including unchanged duplicate sentences."""
    groups: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for relative, pointer in pointers(project, root=root).items():
        groups.setdefault(pointer["plan"], []).append((relative, pointer))
    if archive_plan and archive_plan not in groups:
        raise storage.ConflictError("Не удалось подтвердить версию истории для ссылки.")
    pending = []
    for plan, files in groups.items():
        if plan == archive_plan:
            break
        pending.append(files)
    if len(pending) > 1:
        # Later user edits can put a different occurrence at the projected
        # coordinate. Reconstruct the first applicable revision across all moves.
        oldest = Path(pending[-1][0][0]).stem[8:]
        located = revision_line(root, path, project, oldest, number)
        if located is None:
            raise storage.ConflictError("Не удалось подтвердить исходный фрагмент после нескольких архиваций.")
        text, record, n = located
        if sha256(text.rstrip("\r\n").encode()).hexdigest() == ref:
            if record is project and n in candidates:
                return path, project, n
            if record["type"] in ARCHIVE_TYPES and n in visible_lines(record):
                return root / record["path"], record, n
        raise storage.ConflictError("Строка источника изменилась. Задайте вопрос ещё раз.")
    possible: list[tuple[Path, Mapping[str, Any], int]] = []
    retained_coordinate = False
    raw = project["raw"].splitlines(keepends=True)
    for files in reversed(pending):
        retained = None
        expected_content = None
        for relative, pointer in files:
            record = _read(root, path, project, relative, pointer)
            origin = record["archiveOrigin"]
            for span in origin.get("retained", []):
                if span["start"] <= number <= span["end"]:
                    retained = span
                    expected_content = origin.get("afterContent")
                    break
            visible = visible_lines(record)
            for span in origin["ranges"]:
                at, start, end = (span[k] for k in ("archiveStart", "start", "end"))
                for offset in range(end - start + 1):
                    n = at + offset
                    if n not in visible:
                        continue
                    # A citation to the working project predates archive-only link rewrites.
                    before = origin.get("originalLines", {}).get(str(n), visible[n]).rstrip("\r\n")
                    if sha256(before.encode()).hexdigest() == ref:
                        location = (root / relative, record, n)
                        if start + offset == number:
                            return location
                        possible.append(location)
        if retained:
            translated = retained["currentStart"] + number - retained["start"]
            if (translated in candidates and expected_content
                    and content_revision(project["raw"]) == expected_content):
                return path, project, translated
            active = _retained_line(retained, number, candidates, raw)
            if active is not None:
                return path, project, active
            # This coordinate survived this rotation. Identical sentences already
            # archived by that time cannot confirm a later edit to its passage.
            possible.clear()
            retained_coordinate = True
            number += retained["currentStart"] - retained["start"]
    if retained_coordinate:
        raise storage.ConflictError("Строка источника изменилась. Задайте вопрос ещё раз.")
    if number in candidates:
        return path, project, number
    possible.extend((path, project, n) for n in candidates)
    if len(possible) != 1:
        raise storage.ConflictError("Строка источника изменилась. Задайте вопрос ещё раз.")
    return possible[0]


def _retained_start(
    lines: Mapping[int, tuple[str, Mapping[str, Any], int]], span: Mapping[str, Any], intact: bool,
) -> int | None:
    """Find the authenticated original passage in a possibly edited, sparse revision."""
    width = span["end"] - span["start"] + 1
    if width < 1 or width > len(lines):
        return None

    def matches(at: int) -> bool:
        try:
            text = "".join(lines[i][0] for i in range(at, at + width))
        except KeyError:
            return False
        return bool(sha256(text.encode()).hexdigest() == span["sha256"])

    predicted = span["currentStart"]
    found = predicted if matches(predicted) else None
    if intact:
        return found
    for at in lines:
        if at == predicted or (found is not None and lines[at][0] != lines[found][0]):
            continue
        if matches(at):
            if found is not None:
                return None
            found = at
    return found


def revision_line(
    root: Path, path: Path, project: Mapping[str, Any], revision: str, number: int,
) -> tuple[str, Mapping[str, Any], int] | None:
    """Reconstruct the cited source coordinate, keeping its actual present-day location."""
    groups: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for relative, pointer in pointers(project, root=root).items():
        groups.setdefault(Path(relative).stem[8:], []).append((relative, pointer))
    if revision not in groups:
        return None
    active: dict[int, tuple[str, Mapping[str, Any], int]] = {
        n: (text, project, n) for n, text in enumerate(project["raw"].splitlines(keepends=True), 1)
    }
    content: str | None = content_revision(project["raw"])
    # New rotations insert their pointers ahead of the previous parts. Reconstruct
    # newer original revisions first so a retained passage can span later moves.
    for original_revision, files in groups.items():
        previous: dict[int, tuple[str, Mapping[str, Any], int]] = {}
        prior_content = None
        for relative, pointer in files:
            part = _read(root, path, project, relative, pointer)
            origin = part["archiveOrigin"]
            raw = original_lines(part["raw"].splitlines(keepends=True), origin)
            for span in origin["ranges"]:
                for n in range(span["start"], span["end"] + 1):
                    at = span["archiveStart"] + n - span["start"]
                    previous[n] = (raw[at - 1], part, at)
            retained = origin.get("retained", [])
            intact = content is not None and content == origin.get("afterContent")
            if intact:
                prior_content = origin.get("beforeContent")
            copies = Counter(span["sha256"] for span in retained)
            for span in retained:
                if original_revision == revision and not span["start"] <= number <= span["end"]:
                    continue
                if not intact and copies[span["sha256"]] > 1:
                    continue
                start = _retained_start(active, span, intact)
                if start is not None:
                    for n in range(span["start"], span["end"] + 1):
                        previous[n] = active[start + n - span["start"]]
        if original_revision == revision:
            return previous.get(number)
        active = previous
        content = prior_content
    return None

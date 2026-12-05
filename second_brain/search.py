"""Search the current Markdown files and return citations relative to the vault."""

import os
import re
import sqlite3
import stat
import unicodedata
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Optional

from . import search_index, search_sections, storage
from .search_index import rebuild
from .search_sections import source_lines as _source_lines, visible_body_lines
from .storage import KINDS
from .text_utils import _ENDINGS, _STOP_WORDS, _WORD, _normalize, word_stems


UNIFIED_SCOPES = (
    "direction",
    "project",
    "note",
    "unmanaged",
    "person",
    "task",
    "plan",
    "objective",
    "okr",
    "report",
    "inbox",
    "original",
    "project_history",
    "direction_history",
)
_SCOPE_TYPES = {
    "direction": ("direction",),
    "project": ("project",),
    "note": ("note",),
    "unmanaged": ("unmanaged",),
    "person": ("person",),
    "task": ("task",),
    "plan": ("plan",),
    "objective": ("objective",),
    "okr": ("key_result",),
    "report": ("report_issue", "weekly_review"),
    "inbox": ("inbox",),
    "original": ("original",),
    "project_history": ("project_history",),
    "direction_history": ("direction_history",),
}
_READ_MD_FOLDERS = frozenset({*KINDS.values(), "Tasks", "Plans", "Reports"})
_READ_TEXT_EXTENSIONS = frozenset({".md", ".txt"})
_MAX_READ_LINES = 120
_MAX_READ_BYTES = 16 * 1024 * 1024


def _match_query(query, *, joiner=" OR "):
    if len(query) > 1000:
        raise ValueError("Сократите запрос до 1000 символов.")
    terms = list(dict.fromkeys(word_stems(query)))
    # Only alphanumeric tokens enter MATCH. Its operators are ordinary text here.
    return joiner.join(f'"{term}"*' for term in terms)


def refresh_index(root: Path):
    """Bring the shared search index up to date; return whether it was rebuilt."""
    with search_index.current(Path(root).resolve()) as (_, rebuilt):
        return rebuilt


def _results(db, expression, limit, record_id, name, history):
    db.row_factory = sqlite3.Row
    rows = db.execute("""
        WITH candidates AS (
            SELECT d.path, d.id, d.title, l.line, l.text, rank AS score,
                   l.brief AND instr(d.brief_names, ?) > 0 AS exact_brief,
                   row_number() OVER (PARTITION BY d.key ORDER BY
                       (l.brief AND instr(d.brief_names, ?) > 0) DESC, rank, l.line) AS position
            FROM fragments JOIN lines l ON l.key=fragments.rowid JOIN documents d ON d.key=l.document
            WHERE fragments MATCH ? AND l.history=? AND d.type IN ('direction','project','note','person','project_history','direction_history')
                  AND (? IS NULL OR d.id = ? OR d.project_id = ? OR (d.type = 'direction_history' AND d.direction = ?))
                  AND rank MATCH 'bm25(4,7,3,1)'
        )
        SELECT path, id, title, line AS start, line AS end, text FROM candidates WHERE position = 1
        ORDER BY exact_brief DESC, score, path LIMIT ?
    """, (name, name, expression, history, record_id, record_id, record_id, record_id, limit))
    return [dict(row) for row in rows]


def people_warning(paths):
    return "Проверьте разметку пропущенных карточек людей (" + ", ".join(paths) + ")."


def search(root: Path, query: str, limit: int = 5, *, record_id: Optional[str] = None, history=False,
           warnings=None) -> list[dict]:
    """Return the best matching source line per file. The consumer interprets it."""
    if not 1 <= limit <= 20:
        raise ValueError("Количество результатов должно быть от 1 до 20.")
    if type(history) is not bool:
        raise ValueError("Укажите логическое значение для history.")
    expression = _match_query(query)
    if not expression:
        return []
    root = Path(root).resolve()
    name = "\x1f" + " ".join(word_stems(query)) + "\x1f"
    def read_results(db):
        hits = _results(db, expression, limit, record_id, name, history)
        if warnings is not None:
            skipped = search_index.skipped_people(db)
            if skipped:
                warnings.append(people_warning(skipped))
        return hits

    try:
        with search_index.current(root) as (db, _):
            return read_results(db)
    except sqlite3.DatabaseError:
        rebuild(root)  # Metadata can survive damage to the full-text table.
    with search_index.current(root) as (db, _):
        return read_results(db)


def fragment(root: Path, path: str, start: int, end: int) -> str:
    """Read a note range or one explicitly scoped person, team or profile citation."""
    relative = Path(path)
    from . import archive_reader
    if archive_reader.archive_path(relative):
        record = archive_reader.read_path(root, relative)
        lines = record["raw"].splitlines()
        if not 1 <= start <= end <= len(lines) or end - start >= 80:
            raise ValueError("Укажите существующий диапазон до 80 строк.")
        return "\n".join(lines[start-1:end])
    if relative.as_posix() == "Settings/Owner.md" or relative.parts[:1] == ("People",):
        from .teams import Teams
        if ".." in relative.parts:
            raise ValueError("Нужен относительный путь к Markdown-файлу в области поиска.")
        link = Teams(root).link_fragment(relative, start, end)
        if link is not None:
            return link
        from .people import People
        if start == end and start > 0:
            for fact in People(root).shared_facts(skipped=lambda path: None):
                if relative.as_posix() == fact["path"] and start == fact["cardLine"]:
                    return fact["text"]
        raise ValueError("Укажите одну подтверждённую общую строку карточки человека.")
    if (relative.is_absolute() or ".." in relative.parts or not relative.parts
            or relative.parts[0] not in KINDS.values() or relative.suffix.lower() != ".md"):
        raise ValueError("Нужен относительный путь к Markdown-файлу в области поиска.")
    current = Path(root).resolve()
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Путь к фрагменту содержит символическую ссылку.")
    if start < 1 or end < start or end - start + 1 > 80:
        raise ValueError("Укажите диапазон от 1 до 80 строк, начиная с первой или позднее.")
    excerpt = []
    number = 0
    with current.open(encoding="utf-8") as stream:
        for raw in stream:
            # Match the same Unicode line boundaries used by the search index.
            for line in raw.splitlines():
                number += 1
                if number >= start:
                    excerpt.append(line)
                if number == end:
                    return "\n".join(excerpt)
    raise ValueError(f"В файле только {number} строк.")


def _unified_results(db, expression, limit, doc_types, direction_ids, name, history_clause):
    db.row_factory = sqlite3.Row
    placeholders = ",".join("?" for _ in doc_types)
    if direction_ids is None:
        dir_clause = "1"
        dir_params = ()
    else:
        dir_placeholders = ",".join("?" for _ in direction_ids)
        dir_clause = f"(resolved_direction IN ({dir_placeholders}) OR (type = 'direction' AND id IN ({dir_placeholders})))"
        dir_params = (*direction_ids, *direction_ids)
    rows = db.execute(f"""
        WITH candidates AS (
            SELECT d.key AS doc_key, d.path, d.id, d.type, d.title,
                   COALESCE(
                       l.direction,
                       d.direction,
                       CASE WHEN d.type = 'task' AND d.project_id IS NOT NULL THEN
                           (SELECT p.direction FROM documents p WHERE p.id = d.project_id AND p.type = 'project' LIMIT 1)
                       END
                   ) AS resolved_direction,
                   l.line, l.text, rank AS raw_rank,
                   (l.brief AND instr(d.brief_names, ?) > 0) AS exact_brief
            FROM fragments
            JOIN lines l ON l.key = fragments.rowid
            JOIN documents d ON d.key = l.document
            WHERE fragments MATCH ?
              AND {history_clause}
              AND d.type IN ({placeholders})
              AND rank MATCH 'bm25(4,7,3,1)'
        ),
        filtered AS (
            SELECT path, id, type, title, resolved_direction, line, text, raw_rank, exact_brief,
                   row_number() OVER (
                       PARTITION BY doc_key
                       ORDER BY exact_brief DESC, raw_rank ASC, line ASC
                   ) AS position
            FROM candidates
            WHERE {dir_clause}
        )
        SELECT path, id, type, title, resolved_direction AS direction,
               line AS start, line AS end, text, raw_rank, exact_brief
        FROM filtered
        WHERE position = 1
        ORDER BY exact_brief DESC, raw_rank ASC, path ASC
        LIMIT ?
    """, (name, expression, *doc_types, *dir_params, limit))
    return [
        {
            "path": row["path"],
            "id": row["id"],
            "type": row["type"],
            "title": row["title"],
            "direction": row["direction"],
            "start": row["start"],
            "end": row["end"],
            "text": row["text"],
            "score": round(-float(row["raw_rank"]) + (100.0 if row["exact_brief"] else 0.0), 6),
        }
        for row in rows
    ]


def unified_search(root: Path, query: str, *, limit: int = 10, scopes=None,
                   direction: Optional[str] = None, directions=None,
                   history: bool = False, warnings=None) -> list[dict]:
    """Search across all indexed vault scopes with line-level citations."""
    if not isinstance(query, str):
        raise ValueError("Укажите текстовый поисковый запрос.")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Количество результатов должно быть от 1 до 100.")
    if type(history) is not bool:
        raise ValueError("Укажите логическое значение для history.")
    if direction is not None and directions is not None:
        raise ValueError("Укажите либо direction, либо directions, но не оба сразу.")
    direction_ids = None
    if direction is not None:
        if not isinstance(direction, str) or not direction.strip():
            raise ValueError("Укажите непустой ID направления.")
        direction_ids = (direction,)
    elif directions is not None:
        if (isinstance(directions, (str, bytes)) or not isinstance(directions, (list, tuple, set, frozenset))
                or not directions or not all(isinstance(d, str) and d.strip() for d in directions)):
            raise ValueError("Укажите непустой список ID направлений.")
        direction_ids = tuple(dict.fromkeys(directions))
    selected_scopes = None
    if scopes is not None:
        if isinstance(scopes, (str, bytes)):
            raise ValueError("Передайте список областей поиска.")
        selected_scopes = tuple(dict.fromkeys(scopes))
        unknown = [scope for scope in selected_scopes if scope not in _SCOPE_TYPES]
        if unknown:
            raise ValueError(f"Неизвестная область поиска: {', '.join(map(str, unknown))}.")
        if not selected_scopes:
            return []
    or_expr = _match_query(query, joiner=" OR ")
    if not or_expr:
        return []
    and_expr = _match_query(query, joiner=" AND ")
    multi_term = and_expr != or_expr
    if selected_scopes is None:
        doc_types = tuple(t for scope in UNIFIED_SCOPES for t in _SCOPE_TYPES[scope])
    else:
        doc_types = tuple(dict.fromkeys(t for scope in selected_scopes for t in _SCOPE_TYPES[scope]))
    history_scopes = {"project_history", "direction_history"}
    if history:
        history_clause = "l.history = 1"
    elif selected_scopes is not None and (set(selected_scopes) & history_scopes) and set(selected_scopes) != set(UNIFIED_SCOPES):
        history_clause = "(l.history = 0 OR d.type IN ('project_history', 'direction_history'))"
    else:
        history_clause = "l.history = 0"
    root = Path(root).expanduser().resolve()
    name = "\x1f" + " ".join(word_stems(query)) + "\x1f"

    def run_query(db):
        if warnings is not None and direction_ids is None:
            skipped = search_index.skipped_people(db)
            if skipped:
                warnings.append(people_warning(skipped))
        if not multi_term:
            return _unified_results(db, or_expr, limit, doc_types, direction_ids, name, history_clause)
        strict_hits = _unified_results(db, and_expr, limit, doc_types, direction_ids, name, history_clause)
        for hit in strict_hits:
            hit["score"] = round(hit["score"] + 50.0, 6)
        if len(strict_hits) >= limit:
            return strict_hits[:limit]
        seen_paths = {hit["path"] for hit in strict_hits}
        fallback = _unified_results(db, or_expr, limit + len(seen_paths), doc_types, direction_ids, name, history_clause)
        for hit in fallback:
            if hit["path"] not in seen_paths:
                seen_paths.add(hit["path"])
                strict_hits.append(hit)
                if len(strict_hits) >= limit:
                    break
        return strict_hits

    try:
        with search_index.unified_current(root) as (db, _):
            return run_query(db)
    except sqlite3.DatabaseError:
        search_index.unified_rebuild(root)
    with search_index.unified_current(root) as (db, _):
        return run_query(db)


def _validate_read_path(path):
    from . import archive_reader
    if not isinstance(path, (str, Path)):
        raise ValueError("Укажите относительный путь к файлу хранилища.")
    raw = path.as_posix() if isinstance(path, Path) else path
    if not raw or "\\" in raw or any(ord(c) < 32 for c in raw):
        raise ValueError("Укажите относительный путь к файлу хранилища.")
    if PureWindowsPath(raw).drive or PurePosixPath(raw).is_absolute():
        raise ValueError("Нужен относительный путь внутри хранилища.")
    parts = raw.split("/")
    if any(part in ("", ".", "..") or part.startswith(".") for part in parts):
        raise ValueError("Путь не должен содержать скрытых папок, точек или '..'.")
    relative = PurePosixPath(raw)
    suffix = relative.suffix.lower()
    if archive_reader.archive_path(raw):
        return raw, "archive"
    if raw == "Settings/Owner.md":
        return raw, "owner"
    if parts[0] == "People" and len(parts) >= 2 and suffix == ".md":
        return raw, "people"
    if parts[0] in _READ_MD_FOLDERS and len(parts) >= 2 and suffix == ".md":
        return raw, "text"
    if parts[0] == "Inbox" and len(parts) >= 2 and suffix in _READ_TEXT_EXTENSIONS:
        return raw, "text"
    if parts[:2] == ["Sources", "Originals"] and len(parts) >= 3 and suffix in _READ_TEXT_EXTENSIONS:
        return raw, "text"
    if parts[:2] == ["Sources", "Arrivals"]:
        raise ValueError(
            "Файлы Sources/Arrivals/ содержат только служебные метаданные даты поступления; "
            "для чтения текста используйте originalPath/path в Sources/Originals/ или Inbox/."
        )
    raise ValueError("Путь находится за пределами разрешённых разделов чтения.")


def _read_regular_text(target, relative_posix):
    if not target.exists() and not target.is_symlink():
        raise FileNotFoundError(f"Файл не найден: {relative_posix}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(target, flags)
    except OSError as error:
        if target.is_symlink():
            raise ValueError("Путь к фрагменту содержит символическую ссылку.") from error
        if not target.exists():
            raise FileNotFoundError(f"Файл не найден: {relative_posix}") from error
        raise ValueError(f"Не удалось открыть файл: {relative_posix}") from error
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Ожидался обычный файл: {relative_posix}")
        if info.st_size > _MAX_READ_BYTES:
            raise ValueError("Файл слишком большой для построчного чтения.")
        data = stream.read(_MAX_READ_BYTES + 1)
    if len(data) > _MAX_READ_BYTES:
        raise ValueError("Файл слишком большой для построчного чтения.")
    if b"\x00" in data:
        raise ValueError("Двоичный файл нельзя читать построчно.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError("Файл не является корректным текстом UTF-8.") from error
    if "\0" in text:
        raise ValueError("Двоичный файл нельзя читать построчно.")
    return text


def read_lines(root: Path, path: str, start: int, end: int) -> dict:
    """Safely read 1..120 lines from an allowed vault path or confirmed shared fact."""
    if type(start) is not int or type(end) is not int:
        raise ValueError("Укажите целые номера строк start и end.")
    if start < 1 or end < start or end - start + 1 > _MAX_READ_LINES:
        raise ValueError(f"Укажите диапазон от 1 до {_MAX_READ_LINES} строк, начиная с первой или позднее.")
    root_path = Path(root).expanduser()
    if root_path.is_symlink():
        raise ValueError("Путь к хранилищу не должен быть символической ссылкой.")
    resolved_root = root_path.resolve()
    if not resolved_root.is_dir():
        raise FileNotFoundError(f"Хранилище не найдено: {resolved_root}")
    relative_posix, category = _validate_read_path(path)
    target = storage._inside(resolved_root, relative_posix)
    text = _read_regular_text(target, relative_posix)
    if category == "archive":
        from . import archive_reader
        lines = archive_reader.read_path(resolved_root, relative_posix)["raw"].splitlines()
    else:
        lines = text.splitlines()
    total = len(lines)
    if start > total:
        raise ValueError(f"В файле только {total} строк.")
    if category in ("owner", "people"):
        if start != end:
            raise ValueError("Для карточки человека или профиля владельца укажите одну строку (start == end).")
        from .teams import Teams
        link = Teams(resolved_root).link_fragment(PurePosixPath(relative_posix), start, end)
        if link is not None:
            return {"path": relative_posix, "start": start, "end": start, "totalLines": total, "text": link}
        if category == "people":
            from .people import People
            for fact in People(resolved_root).shared_facts(skipped=lambda _: None):
                if relative_posix == fact["path"] and start == fact["cardLine"]:
                    return {"path": relative_posix, "start": start, "end": start, "totalLines": total,
                            "text": fact["text"]}
        raise ValueError("Укажите одну подтверждённую общую строку карточки человека.")
    actual_end = min(end, total)
    return {
        "path": relative_posix,
        "start": start,
        "end": actual_end,
        "totalLines": total,
        "text": "\n".join(lines[start - 1 : actual_end]),
    }

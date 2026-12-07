"""Search the current Markdown files and return citations relative to the vault."""

import os
import re
import sqlite3
import stat
import unicodedata
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Optional

from . import search_index, search_sections
from .search_index import rebuild
from .search_sections import source_lines as _source_lines, visible_body_lines
from ..core import storage
from ..core.storage import KINDS
from ..core.text_utils import ENDINGS, STOP_WORDS, WORD_RE, normalize, word_stems


UNIFIED_SCOPES = (
    "direction",
    "project",
    "note",
    "unmanaged",
    "person",
    "team",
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
    "team": ("team",),
    "task": ("task", "task_history"),
    "plan": ("plan", "gantt_group"),
    "objective": ("objective",),
    "okr": ("key_result",),
    "report": ("report_issue", "weekly_review"),
    "inbox": ("inbox",),
    "original": ("original",),
    "project_history": ("project_history",),
    "direction_history": ("direction_history",),
}
HISTORY_MODES = ("exclude", "include", "only")
MATCH_MODES = ("any", "all")
_READ_MD_FOLDERS = frozenset({*KINDS.values(), "Tasks", "Plans", "Reports"})
_READ_TEXT_EXTENSIONS = frozenset({".md", ".txt"})
_MAX_READ_LINES = 200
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
    if not 1 <= limit <= 100:
        raise ValueError("Количество результатов должно быть от 1 до 100.")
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
    from ..core import archive_reader
    if archive_reader.archive_path(relative):
        record = archive_reader.read_path(root, relative)
        lines = record["raw"].splitlines()
        if not 1 <= start <= end <= len(lines) or end - start + 1 > _MAX_READ_LINES:
            raise ValueError(f"Укажите существующий диапазон до {_MAX_READ_LINES} строк.")
        return "\n".join(lines[start-1:end])
    if relative.as_posix() == "Settings/Owner.md" or relative.parts[:1] == ("People",):
        from ..people.api import Teams
        if ".." in relative.parts:
            raise ValueError("Нужен относительный путь к Markdown-файлу в области поиска.")
        link = Teams(root).link_fragment(relative, start, end)
        if link is not None:
            return link
        from ..people.api import People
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
    if start < 1 or end < start or end - start + 1 > _MAX_READ_LINES:
        raise ValueError(f"Укажите диапазон от 1 до {_MAX_READ_LINES} строк, начиная с первой или позднее.")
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


def _normalize_history_mode(history):
    if type(history) is bool:
        return "only" if history else "exclude"
    if isinstance(history, str) and history in HISTORY_MODES:
        return history
    raise ValueError("Укажите для history значение exclude, include, only или логическое значение.")


def _count_exact_stems(query_stems_set, *texts):
    if not query_stems_set:
        return 0
    found = set()
    needed = len(query_stems_set)
    for text in texts:
        if text:
            for stem in word_stems(text):
                if stem in query_stems_set:
                    found.add(stem)
                    if len(found) == needed:
                        return needed
    return len(found)


def _unified_results(db, expression, limit, doc_types, direction_ids, name, history_clause, *,
                     query_term_count=1, strict_pass=False, demote_originals=True):
    db.row_factory = sqlite3.Row
    placeholders = ",".join("?" for _ in doc_types)
    if direction_ids is None:
        dir_clause = "1"
        dir_params = ()
    else:
        dir_placeholders = ",".join("?" for _ in direction_ids)
        dir_clause = f"(resolved_direction IN ({dir_placeholders}) OR (type = 'direction' AND id IN ({dir_placeholders})))"
        dir_params = (*direction_ids, *direction_ids)
    demote_flag = 1 if demote_originals else 0
    if strict_pass:
        score_expr = """
            (CASE WHEN exact_brief THEN 100.0 ELSE 0.0 END)
            + (CASE
                WHEN exact_hits >= ? THEN (CASE WHEN is_orig AND ? THEN 75.0 ELSE 100.0 END)
                ELSE (CASE WHEN is_orig AND ? THEN 20.0 + 10.0 * exact_hits ELSE 30.0 + 15.0 * exact_hits END)
              END)
            + (CASE WHEN body_hit THEN 5.0 ELSE 0.0 END)
            + (-raw_rank)
        """
        score_params = (query_term_count, demote_flag, demote_flag)
    else:
        score_expr = """
            (
                (CASE WHEN exact_brief THEN 100.0 ELSE 0.0 END)
                + 15.0 * exact_hits
                + (CASE WHEN body_hit THEN 5.0 ELSE 0.0 END)
                + (-raw_rank)
            ) * (CASE WHEN is_orig AND ? THEN 0.55 ELSE 1.0 END)
        """
        score_params = (demote_flag,)
    rows = db.execute(f"""
        WITH candidates AS (
            SELECT d.key AS doc_key, d.path, d.id, d.type, d.title,
                   COALESCE(
                       l.direction,
                       d.direction,
                       CASE WHEN d.type IN ('task', 'task_history') AND d.project_id IS NOT NULL THEN
                           (SELECT p.direction FROM documents p WHERE p.id = d.project_id AND p.type = 'project' LIMIT 1)
                       END
                   ) AS resolved_direction,
                   l.line, l.text,
                   bm25(fragments, 4.0, 7.0, 1.5, 2.0) AS raw_rank,
                   (bm25(fragments, 0.0, 0.0, 0.0, 1.0) < 0.0) AS body_hit,
                   exact_stems(d.title, d.alias_terms, l.heading, l.text) AS exact_hits,
                   body_stems(l.text) AS body_exact,
                   (d.type = 'original') AS is_orig,
                   (l.brief AND instr(d.brief_names, ?) > 0) AS exact_brief
            FROM fragments
            JOIN lines l ON l.key = fragments.rowid
            JOIN documents d ON d.key = l.document
            WHERE fragments MATCH ?
              AND {history_clause}
              AND d.type IN ({placeholders})
        ),
        filtered AS (
            SELECT path, id, type, title, resolved_direction, line, text,
                   raw_rank, body_hit, exact_hits, is_orig, exact_brief,
                   row_number() OVER (
                       PARTITION BY doc_key
                       ORDER BY exact_brief DESC, body_exact DESC, body_hit DESC,
                                exact_hits DESC, raw_rank ASC, line ASC
                   ) AS position
            FROM candidates
            WHERE {dir_clause}
        )
        SELECT path, id, type, title, resolved_direction AS direction,
               line AS start, line AS end, text,
               ({score_expr}) AS score
        FROM filtered
        WHERE position = 1
        ORDER BY score DESC, path ASC
        LIMIT ?
    """, (name, expression, *doc_types, *dir_params, *score_params, limit))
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
            "score": round(max(float(row["score"]), 0.000001), 6),
        }
        for row in rows
    ]


def unified_search(root: Path, query: str, *, limit: int = 10, scopes=None,
                   direction: Optional[str] = None, directions=None,
                   history="exclude", match_mode: str = "any", warnings=None) -> list[dict]:
    """Search across all indexed vault scopes with line-level citations."""
    if not isinstance(query, str):
        raise ValueError("Укажите текстовый поисковый запрос.")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Количество результатов должно быть от 1 до 100.")
    history_mode = _normalize_history_mode(history)
    if not isinstance(match_mode, str) or match_mode not in MATCH_MODES:
        raise ValueError("Укажите для match_mode значение any или all.")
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
    query_terms = list(dict.fromkeys(word_stems(query)))
    or_expr = _match_query(query, joiner=" OR ")
    if not or_expr:
        return []
    and_expr = _match_query(query, joiner=" AND ")
    multi_term = and_expr != or_expr
    if selected_scopes is None:
        doc_types = tuple(dict.fromkeys(t for scope in UNIFIED_SCOPES for t in _SCOPE_TYPES[scope]))
    else:
        doc_types = tuple(dict.fromkeys(t for scope in selected_scopes for t in _SCOPE_TYPES[scope]))
    demote_originals = selected_scopes != ("original",)
    history_scopes = {"project_history", "direction_history"}
    if history_mode == "only":
        history_clause = "l.history = 1"
    elif history_mode == "include":
        history_clause = "1"
    elif selected_scopes is not None and (set(selected_scopes) & history_scopes) and set(selected_scopes) != set(UNIFIED_SCOPES):
        history_clause = "(l.history = 0 OR d.type IN ('project_history', 'direction_history'))"
    else:
        history_clause = "l.history = 0"
    root = Path(root).expanduser().resolve()
    name = "\x1f" + " ".join(query_terms) + "\x1f"
    query_stems_set = frozenset(query_terms)
    query_term_count = len(query_terms)

    def run_query(db):
        db.create_function("exact_stems", 4, lambda t, a, h, b: _count_exact_stems(query_stems_set, t, a, h, b))
        db.create_function("body_stems", 1, lambda b: _count_exact_stems(query_stems_set, b))
        if warnings is not None and direction_ids is None:
            skipped = search_index.skipped_people(db)
            if skipped:
                warnings.append(people_warning(skipped))
        if not multi_term:
            return _unified_results(
                db, or_expr, limit, doc_types, direction_ids, name, history_clause,
                query_term_count=query_term_count, strict_pass=False, demote_originals=demote_originals,
            )
        strict_hits = _unified_results(
            db, and_expr, limit, doc_types, direction_ids, name, history_clause,
            query_term_count=query_term_count, strict_pass=True, demote_originals=demote_originals,
        )
        if match_mode == "all" or len(strict_hits) >= limit:
            return strict_hits[:limit]
        seen_paths = {hit["path"] for hit in strict_hits}
        fallback = _unified_results(
            db, or_expr, limit + len(seen_paths), doc_types, direction_ids, name, history_clause,
            query_term_count=query_term_count, strict_pass=False, demote_originals=demote_originals,
        )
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
    from ..core import archive_reader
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
    if parts[:2] == ["Archive", "Tasks"] and len(parts) >= 3 and suffix == ".md":
        return raw, "text"
    if parts[:2] in (["Sources", "Originals"], ["Sources", "Extracted"]) and len(parts) >= 3 and suffix in _READ_TEXT_EXTENSIONS:
        return raw, "text"
    if parts[:2] == ["Sources", "Arrivals"]:
        raise ValueError(
            "Файлы Sources/Arrivals/ содержат только служебные метаданные даты поступления; "
            "для чтения текста используйте originalPath/path в Sources/Originals/ или Inbox/."
        )
    raise ValueError(
        "Путь находится за пределами разрешённых разделов чтения "
        "(Directions/, Projects/, Notes/, Tasks/, Plans/, Reports/, People/, Inbox/, "
        "Sources/Originals/, Sources/Extracted/, Archive/ProjectHistory/, Archive/DirectionHistory/, Archive/Tasks/, "
        "Settings/Owner.md). Если это импортированный исходник, ищите его копию в "
        "Sources/Originals/ через vault_search(scopes=[\"original\"])."
    )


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


def read_lines(root: Path, path: str, start: int, end: int, *, numbered: bool = False) -> dict:
    """Safely read 1..200 lines from an allowed vault path or confirmed shared fact."""
    if type(start) is not int or type(end) is not int:
        raise ValueError("Укажите целые номера строк start и end.")
    if type(numbered) is not bool:
        raise ValueError("Укажите логическое значение для numbered.")
    if start < 1 or end < start or end - start + 1 > _MAX_READ_LINES:
        raise ValueError(f"Укажите диапазон от 1 до {_MAX_READ_LINES} строк, начиная с первой или позднее.")
    root_path = Path(root).expanduser()
    if root_path.is_symlink():
        raise ValueError("Путь к хранилищу не должен быть символической ссылкой.")
    resolved_root = root_path.resolve()
    if not resolved_root.is_dir():
        raise FileNotFoundError(f"Хранилище не найдено: {resolved_root}")
    relative_posix, category = _validate_read_path(path)
    target = storage.inside_vault(resolved_root, relative_posix)
    text = _read_regular_text(target, relative_posix)
    if category == "archive":
        from ..core import archive_reader
        lines = archive_reader.read_path(resolved_root, relative_posix)["raw"].splitlines()
    else:
        lines = text.splitlines()
    total = len(lines)
    if start > total:
        raise ValueError(f"В файле только {total} строк.")
    if category in ("owner", "people"):
        if start != end:
            raise ValueError("Для карточки человека или профиля владельца укажите одну строку (start == end).")
        from ..people.api import Teams
        link = Teams(resolved_root).link_fragment(PurePosixPath(relative_posix), start, end)
        if link is not None:
            rendered = f"{start}: {link}" if numbered else link
            return {"path": relative_posix, "start": start, "end": start, "totalLines": total, "text": rendered}
        if category == "people":
            from ..people.api import People
            for fact in People(resolved_root).shared_facts(skipped=lambda _: None):
                if relative_posix == fact["path"] and start == fact["cardLine"]:
                    rendered = f"{start}: {fact['text']}" if numbered else fact["text"]
                    return {"path": relative_posix, "start": start, "end": start, "totalLines": total,
                            "text": rendered}
        raise ValueError("Укажите одну подтверждённую общую строку карточки человека.")
    actual_end = min(end, total)
    slice_lines = lines[start - 1 : actual_end]
    rendered = (
        "\n".join(f"{num}: {line}" for num, line in enumerate(slice_lines, start))
        if numbered
        else "\n".join(slice_lines)
    )
    return {
        "path": relative_posix,
        "start": start,
        "end": actual_end,
        "totalLines": total,
        "text": rendered,
    }

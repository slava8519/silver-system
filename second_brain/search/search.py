"""Search the current Markdown files and return citations relative to the vault."""

from __future__ import annotations

import sqlite3
import unicodedata
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Iterable, Optional

from . import card_names, query_parser, search_index
from .candidate_visibility import register_line_filter
from .line_reader import MAX_READ_LINES as _MAX_READ_LINES, read_lines as read_lines
from .search_index import rebuild as rebuild
from .search_sections import visible_body_lines as visible_body_lines
from ..core.types import SearchHit
from ..core.storage import KINDS
from ..core.text_utils import word_stems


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


def _match_query(query: str, *, joiner: str = " OR ") -> str:
    if len(query) > 1000:
        raise ValueError("Сократите запрос до 1000 символов.")
    terms = list(dict.fromkeys(word_stems(query)))
    # Only alphanumeric tokens enter MATCH. Its operators are ordinary text here.
    return joiner.join(f'"{term}"*' for term in terms)


def refresh_index(root: Path) -> bool:
    """Bring the shared search index up to date; return whether it was rebuilt."""
    with search_index.current(Path(root).resolve()) as (_, rebuilt):
        return rebuilt


def _results(db: sqlite3.Connection, expression: str, limit: int, record_id: str | None,
             name: str, history: bool) -> list[dict[str, Any]]:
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
                  AND (d.type IN ('note','person') OR shared_line(d.path, l.line))
                  AND rank MATCH 'bm25(4,7,3,1)'
        )
        SELECT path, id, title, line AS start, line AS end, text FROM candidates WHERE position = 1
        ORDER BY exact_brief DESC, score, path LIMIT ?
    """, (name, name, expression, history, record_id, record_id, record_id, record_id, limit))
    return [dict(row) for row in rows]


def people_warning(paths: Iterable[str]) -> str:
    return "Проверьте разметку пропущенных карточек людей (" + ", ".join(paths) + ")."


def search(root: Path, query: str, limit: int = 5, *, record_id: Optional[str] = None, history: bool = False,
           warnings: list[str] | None = None) -> list[dict[str, Any]]:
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
    def read_results(db: sqlite3.Connection) -> list[dict[str, Any]]:
        register_line_filter(root, db)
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


def _shared_fragment(root: Path, relative: Path, start: int, end: int) -> str:
    result = read_lines(root, relative.as_posix(), start, end)
    if result["end"] != end:
        raise ValueError(f"В файле только {result['totalLines']} строк.")
    return str(result["text"])


def fragment(root: Path, path: str, start: int, end: int) -> str:
    """Read a note range or one explicitly scoped person, team or profile citation."""
    relative = Path(path)
    from ..core import archive_reader
    if archive_reader.archive_path(relative):
        return _shared_fragment(root, relative, start, end)
    if relative.as_posix() == "Settings/Owner.md" or relative.parts[:1] == ("People",):
        from ..people.api import Teams
        if ".." in relative.parts:
            raise ValueError("Нужен относительный путь к Markdown-файлу в области поиска.")
        link = Teams(root).link_fragment(relative, start, end)
        if link is not None:
            return str(link)
        from ..people.api import People
        if start == end and start > 0:
            for fact in People(root).shared_facts(skipped=lambda path: None):
                if relative.as_posix() == fact["path"] and start == fact["cardLine"]:
                    return str(fact["text"])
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
    if relative.parts[0] in ("Projects", "Directions"):
        return _shared_fragment(root, relative, start, end)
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


def _normalize_history_mode(history: object) -> str:
    if type(history) is bool:
        return "only" if history else "exclude"
    if isinstance(history, str) and history in HISTORY_MODES:
        return history
    raise ValueError("Укажите для history значение exclude, include, only или логическое значение.")


def _validate_filter_path(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Укажите непустой относительный путь для {label}.")
    raw = value.strip()
    if "\\" in raw or any(ord(c) < 32 for c in raw):
        raise ValueError(f"Некорректный путь для {label}.")
    if PureWindowsPath(raw).drive or PurePosixPath(raw).is_absolute():
        raise ValueError(f"Нужен относительный путь внутри хранилища для {label}.")
    parts = [p for p in raw.strip("/").split("/") if p]
    if not parts or any(part in (".", "..") or part.startswith(".") for part in parts):
        raise ValueError(f"Путь для {label} не должен содержать '.', '..' или скрытые папки.")
    return unicodedata.normalize("NFC", "/".join(parts))


class _Page:
    """Count the complete ordered stream, retaining only this page and compact identity keys."""

    def __init__(self, offset: int, limit: int, hits_per_file: int, include_snapshots: bool) -> None:
        self.offset = offset
        self.limit = limit
        self.hits_per_file = hits_per_file
        self.include_snapshots = include_snapshots
        self.total = 0
        self.rows: list[sqlite3.Row] = []
        self.originals: dict[tuple[str, int], int] = {}
        self.documents: dict[int, set[int]] = {}

    def add(self, rows: Iterable[sqlite3.Row], *, merging: bool) -> None:
        pass_start = self.total
        for row in rows:
            if merging:
                # The two SQL passes have their own per-document windows. A strict hit
                # consumes a slot before any partial matches are considered.
                seen = self.documents.setdefault(row["doc_key"], set())
                if len(seen) >= self.hits_per_file or row["line"] in seen:
                    continue
                seen.add(row["line"])
            revision = row["original_revision"]
            if revision and not self.include_snapshots:
                key = (revision, row["line"])
                position = self.originals.setdefault(key, self.total)
                if position < self.total:
                    # Keep the first rank, but show an equally relevant readable import
                    # path in place of its hash-named copy, even across a page boundary.
                    index = position - self.offset
                    if position >= pass_start and 0 <= index < len(self.rows) and row["imported"]:
                        old = self.rows[index]
                        if not old["imported"] and row["score"] >= old["score"] - 0.5:
                            self.rows[index] = row
                    continue
            if self.offset <= self.total < self.offset + self.limit:
                self.rows.append(row)
            self.total += 1

    def result(self, db: sqlite3.Connection) -> dict[str, Any]:
        # Retrieve large text only for the selected rows, within the same read transaction.
        hits: list[SearchHit] = []
        if self.rows:
            keys = [row["line_key"] for row in self.rows]
            detail = {r["key"]: r for r in db.execute(f"""
                SELECT l.key, l.text, d.path, d.id, d.type, d.title
                FROM lines l JOIN documents d ON d.key=l.document
                WHERE l.key IN ({",".join("?" for _ in keys)})
            """, keys)}
            for row in self.rows:
                item = detail[row["line_key"]]
                hits.append({
                    "path": item["path"], "id": item["id"], "type": item["type"], "title": item["title"],
                    "direction": row["direction"], "start": row["line"], "end": row["line"],
                    "text": item["text"], "score": round(max(float(row["score"]), 0.000001), 6),
                })
        return {
            "items": hits, "total": len(hits), "totalMatching": self.total, "offset": self.offset,
            "truncated": self.offset + len(hits) < self.total,
        }


def _unified_results(
    db: sqlite3.Connection,
    expression: str,
    doc_types: tuple[str, ...],
    direction_ids: tuple[str, ...] | None,
    name: str,
    history_clause: str,
    *,
    strict_pass: bool = False,
    demote_originals: bool = True,
    path_filter: str | None = None,
    path_prefix: str | None = None,
    hits_per_file: int = 1,
    include_snapshots: bool = False,
    separate_cards: bool = False,
) -> sqlite3.Cursor:
    db.row_factory = sqlite3.Row
    placeholders = ",".join("?" for _ in doc_types)
    extra_clauses: list[str] = []
    extra_params: list[Any] = []
    if separate_cards:
        # A match on the document title or alias alone must not pick an unrelated source line.
        extra_clauses.append("""(d.type NOT IN ('note','direction','project') OR
                             (l.kind IS NOT 'title' AND bm25(fragments, 0.0, 0.0, 0.0, 1.0) < 0.0))""")
    if not include_snapshots:
        extra_clauses.append("(d.type != 'original' OR d.is_snapshot = 0)")
    if path_filter is not None:
        extra_clauses.append("nfc(d.path) = ?")
        extra_params.append(path_filter)
    elif path_prefix is not None:
        extra_clauses.append("instr(nfc(d.path), ?) = 1")
        extra_params.append(path_prefix + "/")
    extra_sql = (" AND " + " AND ".join(extra_clauses)) if extra_clauses else ""

    if direction_ids is None:
        dir_clause = "1"
    else:
        # A long selection must not exhaust SQLite's bound-parameter budget.
        db.create_function("in_direction", 1, frozenset(direction_ids).__contains__)
        dir_clause = "(in_direction(resolved_direction) OR (type = 'direction' AND in_direction(id)))"
    demote_flag = 1 if demote_originals else 0
    if strict_pass:
        score_expr = """
            (CASE WHEN exact_brief THEN 100.0 ELSE 0.0 END)
            + (CASE
                WHEN exact_full THEN (CASE WHEN is_orig AND ? THEN 75.0 ELSE 100.0 END)
                ELSE (CASE WHEN is_orig AND ? THEN 20.0 + 10.0 * exact_hits ELSE 30.0 + 15.0 * exact_hits END)
              END)
            + (CASE WHEN body_hit THEN 5.0 ELSE 0.0 END)
            + (-raw_rank)
        """
        score_params: tuple[Any, ...] = (demote_flag, demote_flag)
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
    return db.execute(f"""
        WITH candidates AS (
            SELECT d.key AS doc_key, l.key AS line_key, d.path, d.id, d.type,
                   CASE WHEN d.type = 'original' THEN d.revision END AS original_revision,
                   COALESCE(
                       l.direction,
                       d.direction,
                       CASE WHEN d.type IN ('task', 'task_history') AND d.project_id IS NOT NULL THEN
                           (SELECT p.direction FROM documents p WHERE p.id = d.project_id AND p.type = 'project' LIMIT 1)
                       END
                   ) AS resolved_direction,
                   l.line,
                   bm25(fragments, 4.0, 7.0, 1.5, 2.0) AS raw_rank,
                   (bm25(fragments, 0.0, 0.0, 0.0, 1.0) < 0.0) AS body_hit,
                   exact_stems(d.title, d.alias_terms, l.heading, l.text) AS exact_hits,
                   exact_full_fn(d.title, d.alias_terms, l.heading, l.text) AS exact_full,
                   body_stems(l.text) AS body_exact,
                   (d.type = 'original') AS is_orig,
                   (l.brief AND instr(d.brief_names, ?) > 0) AS exact_brief
            FROM fragments
            JOIN lines l ON l.key = fragments.rowid
            JOIN documents d ON d.key = l.document
            WHERE fragments MATCH ?
              AND {history_clause}
              AND d.type IN ({placeholders})
              {extra_sql}
              AND ((d.type NOT IN ('project','direction','project_history','direction_history','task','task_history')
                   AND d.path NOT GLOB 'Reports/*') OR shared_line(d.path, l.line))
        ),
        filtered AS (
            SELECT doc_key, line_key, path, original_revision, resolved_direction, line,
                   raw_rank, body_hit, exact_hits, exact_full, is_orig, exact_brief,
                   row_number() OVER (
                       PARTITION BY doc_key
                       ORDER BY exact_brief DESC, exact_full DESC, body_exact DESC, body_hit DESC,
                                exact_hits DESC, raw_rank ASC, line ASC
                   ) AS position
            FROM candidates
            WHERE {dir_clause}
        )
        SELECT doc_key, line_key, original_revision, resolved_direction AS direction, line,
               instr(path, 'Sources/Originals/Import/') = 1 AS imported, ({score_expr}) AS score
        FROM filtered
        WHERE position <= ?
        ORDER BY score DESC, path ASC, line ASC, line_key ASC
    """, (name, expression, *doc_types, *extra_params, *score_params, hits_per_file))


def _validate_unified_args(
    query: Any,
    limit: Any,
    offset: Any,
    scopes: Any,
    direction: Optional[str],
    directions: Any,
    history: Any,
    match_mode: Any,
    path: Optional[str],
    path_prefix: Optional[str],
    hits_per_file: Any,
    include_snapshots: Any,
) -> tuple[str, tuple[str, ...] | None, tuple[str, ...], bool, str | None, str | None]:
    if not isinstance(query, str):
        raise ValueError("Укажите текстовый поисковый запрос.")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Количество результатов должно быть от 1 до 100.")
    if type(offset) is not int or offset < 0:
        raise ValueError("Смещение offset должно быть целым неотрицательным числом.")
    if type(hits_per_file) is not int or not 1 <= hits_per_file <= 10:
        raise ValueError("Параметр hits_per_file должен быть целым числом от 1 до 10.")
    if type(include_snapshots) is not bool:
        raise ValueError("Укажите логическое значение для include_snapshots.")
    history_mode = _normalize_history_mode(history)
    if not isinstance(match_mode, str) or match_mode not in MATCH_MODES:
        raise ValueError("Укажите для match_mode значение any или all.")
    if direction is not None and directions is not None:
        raise ValueError("Укажите либо direction, либо directions, но не оба сразу.")
    if path is not None and path_prefix is not None:
        raise ValueError("Укажите либо path, либо path_prefix, но не оба сразу.")
    norm_path = _validate_filter_path(path, "path") if path is not None else None
    norm_prefix = _validate_filter_path(path_prefix, "path_prefix") if path_prefix is not None else None
    direction_ids: tuple[str, ...] | None = None
    if direction is not None:
        if not isinstance(direction, str) or not direction.strip():
            raise ValueError("Укажите непустой ID направления.")
        direction_ids = (direction,)
    elif directions is not None:
        if (isinstance(directions, (str, bytes)) or not isinstance(directions, (list, tuple, set, frozenset))
                or not directions or not all(isinstance(d, str) and d.strip() for d in directions)):
            raise ValueError("Укажите непустой список ID направлений.")
        direction_ids = tuple(dict.fromkeys(directions))
    selected_scopes: tuple[str, ...] | None = None
    if scopes is not None:
        if isinstance(scopes, (str, bytes)):
            raise ValueError("Передайте список областей поиска.")
        selected_scopes = tuple(dict.fromkeys(scopes))
        unknown = [scope for scope in selected_scopes if scope not in _SCOPE_TYPES]
        if unknown:
            raise ValueError(f"Неизвестная область поиска: {', '.join(map(str, unknown))}.")
    if selected_scopes is None:
        doc_types = tuple(dict.fromkeys(t for scope in UNIFIED_SCOPES for t in _SCOPE_TYPES[scope]))
    else:
        doc_types = tuple(dict.fromkeys(t for scope in selected_scopes for t in _SCOPE_TYPES[scope]))
    demote_originals = selected_scopes != ("original",) and norm_path is None
    history_scopes = {"project_history", "direction_history"}
    if history_mode == "only":
        history_clause = "l.history = 1"
    elif history_mode == "include":
        history_clause = "1"
    elif selected_scopes is not None and (set(selected_scopes) & history_scopes) and set(selected_scopes) != set(UNIFIED_SCOPES):
        history_clause = "(l.history = 0 OR d.type IN ('project_history', 'direction_history'))"
    else:
        history_clause = "l.history = 0"
    return history_clause, direction_ids, doc_types, demote_originals, norm_path, norm_prefix


def unified_search_page(
    root: Path,
    query: str,
    *,
    limit: int = 10,
    offset: int = 0,
    scopes: Any = None,
    direction: Optional[str] = None,
    directions: Any = None,
    history: Any = "exclude",
    match_mode: str = "any",
    path: Optional[str] = None,
    path_prefix: Optional[str] = None,
    hits_per_file: int = 1,
    include_snapshots: bool = False,
    warnings: Any = None,
    separate_cards: bool = False,
) -> dict[str, Any]:
    """Search across all indexed vault scopes and return a paginated result with totalMatching."""
    history_clause, direction_ids, doc_types, demote_originals, norm_path, norm_prefix = _validate_unified_args(
        query, limit, offset, scopes, direction, directions, history, match_mode,
        path, path_prefix, hits_per_file, include_snapshots,
    )
    if not doc_types:
        return {"items": [], "total": 0, "totalMatching": 0, "offset": offset, "truncated": False,
                **({"cards": []} if separate_cards else {})}
    parsed = query_parser.parse_query(query)
    if not parsed.strict_expr and not separate_cards:
        return {"items": [], "total": 0, "totalMatching": 0, "offset": offset, "truncated": False}

    root = Path(root).expanduser().resolve()
    name = "\x1f" + " ".join(parsed.all_terms) + "\x1f"
    scorer = query_parser.compile_scorer(parsed)

    def run_query(db: sqlite3.Connection) -> dict[str, Any]:
        last_key: tuple[str, ...] | None = None
        last_score = (0, False)

        def score_row(title: str, aliases: str, heading: str, body: str) -> tuple[int, bool]:
            nonlocal last_key, last_score
            key = (title, aliases, heading, body)
            if last_key != key:
                last_key = key
                last_score = scorer(key)
            return last_score

        register_line_filter(root, db)
        db.create_function("exact_stems", 4, lambda *args: score_row(*args)[0])
        db.create_function("exact_full_fn", 4, lambda *args: int(score_row(*args)[1]))
        db.create_function("body_stems", 1, lambda b: scorer((b,))[0])
        db.create_function("nfc", 1, lambda s: unicodedata.normalize("NFC", s) if isinstance(s, str) else s)
        if warnings is not None and direction_ids is None:
            skipped = search_index.skipped_people(db)
            if skipped:
                warnings.append(people_warning(skipped))
        def fetch(expr: str, *, strict: bool) -> sqlite3.Cursor:
            return _unified_results(
                db,
                expr,
                doc_types,
                direction_ids,
                name,
                history_clause,
                strict_pass=strict,
                demote_originals=demote_originals,
                path_filter=norm_path,
                path_prefix=norm_prefix,
                hits_per_file=hits_per_file,
                include_snapshots=include_snapshots,
                separate_cards=separate_cards,
            )

        page = _Page(offset, limit, hits_per_file, include_snapshots)
        fallback = parsed.multi_term and match_mode == "any"
        if parsed.strict_expr:
            page.add(fetch(parsed.strict_expr, strict=parsed.multi_term), merging=fallback)
            if fallback and not (parsed.has_or and page.total):
                page.add(fetch(parsed.fallback_expr, strict=False), merging=True)
        result = page.result(db)
        if separate_cards:
            result["cards"] = card_names.matching_cards(
                db, query, doc_types, limit, parsed=parsed,
                directions=direction_ids, path=norm_path, prefix=norm_prefix,
            )
            card_names.add_hit_revisions(root, db, result["items"])
        return result

    try:
        with search_index.unified_current(root) as (db, _):
            return run_query(db)
    except sqlite3.DatabaseError:
        search_index.unified_rebuild(root)
    with search_index.unified_current(root) as (db, _):
        return run_query(db)


def unified_search(
    root: Path,
    query: str,
    *,
    limit: int = 10,
    offset: int = 0,
    scopes: Any = None,
    direction: Optional[str] = None,
    directions: Any = None,
    history: Any = "exclude",
    match_mode: str = "any",
    path: Optional[str] = None,
    path_prefix: Optional[str] = None,
    hits_per_file: int = 1,
    include_snapshots: bool = False,
    warnings: Any = None,
) -> list[dict[str, Any]]:
    """Search across all indexed vault scopes with line-level citations."""
    page = unified_search_page(
        root,
        query,
        limit=limit,
        offset=offset,
        scopes=scopes,
        direction=direction,
        directions=directions,
        history=history,
        match_mode=match_mode,
        path=path,
        path_prefix=path_prefix,
        hits_per_file=hits_per_file,
        include_snapshots=include_snapshots,
        warnings=warnings,
    )
    items: list[dict[str, Any]] = page["items"]
    return items

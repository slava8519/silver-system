"""HTTP adapters for intake/people reads, source document views, guides, and static assets."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
from html import escape
import mimetypes
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import parse_qs, urlsplit, quote, unquote

from . import report_web, web_language
from ...core import api as core, evidence
from ...core.citations import line_ref
from .guide_web import handbook
from .source_html import render_source_lines
from ...inbox.api import Batch, CardQuestions, Inbox, Routing
from ...people.api import People, list_people
from ...planning.api import Gantt, Planning, Schedule, redact_task
from ...reports.api import read_issue_source
from ...search.api import WorkspaceQuery, visible_body_lines

STATIC_ASSET_EXTENSIONS = frozenset({".css", ".js", ".jpg", ".jpeg", ".webp", ".png", ".svg", ".ico", ".woff2"})
STATIC_CACHE_CONTROL = "private, max-age=300"


def text_choice(language: str, russian: str, english: str) -> str:
    return english if language == "en" else russian


def etag_matches(header_value: str | None, etag: str) -> bool:
    if not header_value or not etag:
        return False
    for candidate in header_value.split(","):
        token = candidate.strip()
        if token == "*":
            return True
        if token.startswith("W/"):
            token = token[2:].strip()
        if token == etag:
            return True
    return False


def source_document_html(
    title: str,
    content: str,
    back: str,
    label: str,
    *,
    request_path: str,
    language: str,
) -> bytes:
    brand = text_choice(language, "Второй мозг", "Second Brain")
    switch = web_language.switch_link(request_path, language)
    return (
        f"""<!doctype html>
<html lang="{language}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#fdfdfc">
<title>{escape(title)} · {brand}</title><link rel="icon" href="/shared/mark.svg"><script src="/theme-init.js"></script>
<link rel="stylesheet" href="/tokens.css"><link rel="stylesheet" href="/base.css">
<script type="module" src="/language-switch.js"></script></head>
<body><main><p><a class="back-link" href="{escape(back, quote=True)}">← {escape(label)}</a> · {switch}</p>
<article class="panel"><h1 class="panel-heading">{escape(title)}</h1>{content}</article></main></body></html>""".encode()
    )


def intake_or_people_route(
    root: Path,
    people: People,
    path: str,
    params: Mapping[str, str],
    *,
    request_path: str,
    language: str,
    original_path_decoded: bool = False,
) -> tuple[int, Any, str, str | None] | None:
    if path == "/api/inbox":
        unresolved = [row for row in Batch(root).triage() if row["status"] in {"open", "damaged", "stale"}]
        technical = sum(
            (row.get("triageKind") == "technical" if "triageKind" in row else row.get("reasonCode") is not None)
            for row in unresolved
        )
        return (
            200,
            {
                "items": Inbox(root).list_items(),
                "triageOpen": len(unresolved) - technical,
                "technicalOpen": technical,
            },
            "application/json; charset=utf-8",
            None,
        )
    if path in ("/api/inbox/triage", "/api/inbox/rules"):
        limit, offset = int(params.get("limit", 10)), int(params.get("offset", 0))
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("Укажите от 1 до 100 записей и неотрицательное смещение.")
        if path.endswith("/rules"):
            result = core.page(Routing(root).rules(), limit, offset)
        elif params.get("resolved") == "1":
            result = core.page(CardQuestions(root).items(resolved=True), limit, offset)
        else:
            result = core.page(Batch(root).triage(), limit, offset)
            count = CardQuestions(root).resolved_count()
            if count:
                result.update(resolvedTotal=count)
        return 200, result, "application/json; charset=utf-8", None
    if path == "/api/inbox/preview":
        payload = Inbox(root).preview(params.get("path", ""), int(params.get("start", 1)), int(params.get("limit", 30)))
        return 200, payload, "application/json; charset=utf-8", None
    if path == "/api/people":
        payload = list_people(
            root,
            match=params.get("match", ""),
            direction_id=params.get("direction"),
            team_id=params.get("teamId") or None,
            subtree=params.get("subtree") in ("1", "true"),
            placement=params.get("placement") or None,
            status=params.get("status") or "active",
            leads_only=params.get("leadsOnly") in ("1", "true"),
            limit=int(params.get("limit", 20)),
            offset=int(params.get("offset", 0)),
        )
        return 200, payload, "application/json; charset=utf-8", None
    if path == "/api/person":
        card = people.detail(params.get("id", ""), personal=params.get("personal") == "1")
        if "direction" in params:
            card["facts"] = [f for f in card["facts"] if f["direction"] == params["direction"]]
            card["sharedSummary"] = People.shared_summary(card["facts"])
        return 200, card, "application/json; charset=utf-8", None
    if path.startswith("/evidence/"):
        parts = path.strip("/").split("/")
        if len(parts) != 3:
            raise FileNotFoundError()
        _, person_id, fact_id = parts
        personal = params.get("personal") == "1"
        source = Inbox(root).fact_evidence(person_id, fact_id, personal)
        back = "/#person/" + quote(person_id, safe="") + ("?personal=1" if personal else "")
        content = (
            f'<p class="source-path">{escape(source["path"])}</p>'
            f'<p>{text_choice(language, "Строка", "Line")} {source["start"]} · '
            f'{text_choice(language, "подтверждённая цитата", "verified quotation")}</p>'
            f'<div class="source-line highlight"><code>{escape(source["text"])}</code></div>'
        )
        doc = source_document_html(
            text_choice(language, "Источник факта", "Source of this fact"),
            content,
            back,
            text_choice(language, "Карточка человека", "Person card"),
            request_path=request_path,
            language=language,
        )
        return 200, doc, "text/html; charset=utf-8", None
    if path.startswith("/attachment/"):
        archived, raw = Inbox(root).attachment(path[len("/attachment/"):])
        return 200, raw, "application/octet-stream", archived.name
    if path.startswith("/original/"):
        source_id = path[len("/original/"):]
        start = max(1, int(params.get("start", 1)))
        rel_param = params.get("path")
        if not source_id and rel_param:
            # HTTP query parameters have already passed through parse_qs. A
            # literal "%20" in a filename must not resolve to a different file.
            rel_clean = rel_param if original_path_decoded else unquote(rel_param)
            if not evidence.is_original_path(rel_clean):
                raise ValueError("Укажите сохранённый текст в Sources/Originals/ или Sources/Extracted/.")
            all_lines = evidence.original_lines(root, PurePosixPath(rel_clean))
            total_lines = len(all_lines)
            page_slice = [
                {"n": n, "text": all_lines[n - 1]}
                for n in range(start, min(total_lines + 1, start + 30))
            ]
            original: dict[str, Any] = {"path": rel_clean, "lines": page_slice, "total": total_lines}
            query_prefix = f"path={quote(rel_clean, safe='/')}&"
        else:
            original = Inbox(root).original(source_id, start=start, limit=30)
            query_prefix = ""
        rows = render_source_lines(
            ((line["n"], line["text"]) for line in original["lines"]),
            include_range=False,
            wrap_container=False,
        )
        pages = []
        for number, label in (
            (max(1, start - 30), text_choice(language, "Предыдущие строки", "Previous lines")),
            (start + 30, text_choice(language, "Следующие строки", "Next lines")),
        ):
            if number != start and number <= original["total"]:
                pages.append(f'<a href="?{query_prefix}start={number}">{label}</a>')
        origin = ""
        if "attachmentId" in original:
            origin = (
                f'<p><a href="/attachment/{original["attachmentId"]}" download>'
                f'{text_choice(language, "Скачать исходное вложение", "Download original attachment")}</a></p>'
            )
        content = f'<p class="source-path">{escape(original["path"])}</p>{origin}{rows}<p>{" · ".join(pages)}</p>'
        doc = source_document_html(
            text_choice(language, "Сохранённый оригинал", "Archived original"),
            content,
            "/#inbox",
            text_choice(language, "Входящие", "Inbox"),
            request_path=request_path,
            language=language,
        )
        return 200, doc, "text/html; charset=utf-8", None
    return None


def show_source_document(
    root: Path,
    reader: WorkspaceQuery,
    record_id: str,
    params: Mapping[str, list[str]],
    *,
    request_path: str,
    language: str,
) -> tuple[int, bytes, str]:
    back = "/#overview"
    label = text_choice(language, "Обзор хранилища", "Vault overview")
    try:
        num_str = params.get("line", [""])[0]
        number: int | None = int(num_str) if num_str.isdecimal() else None
        ref = params.get("ref", [None])[0]
        kind = params.get("kind", [None])[0]
        source: Mapping[str, Any]
        record: Mapping[str, Any]
        if kind in ("snapshot", "dependency"):
            source = Gantt(root).row_source(kind, record_id, params.get("member", [""])[0] or "")
            record = source
            visible: Any = [(source["start"], source["text"])]
        elif kind == "task":
            path, raw, record, _ = Planning(root).find("task", record_id)
            state = params.get("state", [None])[0] == "1"
            if state:
                state_raw = core.read_bytes(root, "task", record["id"])
                if state_raw is None:
                    raise FileNotFoundError("Файл состояния работы не найден.")
                path = core.state_path(root, "task", record["id"])
                lines = state_raw.decode("utf-8").splitlines()
            else:
                visible_task = redact_task(root, {**record, "raw": raw.decode("utf-8")})
                lines = visible_task["raw"].splitlines()
            if not number or not ref:
                raise ValueError("Для источника работы нужны строка и её отпечаток.")
            if number > len(lines) or line_ref(lines[number - 1]) != ref:
                matches = [i for i, text in enumerate(lines, 1) if line_ref(text) == ref]
                if len(matches) != 1:
                    raise core.ConflictError("Строка работы изменилась. Обновите обзор.")
                number = matches[0]
            if state:
                # The weekly report links only to a currently visible completion reason.
                # A suitable hash alone does not grant access to arbitrary state lines.
                reasons = {'"reason": ' + json.dumps(change["reason"], ensure_ascii=False)
                           for change in Schedule(root).history(record_id)
                           if change["field"] == "completed" and change.get("reason")}
                if lines[number - 1].strip().removesuffix(",") not in reasons:
                    raise core.ConflictError("Основание завершения недоступно.")
            source = {"start": number, "path": path.relative_to(root).as_posix()}
            visible = [(number, lines[number - 1])]
        else:
            record, source = reader.open_citation({
                "id": record_id,
                "line": number,
                "ref": ref,
                "section": params.get("section", [None])[0],
                "archivePlan": params.get("archivePlan", [None])[0],
            })
            if source["start"] < record["body_start"]:
                visible = ((item["n"], item["text"]) for item in source["lines"])
            else:
                cited = {item["n"]: item["text"] for item in source["lines"]}
                visible = ((n, cited.get(n, text)) for n, text in visible_body_lines(record))
    except (ValueError, OSError) as error:
        message = str(error) if isinstance(error, ValueError) else "Исходный файл больше не доступен."
        if language == "en":
            message = web_language.english_message(message)
        document = source_document_html(
            text_choice(language, "Не удалось открыть источник", "Could not open the source"),
            f"<p>{escape(message)}</p>",
            back,
            label,
            request_path=request_path,
            language=language,
        )
        return (409 if isinstance(error, core.ConflictError) else 404), document, "text/html; charset=utf-8"

    content = (
        f'<p class="source-path">{escape(source["path"])}</p>'
        + render_source_lines(visible, cited_line=source["start"], language=language)
    )
    if source.get("section") and not params.get("section"):
        content = (
            text_choice(
                language,
                "<p>В прежней ссылке исходный раздел не записан. Сверьте совпавшую строку с заголовком.</p>",
                "<p>This older link has no section. Check the matching line against its heading.</p>",
            )
            + content
        )
    if "evidenceHref" in source:
        if source["evidence"].get("available") is False:
            content += (
                text_choice(
                    language,
                    '<p>Оригинал требует сверки. Сохранённая цитата — ',
                    '<p>Check the original against this saved quotation: ',
                )
                + escape(source["evidence"]["quote"])
                + "</p>"
            )
        content += f'<p><a href="{escape(source["evidenceHref"], quote=True)}">{text_choice(language, "Сверить с оригиналом", "Check the original")}</a></p>'
    document = source_document_html(record["title"], content, back, label, request_path=request_path, language=language)
    return 200, document, "text/html; charset=utf-8"


def report_source_document(
    root: Path,
    identifier: str,
    index: int,
    *,
    request_path: str,
    language: str,
) -> tuple[int, bytes, str]:
    source = read_issue_source(root, identifier, index)
    back = "/#reports/issue?id=" + quote(identifier, safe="")
    document = source_document_html(
        text_choice(language, "Источник отчёта", "Report source"),
        report_web.source_html(source, language),
        back,
        text_choice(language, "Выпуск отчёта", "Report issue"),
        request_path=request_path,
        language=language,
    )
    return 200, document, "text/html; charset=utf-8"


def guide_document(page: str, *, request_path: str, language: str) -> tuple[int, bytes, str]:
    html = handbook(page, language, request_path)
    return 200, html.encode(), "text/html; charset=utf-8"


def resolve_static_response(
    web_dir: Path,
    path: str,
    request_path: str,
    if_none_match: str | None,
    *,
    language: str,
) -> tuple[tuple[int, bytes, str, str, str | None] | None, str]:
    relative = Path(unquote(path.lstrip("/")) or "workspace.html")
    effective_language = language
    if relative.parts[:1] == ("en",):
        if not (relative.suffix in ("", ".html") and parse_qs(urlsplit(request_path).query).get("lang") == ["ru"]):
            effective_language = "en"
        relative = Path(*relative.parts[1:]) if len(relative.parts) > 1 else Path("workspace.html")
    if relative.parts and all(not p.startswith(".") for p in relative.parts):
        file = (web_dir / relative).resolve()
        suffix = file.suffix.lower()
        if web_dir in file.parents and file.is_file() and (suffix == ".html" or suffix in STATIC_ASSET_EXTENSIONS):
            if suffix == ".html":
                html = file.read_text(encoding="utf-8")
                if len(relative.parts) == 1:
                    html = web_language.translate_html(relative.name, html, effective_language)
                if effective_language == "en":
                    html = html.replace('type="module" src="/', 'type="module" src="/en/')
                html = web_language.page_controls(html, request_path, effective_language)
                return (200, html.encode(), "text/html; charset=utf-8", "no-store", None), effective_language
            raw = file.read_bytes()
            etag = f'"{hashlib.sha256(raw).hexdigest()[:16]}"'
            if etag_matches(if_none_match, etag):
                return (304, b"", "", STATIC_CACHE_CONTROL, etag), effective_language
            content_type = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            return (200, raw, content_type, STATIC_CACHE_CONTROL, etag), effective_language
    return None, effective_language

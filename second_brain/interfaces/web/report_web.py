"""HTTP arguments and the cited Markdown fragment for the reports workspace."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from html import escape
from pathlib import Path
from typing import Any, cast

from .source_html import render_source_lines


def _fields(data: Mapping[str, Any], required: Collection[str] = (), optional: Collection[str] = ()) -> None:
    if set(required) - data.keys() or data.keys() - set(required) - set(optional):
        raise ValueError("Проверьте обязательные и дополнительные поля запроса к отчётам.")


def _page(data: Mapping[str, Any]) -> dict[str, int]:
    limit, offset = int(data.get("limit", 20)), int(data.get("offset", 0))
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("Укажите от 1 до 100 записей и неотрицательное смещение.")
    return {"limit": limit, "offset": offset}


def read(root: Path, name: str, data: Mapping[str, Any], *, language: str | None = None) -> dict[str, Any]:
    from ...reports import api as reports

    if name == "issue-request":
        _fields(data, ("requestId",))
        return cast("dict[str, Any]", reports.issue_request(root, data["requestId"]))
    if name == "issues":
        _fields(data, optional=("limit", "offset", "seriesId", "match", "status"))
        return cast("dict[str, Any]", reports.list_issues(
            root, series_id=data.get("seriesId"), match=data.get("match"), status=data.get("status"), **_page(data)
        ))
    if name == "issue":
        _fields(data, ("id",))
        return cast("dict[str, Any]", reports.get_issue(root, data["id"]))
    if name == "templates":
        _fields(data, optional=("limit", "offset", "origin", "match"))
        return cast("dict[str, Any]", reports.list_templates(
            root, origin=data.get("origin"), match=data.get("match"), language=language, **_page(data)
        ))
    if name == "template":
        _fields(data, ("id",), ("version",))
        version = int(data["version"]) if "version" in data else None
        return cast("dict[str, Any]", reports.get_template(root, data["id"], version=version, language=language))
    if name == "series" and "id" in data:
        _fields(data, ("id",))
        return cast("dict[str, Any]", reports.get_series(root, data["id"]))
    if name == "series":
        _fields(data, optional=("limit", "offset", "dueOn"))
        return cast("dict[str, Any]", reports.list_series(root, due_on=data.get("dueOn"), **_page(data)))
    raise FileNotFoundError()


def write(root: Path, name: str, data: Mapping[str, Any], *, language: str | None = None) -> dict[str, Any]:
    from ...reports import api as reports

    if name == "template":
        _fields(data, ("title", "audience", "guidance", "body"), ("id", "revision", "requestId"))
        return cast("dict[str, Any]", reports.save_template(
            root, title=data["title"], audience=data["audience"], guidance=data["guidance"],
            body=data["body"], id=data.get("id"), revision=data.get("revision"),
            request_id=data.get("requestId"), language=language,
        ))
    if name == "series":
        _fields(data, ("title", "templateId", "cadence", "start"), ("requestId",))
        return cast("dict[str, Any]", reports.create_series(
            root, title=data["title"], template_id=data["templateId"], cadence=data["cadence"],
            start=data["start"], request_id=data.get("requestId"), language=language,
        ))
    if name == "finalize":
        _fields(data, ("id", "revision"), ("reviewedUnavailable",))
        return cast("dict[str, Any]", reports.finalize_issue(
            root, data["id"], revision=data["revision"], reviewed_unavailable=data.get("reviewedUnavailable")
        ))
    if name == "edit":
        _fields(data, ("id", "revision", "body"), ("sources",))
        return cast("dict[str, Any]", reports.edit_issue(
            root, data["id"], revision=data["revision"], body=data["body"], sources=data.get("sources")
        ))
    if name == "issue":
        _fields(data, ("title", "templateId", "templateVersion", "body"),
                ("sources", "seriesId", "start", "end", "asOf", "requestId", "templateRevision", "draft", "draftAttempt", "retryRevision"))
        return cast("dict[str, Any]", reports.save_issue(
            root, title=data["title"], template_id=data["templateId"],
            template_version=data["templateVersion"], body=data["body"], sources=data.get("sources"),
            template_revision=data.get("templateRevision"),
            series_id=data.get("seriesId"), start=data.get("start"), end=data.get("end"),
            as_of=data.get("asOf"), draft=data.get("draft", False),
            request_id=data.get("requestId"), draft_attempt=data.get("draftAttempt"),
            retry_revision=data.get("retryRevision"), language=language,
        ))
    raise FileNotFoundError()


def source_html(source: Mapping[str, Any], language: str = "ru") -> str:
    content = f'<p class="source-path">{escape(source["path"])}</p>'
    if source.get("sectionTitle"):
        content += f'<p>{escape(source["sectionTitle"])}</p>'
    if source.get("claim"):
        content += f'<p>{escape(source["claim"])}</p>'
    if not source["available"]:
        message = ("The current file no longer confirms this line. The report retains the original quotation."
                   if language == "en" else "Не удалось подтвердить строку в текущем файле. В выпуске сохранена цитата.")
        return (content + f"<p>{message}</p>"
                + f'<blockquote>{escape(source["quote"])}</blockquote>')
    return content + render_source_lines(
        ((row["n"], row["text"]) for row in source["lines"]),
        cited_line=source["line"],
        language=language,
    )

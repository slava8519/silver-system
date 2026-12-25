"""Language selection for local browser pages and their requests."""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
from html import escape
from http.cookies import CookieError, SimpleCookie
import json
from pathlib import Path
import re
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit

from .html_en import translate_html as translate_html

LANGUAGES = ("ru", "en")
_SLOT = re.compile(r"(\{\d+\})")


class _HeaderLookup(Protocol):
    def get(self, name: str, failobj: Any = None) -> Any: ...


@lru_cache(maxsize=1)
def _diagnostics() -> tuple[dict[str, str], list[tuple[str, re.Pattern[str], str]]]:
    entries: dict[str, str] = json.loads((Path(__file__).resolve().parents[2] / "web-messages.en.json").read_text(encoding="utf-8"))
    patterns: list[tuple[str, re.Pattern[str], str]] = []
    for template, translation in entries.items():
        parts = _SLOT.split(template)
        if len(parts) > 1:
            pattern = "".join("(.*?)" if _SLOT.fullmatch(p) else re.escape(p) for p in parts)
            patterns.append((parts[0], re.compile(pattern, re.DOTALL), translation))
    # Prefer the most specific prefix over a generic "field: value" message.
    patterns.sort(key=lambda entry: (len(entry[0]), len(entry[1].pattern)), reverse=True)
    return entries, patterns


def english_message(message: str) -> str:
    """Translate a program diagnostic while preserving interpolated record data."""
    if not message or not re.search("[А-Яа-яЁё]", message):
        return message
    entries, patterns = _diagnostics()
    if message in entries:
        return entries[message]
    if len(message) < 4000:
        for prefix, pattern, translation in patterns:
            if message.startswith(prefix):
                matched = pattern.fullmatch(message)
                if matched:
                    return _SLOT.sub(lambda m: matched[int(m[0][1:-1]) + 1], translation)
    return message


def _warning(item: Any) -> Any:
    if isinstance(item, str):
        return english_message(item)
    if isinstance(item, dict) and isinstance(item.get("message"), str):
        return {**item, "message": english_message(item["message"])}
    return item


def _translate_op(op: Any) -> Any:
    if not isinstance(op, dict):
        return op
    out = dict(op)
    if out.get("targetId") == "[скрыто]":
        out["targetId"] = "[redacted]"
    summary = out.get("summary")
    if isinstance(summary, dict) and isinstance(summary.get("label"), str):
        out["summary"] = {**summary, "label": english_message(summary["label"])}
    entries = out.get("entries")
    if isinstance(entries, list):
        translated_entries = []
        for entry in entries:
            if not isinstance(entry, dict):
                translated_entries.append(entry)
                continue
            item = dict(entry)
            if item.get("relPath") == "[скрытый путь]":
                item["relPath"] = "[redacted path]"
            if item.get("pairedPath") == "[скрытый путь]":
                item["pairedPath"] = "[redacted path]"
            if item.get("recordId") == "[скрыто]":
                item["recordId"] = "[redacted]"
            translated_entries.append(item)
        out["entries"] = translated_entries
    return out


def _translate_ops_response(path: str, data: Mapping[str, Any], result: dict[str, Any]) -> None:
    if path == "/api/ops" and isinstance(data.get("items"), list):
        result["items"] = [_translate_op(item) for item in data["items"]]
    elif path == "/api/ops/show":
        if isinstance(data.get("operation"), dict):
            result["operation"] = _translate_op(data["operation"])
        if isinstance(data.get("diff"), dict) and isinstance(data["diff"].get("reason"), str):
            result["diff"] = {**data["diff"], "reason": english_message(data["diff"]["reason"])}
    elif path == "/api/ops/recover":
        if isinstance(data.get("conflictError"), str):
            result["conflictError"] = english_message(data["conflictError"])
        if isinstance(data.get("dbError"), str):
            result["dbError"] = english_message(data["dbError"])
        if isinstance(data.get("prepared"), list):
            result["prepared"] = [
                {**row, "operation": _translate_op(row["operation"])}
                if isinstance(row, dict) and isinstance(row.get("operation"), dict) else row
                for row in data["prepared"]
            ]
        if isinstance(data.get("incomplete"), list):
            result["incomplete"] = [_translate_op(item) for item in data["incomplete"]]
        for key in ("foreignReceipts", "unreadableReceipts"):
            if isinstance(data.get(key), list):
                result[key] = [
                    {**row, "error": english_message(row["error"])}
                    if isinstance(row, dict) and isinstance(row.get("error"), str) else row
                    for row in data[key]
                ]
    if isinstance(data.get("conflicts"), list):
        result["conflicts"] = [_warning(c) for c in data["conflicts"]]
    if path in ("/api/ops/schedule-runs", "/api/ops/egress-audit") and isinstance(data.get("items"), list):
        translated_runs = []
        for item in data["items"]:
            if not isinstance(item, dict):
                translated_runs.append(item)
                continue
            row = dict(item)
            egress = row.get("egress")
            if isinstance(egress, dict) and isinstance(egress.get("coverageWarning"), str):
                row["egress"] = {**egress, "coverageWarning": english_message(egress["coverageWarning"])}
            translated_runs.append(row)
        result["items"] = translated_runs


def _translate_draft_item(item: Any) -> Any:
    if not isinstance(item, dict):
        return item
    out = dict(item)
    if out.get("intent") == "[скрыто]":
        out["intent"] = "[redacted]"
    elif isinstance(out.get("intent"), str):
        out["intent"] = english_message(out["intent"])
    if out.get("targetKey") == "[скрыто]":
        out["targetKey"] = "[redacted]"
    return out


def _translate_draft_response(data: Mapping[str, Any], result: dict[str, Any]) -> None:
    if isinstance(data.get("items"), list):
        result["items"] = [_translate_draft_item(item) for item in data["items"]]
    if isinstance(data.get("entries"), list):
        result["entries"] = [
            {**entry, "relPath": "[redacted path]"}
            if isinstance(entry, dict) and entry.get("relPath") == "[скрытый путь]" else entry
            for entry in data["entries"]
        ]
    if isinstance(data.get("diff"), dict) and isinstance(data["diff"].get("reason"), str):
        result["diff"] = {**data["diff"], "reason": english_message(data["diff"]["reason"])}
    for key in ("conflicts", "externalConflicts", "errors"):
        if isinstance(data.get(key), list):
            result[key] = [_warning(c) for c in data[key]]
    if isinstance(data.get("warnings"), list):
        result["warnings"] = [
            {**w, "title": english_message(w["title"])}
            if isinstance(w, dict) and w.get("title") in (
                "Источник требует сверки", "Предупреждение",
                "Вопрос владельцу в разборе входящего", "Вопрос владельцу",
            ) else w
            for w in result["warnings"]
        ]
    if isinstance(data.get("reviewItems"), list):
        result["reviewItems"] = [
            {**r, "title": "[redacted]" if r.get("title") == "[скрыто]" else english_message(r["title"])}
            if isinstance(r, dict) and r.get("title") in (
                "[скрыто]", "Источник требует сверки", "Предупреждение",
                "Вопрос владельцу в разборе входящего", "Вопрос владельцу",
            ) else r
            for r in data["reviewItems"]
        ]
    if data.get("intent") == "[скрыто]":
        result["intent"] = "[redacted]"
    elif isinstance(data.get("intent"), str):
        result["intent"] = english_message(data["intent"])
    if data.get("targetKey") == "[скрыто]":
        result["targetKey"] = "[redacted]"


def _glossary_diagnostic(item: Any) -> Any:
    if isinstance(item, str):
        return english_message(item)
    if isinstance(item, dict):
        out = dict(item)
        if isinstance(out.get("message"), str):
            out["message"] = english_message(out["message"])
        if isinstance(out.get("reason"), str):
            out["reason"] = english_message(out["reason"])
        return out
    return item


def english_response(path: str, data: Mapping[str, Any]) -> dict[str, Any]:
    """Translate transport-owned fields only. An answer or saved reason is source data."""
    if path.startswith("/api/personalization/context/"):
        context_out: dict[str, Any] = dict(data)
        if "error" in data:
            context_out["error"] = english_message(str(data["error"]))
        if isinstance(data.get("message"), str):
            context_out["message"] = english_message(data["message"])
        if isinstance(data.get("warnings"), list):
            context_out["warnings"] = [_warning(w) for w in data["warnings"]]
        return context_out
    if path.startswith("/api/glossary/"):
        glossary_out: dict[str, Any] = dict(data)
        if "error" in data:
            glossary_out["error"] = english_message(str(data["error"]))
        if isinstance(data.get("message"), str):
            glossary_out["message"] = english_message(data["message"])
        for key in ("warnings", "issues", "conflicts"):
            entries = data.get(key)
            if isinstance(entries, list):
                glossary_out[key] = [_glossary_diagnostic(entry) for entry in entries]
        return glossary_out
    if "error" in data:
        return {**data, "error": english_message(str(data["error"]))}
    result: dict[str, Any] = dict(data)
    if isinstance(data.get("warning"), str):
        result["warning"] = english_message(data["warning"])
    if "warnings" in data and isinstance(data["warnings"], list):
        result["warnings"] = [_warning(w) for w in data["warnings"]]
        if path.startswith("/api/reports/"):
            result["warnings"] = [
                {**w, "reason": english_message(w["reason"])}
                if isinstance(w, dict) and isinstance(w.get("reason"), str) else w
                for w in result["warnings"]
            ]
    if path == "/api/people" and data.get("warning"):
        result["warning"] = _warning(data["warning"])
    if path.startswith("/api/reports") and isinstance(data.get("evidenceWarning"), str):
        result["evidenceWarning"] = english_message(data["evidenceWarning"])
    if path == "/api/check" and isinstance(data.get("issues"), dict):
        result["issues"] = {**data["issues"], "items": [_warning(w) for w in data["issues"]["items"]]}
    if path == "/api/record":
        for key in ("projectUpdates", "environment", "analysis"):
            if "warnings" in (data.get(key) or {}):
                updates = data[key]
                result[key] = {**updates, "warnings": [_warning(w) for w in updates["warnings"]]}
    if path == "/api/plan" and isinstance(data.get("weeklyReviewError"), str):
        result["weeklyReviewError"] = english_message(data["weeklyReviewError"])
    if path == "/api/plan/scenario/preview" and "rows" in data:
        result["rows"] = [{**row, "reason": english_message(row["reason"])} for row in data["rows"]]
    if path == "/api/ops" or path.startswith("/api/ops/"):
        _translate_ops_response(path, data, result)
    if path == "/api/drafts" or path.startswith("/api/drafts/"):
        _translate_draft_response(data, result)
    if path == "/api/overview/attention":
        if isinstance(data.get("pendingDrafts"), dict):
            pd = dict(data["pendingDrafts"])
            if isinstance(pd.get("draftReadError"), str):
                pd["draftReadError"] = english_message(pd["draftReadError"])
            if isinstance(pd.get("items"), list):
                pd["items"] = [_translate_draft_item(item) for item in pd["items"]]
            result["pendingDrafts"] = pd
        if isinstance(data.get("nightlyInbox"), dict):
            ni = dict(data["nightlyInbox"])
            if isinstance(ni.get("readError"), str):
                ni["readError"] = english_message(ni["readError"])
            result["nightlyInbox"] = ni
    return result


def request_language(headers: _HeaderLookup, params: Mapping[str, str], binding: str, default: str) -> str:
    explicit = params.get("lang")
    if explicit in LANGUAGES:
        return explicit
    header = headers.get("X-Brain-Language")
    if header in LANGUAGES:
        return str(header)
    # A link or fetch from a language-specific tab keeps that tab's language.
    # A fresh visit uses the saved choice for this vault, across local ports.
    referer = str(headers.get("Referer", ""))
    try:
        page = urlsplit(referer)
        if page.scheme == "http" and page.netloc == headers.get("Host"):
            previous = dict(parse_qsl(page.query)).get("lang")
            if previous in LANGUAGES:
                return previous
    except ValueError:
        pass
    cookie: SimpleCookie = SimpleCookie()
    try:
        cookie.load(str(headers.get("Cookie", "")))
        saved = cookie.get(cookie_name(binding))
        if saved and saved.value in LANGUAGES:
            return saved.value
    except CookieError:
        pass
    return default


def cookie_name(binding: str) -> str:
    return "second_brain_lang_" + binding[:16]


def switch_link(request_path: str, language: str) -> str:
    parts = urlsplit(request_path)
    other, label = ("en", "English") if language == "ru" else ("ru", "Русский")
    # Keep embed, vault binding, citation coordinates and handbook page.
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != "lang"]
    href = "?" + urlencode([*query, ("lang", other)])
    return (f'<a class="language-switch" href="{escape(href, quote=True)}" '
            f'lang="{other}" hreflang="{other}" aria-label="{label}" data-language-switch>'
            f'<span class="language-full">{label}</span><span class="language-short" aria-hidden="true">{other.upper()}</span></a>')


def page_controls(page: str, request_path: str, language: str) -> str:
    switch = switch_link(request_path, language)
    masthead = '<div class="masthead-utilities">'
    if masthead in page:
        page = page.replace(masthead, masthead + switch, 1)
    else:
        about = '<a class="about-home"'
        if about in page:
            guide = "User guide" if language == "en" else "Справочник"
            page = page.replace(about, switch + f'<a class="about-home" href="/guide?lang={language}">{guide}</a>' + about, 1)
    return page.replace("</head>", '<script type="module" src="/language-switch.js"></script></head>', 1)

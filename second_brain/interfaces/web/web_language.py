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
REASON_CODE_EN: dict[str, str] = {
    "revision_conflict": "The card changed. Reload it and check the update.",
    "rule_conflict": "Area rules changed or disallow this update.",
    "invalid_quote": "The quotation does not match the original line.",
    "unconfirmed_date": "Confirm the event date against the source quotation.",
    "invalid_target_link": "Check the target card link or ID.",
    "invalid_value": "Check the action field value.",
    "source_restricted": "The source or excerpt is unavailable due to visibility restrictions.",
    "source_pending": "The cited excerpt is temporarily blocked by an unfinished action or unreviewed window. Retry after it completes.",
    "ambiguous_target": "Target resolution is ambiguous. Specify an explicit ID.",
    "storage_error": "Storage access error while executing this step.",
    "archive_failed": "Could not archive the processed item.",
}
_SYSTEM_OWNER_TRIAGE_REASONS = frozenset({
    "Для этой строки не указано подтверждённое действие.",
    "Как разобрать это вложение? Нужны текст или уточнение.",
    "Какую видимость назначить этому факту?",
    "Для одного поля предложены разные значения. Какое решение действует?",
    "Для одного фрагмента предложены разные записи события. Какую сохранить?",
    "Для одного поля направления предложены разные значения. Какое решение действует?",
    "Для одного фрагмента предложены разные записи события направления. Какую сохранить?",
    "Для одного фрагмента предложены разные пункты «На столе». Какой сохранить?",
})
_SYSTEM_WARNING_TITLES = frozenset({
    "Источник требует сверки",
    "Предупреждение",
    "Вопрос владельцу в разборе входящего",
    "Вопрос владельцу",
})


class _HeaderLookup(Protocol):
    def get(self, name: str, failobj: Any = None) -> Any: ...


_JS_MSG_LINE = re.compile(r'^\s*("(?:\\[\s\S]|[^"\\])*")\s*:\s*("(?:\\[\s\S]|[^"\\])*")\s*,?\s*$')


def _load_web_ui_messages(web_dir: Path) -> dict[str, str]:
    messages_dir = web_dir / "shared" / "messages"
    loaded: dict[str, str] = {}
    if not messages_dir.is_dir():
        return loaded
    for path in sorted(messages_dir.glob("*.en.js")):
        for line in path.read_text(encoding="utf-8").splitlines():
            matched = _JS_MSG_LINE.match(line)
            if matched:
                loaded[json.loads(matched.group(1))] = json.loads(matched.group(2))
    return loaded


@lru_cache(maxsize=1)
def _diagnostics() -> tuple[dict[str, str], list[tuple[str, re.Pattern[str], str]]]:
    root = Path(__file__).resolve().parents[2]
    entries: dict[str, str] = _load_web_ui_messages(root / "web")
    server_entries: dict[str, str] = json.loads((root / "web-messages.en.json").read_text(encoding="utf-8"))
    entries.update(server_entries)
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


def _is_technical_triage(item: Mapping[str, Any], details: Mapping[str, Any] | None = None) -> bool:
    src = details if details is not None else item
    if "triageKind" in src:
        return src.get("triageKind") == "technical"
    if item.get("itemKind") == "technical" or item.get("kind") == "technical":
        return True
    return src.get("reasonCode") is not None


def _technical_diagnostic(
    raw: Any,
    reason_code: Any,
    *,
    retry_stopped: bool = False,
    default: str = "Technical check required.",
) -> str:
    if isinstance(raw, str) and raw:
        translated = english_message(raw)
        if not re.search("[А-Яа-яЁё]", translated):
            return translated
    if isinstance(reason_code, str) and reason_code in REASON_CODE_EN:
        return REASON_CODE_EN[reason_code]
    if retry_stopped:
        return "Retries stopped after repeated failures. Ask AI to review the step."
    return default


def _translate_triage_item(item: Any) -> Any:
    if not isinstance(item, Mapping):
        return item
    out = dict(item)
    if _is_technical_triage(out):
        if out.get("redacted") and out.get("reason") == "[…]":
            return out
        out["reason"] = _technical_diagnostic(
            out.get("reason"),
            out.get("reasonCode"),
            retry_stopped=bool(out.get("retryStopped")),
        )
        return out
    reason = out.get("reason")
    if isinstance(reason, str) and reason in _SYSTEM_OWNER_TRIAGE_REASONS:
        out["reason"] = english_message(reason)
    return out


def _translate_review_item(item: Any) -> Any:
    if not isinstance(item, Mapping):
        return item
    out = dict(item)
    if out.get("redacted") or out.get("title") == "[скрыто]":
        out["title"] = "[redacted]"
        return out
    raw_details = out.get("details")
    details: Mapping[str, Any] = raw_details if isinstance(raw_details, Mapping) else {}
    if _is_technical_triage(out, details):
        reason_code = details.get("reasonCode") if "reasonCode" in details else out.get("reasonCode")
        retry_stopped = bool(details.get("retryStopped") or out.get("retryStopped"))
        title = out.get("title")
        if isinstance(title, str) and title.startswith("Техническая проверка: "):
            inner = _technical_diagnostic(
                title.removeprefix("Техническая проверка: "),
                reason_code,
                retry_stopped=retry_stopped,
            )
            out["title"] = f"Technical check: {inner}"
        else:
            out["title"] = _technical_diagnostic(
                title,
                reason_code,
                retry_stopped=retry_stopped,
                default="Technical check in Inbox triage",
            )
    else:
        title = out.get("title")
        if isinstance(title, str) and (title in _SYSTEM_WARNING_TITLES or title in _SYSTEM_OWNER_TRIAGE_REASONS):
            out["title"] = english_message(title)
    if isinstance(out.get("message"), str):
        out["message"] = english_message(out["message"])
    return out


def _translate_terminal_state(ts: Any) -> Any:
    if not isinstance(ts, Mapping):
        return ts
    out = dict(ts)
    source = out.get("source")
    kind = out.get("kind")
    raw_text = out.get("text")
    if source == "resolution":
        if kind == "cancelled":
            out["text"] = english_message("Отменено (вне расчёта ОКР)")
        elif kind == "finished":
            out["text"] = english_message("Принято заказчиком (100% в ОКР)")
        elif isinstance(raw_text, str):
            out["text"] = english_message(raw_text)
    elif source == "completed":
        out["text"] = english_message("Завершено")
    elif source == "status":
        raw = out.get("rawStatus")
        if isinstance(raw, str) and raw.strip():
            out["text"] = english_message(f"Статус в карточке · {raw.strip()}")
        elif isinstance(raw_text, str):
            out["text"] = english_message(raw_text)
    elif isinstance(raw_text, str):
        out["text"] = english_message(raw_text)
    return out


def _translate_row_terminal_state(row: Any) -> Any:
    if isinstance(row, Mapping) and row.get("terminalState") is not None:
        return {**row, "terminalState": _translate_terminal_state(row["terminalState"])}
    return row


def _translate_plan_response(path: str, data: Mapping[str, Any], result: dict[str, Any]) -> None:
    if path == "/api/plan/task" and data.get("terminalState") is not None:
        result["terminalState"] = _translate_terminal_state(data["terminalState"])
    for key in ("items", "tasks", "standalone"):
        if isinstance(data.get(key), list):
            result[key] = [_translate_row_terminal_state(row) for row in data[key]]
    if path == "/api/plan/offplan-gantt" and isinstance(data.get("projects"), list):
        projects_out = []
        for proj in data["projects"]:
            if isinstance(proj, Mapping) and isinstance(proj.get("tasks"), list):
                projects_out.append({
                    **proj,
                    "tasks": [_translate_row_terminal_state(task) for task in proj["tasks"]],
                })
            else:
                projects_out.append(proj)
        result["projects"] = projects_out
    if path in ("/api/plan", "/api/plan/okr-board") and isinstance(data.get("objectives"), list):
        objectives_out = []
        for goal in data["objectives"]:
            if not isinstance(goal, Mapping) or not isinstance(goal.get("results"), list):
                objectives_out.append(goal)
                continue
            results_out = []
            for kr in goal["results"]:
                if isinstance(kr, Mapping) and isinstance(kr.get("tasks"), list):
                    results_out.append({
                        **kr,
                        "tasks": [_translate_row_terminal_state(task) for task in kr["tasks"]],
                    })
                else:
                    results_out.append(kr)
            objectives_out.append({**goal, "results": results_out})
        result["objectives"] = objectives_out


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
        result["warnings"] = [_translate_review_item(w) for w in data["warnings"]]
    if isinstance(data.get("reviewItems"), list):
        result["reviewItems"] = [_translate_review_item(r) for r in data["reviewItems"]]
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
    if path == "/api/plan" or path.startswith("/api/plan/"):
        _translate_plan_response(path, data, result)
    if path == "/api/inbox/triage" and isinstance(data.get("items"), list):
        result["items"] = [_translate_triage_item(item) for item in data["items"]]
    if path == "/api/inbox/resolve":
        result = _translate_triage_item(result)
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

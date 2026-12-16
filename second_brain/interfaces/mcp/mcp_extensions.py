"""MCP Resources (resources/*) and Prompts (prompts/*) extensions for Second Brain."""

from __future__ import annotations

from typing import Any, Protocol, TypedDict
from pathlib import Path

import json
import sqlite3
from urllib.parse import parse_qs, unquote, urlsplit

from ...search import api as search


class ResourceServer(Protocol):
    root: Path

    def tool_vault_overview(self, args: dict[str, Any]) -> dict[str, Any]: ...
    def tool_people_manage(self, args: dict[str, Any]) -> dict[str, Any]: ...
    def tool_inbox_manage(self, args: dict[str, Any]) -> dict[str, Any]: ...
    def tool_record_get(self, args: dict[str, Any]) -> dict[str, Any]: ...
    def tool_plan_gantt(self, args: dict[str, Any]) -> dict[str, Any]: ...
    def tool_okr_manage(self, args: dict[str, Any]) -> dict[str, Any]: ...


class MCPProtocolError(Exception):
    """JSON-RPC protocol error carrying a numeric code and message."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def list_resources(lang: str = "ru") -> list[dict[str, Any]]:
    """Return static MCP resource definitions for the bound vault."""
    is_en = lang == "en"
    return [
        {
            "uri": "vault://overview",
            "name": "Vault Overview" if is_en else "Обзор хранилища",
            "description": (
                "Card counts by type, directions, and vault health summary."
                if is_en
                else "Количество карточек по типам, направления и краткая сводка хранилища."
            ),
            "mimeType": "application/json",
        },
        {
            "uri": "vault://attention",
            "name": "Attention & Server Status" if is_en else "Требует внимания и статус MCP",
            "description": (
                "New inbox items, open questions, overdue/upcoming tasks, Gantt feedback, last check, and MCP server diagnostics."
                if is_en
                else "Новые входящие, открытые вопросы, просроченные/ближайшие задачи, правки Ганта, последняя проверка и статус MCP-сервера."
            ),
            "mimeType": "application/json",
        },
        {
            "uri": "vault://owner",
            "name": "Owner & Team Context" if is_en else "Профиль владельца и команда",
            "description": (
                "Owner card and explicit team memberships used to resolve 'I' and 'my team'."
                if is_en
                else "Карточка владельца и состав его команды для вопросов про «я» и «моя команда»."
            ),
            "mimeType": "application/json",
        },
        {
            "uri": "vault://inbox/new",
            "name": "New Inbox Items" if is_en else "Новые входящие",
            "description": (
                "Unprocessed files currently waiting in Inbox/."
                if is_en
                else "Неразобранные файлы, ожидающие разбора в Inbox/."
            ),
            "mimeType": "application/json",
        },
    ]


def list_resource_templates(lang: str = "ru") -> list[dict[str, Any]]:
    """Return MCP resource URI templates for dynamic vault entities."""
    is_en = lang == "en"
    return [
        {
            "uriTemplate": "vault://record/{id}",
            "name": "Vault Card" if is_en else "Карточка хранилища",
            "description": (
                "Brief, source-linked JSON summary of a direction, project, or note by stable ID."
                if is_en
                else "Краткая JSON-сводка направления, проекта или заметки по устойчивому ID со ссылками на строки."
            ),
            "mimeType": "application/json",
        },
        {
            "uriTemplate": "vault://person/{id}",
            "name": "Person Card (Shared Facts)" if is_en else "Карточка человека (общие факты)",
            "description": (
                "Person card with shared, source-attributed facts (private observations are excluded)."
                if is_en
                else "Карточка человека с общими подтверждёнными фактами (личные наблюдения исключены)."
            ),
            "mimeType": "application/json",
        },
        {
            "uriTemplate": "vault://plan/{id}",
            "name": "Plan & Gantt View" if is_en else "План и Гант",
            "description": (
                "Structured plan/Gantt timeline view by plan ID."
                if is_en
                else "Структурированное представление плана и Ганта по ID плана."
            ),
            "mimeType": "application/json",
        },
        {
            "uriTemplate": "vault://okr/{id}",
            "name": "OKR Board or Node" if is_en else "Доска или карточка OKR",
            "description": (
                "Objective/KR detail or full plan OKR board by stable ID."
                if is_en
                else "Карточка цели/КР либо полная доска OKR по ID плана или узла."
            ),
            "mimeType": "application/json",
        },
        {
            "uriTemplate": "vault://file/{path}",
            "name": "Vault File Excerpt" if is_en else "Фрагмент файла хранилища",
            "description": (
                "Safe bounded excerpt (up to 120 lines; optional ?start=1&end=120) of an allowed Markdown or text file."
                if is_en
                else "Безопасная выдержка (до 120 строк; опционально ?start=1&end=120) разрешённого Markdown или текстового файла."
            ),
            "mimeType": "text/markdown",
        },
    ]


def _json_contents(uri: str, payload: object) -> dict[str, Any]:
    return {
        "contents": [
            {
                "uri": uri,
                "mimeType": "application/json",
                "text": json.dumps(payload, ensure_ascii=False, indent=2),
            }
        ]
    }


def _parse_int_query(qs: dict[str, list[str]], key: str, default: int) -> int:
    values = qs.get(key)
    if not values:
        return default
    if len(values) != 1:
        raise MCPProtocolError(-32602, f"Specify query parameter '{key}' only once.")
    raw = values[0]
    try:
        value = int(raw)
    except ValueError as exc:
        raise MCPProtocolError(-32602, f"Query parameter '{key}' must be an integer.") from exc
    if value < 1:
        raise MCPProtocolError(-32602, f"Query parameter '{key}' must be >= 1.")
    return value


def read_resource(server: ResourceServer, uri: str) -> dict[str, Any]:
    """Resolve and read a vault:// MCP resource safely."""
    if not isinstance(uri, str) or not uri.strip():
        raise MCPProtocolError(-32602, "Parameter 'uri' must be a non-empty string.")
    try:
        parsed = urlsplit(uri)
        if parsed.scheme != "vault":
            raise MCPProtocolError(-32002, f"Unsupported resource URI scheme: {uri}")
        host = parsed.netloc
        rel_path = unquote(parsed.path.lstrip("/"), errors="strict")
        if host == "overview" and not rel_path:
            return _json_contents(uri, server.tool_vault_overview({"mode": "brief"}))
        if host == "attention" and not rel_path:
            return _json_contents(uri, server.tool_vault_overview({"mode": "attention"}))
        if host == "owner" and not rel_path:
            return _json_contents(uri, server.tool_people_manage({"action": "owner_context", "limit": 20}))
        if host == "inbox" and rel_path == "new":
            return _json_contents(uri, server.tool_inbox_manage({"action": "new", "limit": 20}))

        if host == "record" and rel_path:
            return _json_contents(uri, server.tool_record_get({"id": rel_path, "brief": True}))
        if host == "person" and rel_path:
            return _json_contents(
                uri,
                server.tool_people_manage({"action": "show", "id": rel_path, "personal": False, "limit": 20}),
            )
        if host == "plan" and rel_path:
            return _json_contents(uri, server.tool_plan_gantt({"action": "view", "id": rel_path}))
        if host == "okr" and rel_path:
            try:
                data = server.tool_okr_manage({"action": "show", "id": rel_path})
            except (FileNotFoundError, ValueError):
                data = server.tool_okr_manage({"action": "board", "plan_id": rel_path})
            return _json_contents(uri, data)
        if host == "file" and rel_path:
            qs = parse_qs(parsed.query, keep_blank_values=True, errors="strict")
            start = _parse_int_query(qs, "start", 1)
            end = _parse_int_query(qs, "end", start + 119)
            excerpt = search.read_lines(server.root, rel_path, start, end)
            mime = "text/markdown" if rel_path.lower().endswith(".md") else "text/plain"
            return {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": mime,
                        "text": excerpt["text"],
                    }
                ]
            }
    except MCPProtocolError:
        raise
    except sqlite3.Error as exc:
        raise MCPProtocolError(-32603, "Unable to read the vault index.") from exc
    except FileNotFoundError as exc:
        raise MCPProtocolError(-32002, str(exc) or f"Resource not found: {uri}") from exc
    except (ValueError, UnicodeError, OSError) as exc:
        raise MCPProtocolError(-32602, str(exc) or f"Invalid resource request: {uri}") from exc

    raise MCPProtocolError(-32002, f"Resource not found: {uri}")


class PromptArgument(TypedDict):
    name: str
    desc_ru: str
    desc_en: str
    required: bool


class PromptSpec(TypedDict):
    name: str
    title_ru: str
    title_en: str
    desc_ru: str
    desc_en: str
    arguments: list[PromptArgument]


_PROMPT_SPECS: tuple[PromptSpec, ...] = (
    {
        "name": "morning-brief",
        "title_ru": "Утренняя сводка",
        "title_en": "Morning brief",
        "desc_ru": "Показать, что требует внимания сегодня: новые входящие, просрочки, ближайшие сроки, правки Ганта и статус проверки.",
        "desc_en": "Summarize what needs attention today: new inbox items, overdue/upcoming tasks, Gantt feedback, and vault check status.",
        "arguments": [
            {
                "name": "direction",
                "desc_ru": "Необязательное название или ID направления для фокуса.",
                "desc_en": "Optional direction name or ID to focus on.",
                "required": False,
            }
        ],
    },
    {
        "name": "triage-inbox",
        "title_ru": "Разбор входящих",
        "title_en": "Triage inbox",
        "desc_ru": "Разобрать новые файлы в Inbox по правилам направлений с сохранением оригиналов и уточнением спорных пунктов.",
        "desc_en": "Review new files in Inbox following direction routing rules while preserving originals and asking on ambiguities.",
        "arguments": [
            {
                "name": "limit",
                "desc_ru": "Максимум новых файлов за проход (например, 5).",
                "desc_en": "Maximum number of new files to inspect in this pass (e.g. 5).",
                "required": False,
            }
        ],
    },
    {
        "name": "weekly-review",
        "title_ru": "Недельный обзор",
        "title_en": "Weekly review",
        "desc_ru": "Подготовить недельный обзор закрытого плана по направлениям со ссылками на источники каждого вывода.",
        "desc_en": "Prepare a direction-grouped weekly review of a closed plan with line-level source citations.",
        "arguments": [
            {"name": "plan_id", "desc_ru": "Необязательный ID закрытого плана.", "desc_en": "Optional closed plan ID.", "required": False},
            {"name": "start", "desc_ru": "Начало периода (ГГГГ-ММ-ДД).", "desc_en": "Period start date (YYYY-MM-DD).", "required": False},
            {"name": "end", "desc_ru": "Конец периода (ГГГГ-ММ-ДД).", "desc_en": "Period end date (YYYY-MM-DD).", "required": False},
        ],
    },
    {
        "name": "prepare-report",
        "title_ru": "Подготовить отчёт",
        "title_en": "Prepare report",
        "desc_ru": "Собрать черновик разового или регулярного отчёта по шаблону серии с проверкой источников и прошлого выпуска.",
        "desc_en": "Draft a one-off or recurring report using its series template, previous issue, and verified sources.",
        "arguments": [
            {"name": "series_or_topic", "desc_ru": "Название серии (например, Weekly Digest) или тема отчёта.", "desc_en": "Report series name or topic.", "required": True},
            {"name": "period", "desc_ru": "Необязательный период событий (например, 2026-11-23..2026-11-29).", "desc_en": "Optional event period.", "required": False},
        ],
    },
    {
        "name": "project-status",
        "title_ru": "Статус проекта",
        "title_en": "Project status",
        "desc_ru": "Показать текущее состояние проекта, «Коротко», последние события, задачи/вехи и ссылки на источники.",
        "desc_en": "Summarize a project's current state, brief, recent events, linked tasks/milestones, and source citations.",
        "arguments": [
            {"name": "project", "desc_ru": "Название, алиас или ID проекта.", "desc_en": "Project title, alias, or stable ID.", "required": True},
        ],
    },
    {
        "name": "check-vault",
        "title_ru": "Проверка хранилища",
        "title_en": "Check vault integrity",
        "desc_ru": "Проверить целостность карточек, связей, квитанций и оригиналов и вывести обнаруженные замечания со строками.",
        "desc_en": "Verify vault cards, links, receipts, and originals, reporting any issues with exact paths and line numbers.",
        "arguments": [],
    },
)

_PROMPTS_BY_NAME = {spec["name"]: spec for spec in _PROMPT_SPECS}


def list_prompts(lang: str = "ru") -> list[dict[str, Any]]:
    """Return localized MCP prompt descriptors."""
    is_en = lang == "en"
    items = []
    for spec in _PROMPT_SPECS:
        args = [
            {
                "name": arg["name"],
                "description": arg["desc_en"] if is_en else arg["desc_ru"],
                "required": arg["required"],
            }
            for arg in spec["arguments"]
        ]
        items.append(
            {
                "name": spec["name"],
                "description": spec["desc_en"] if is_en else spec["desc_ru"],
                "arguments": args,
            }
        )
    return items


def get_prompt(name: str, arguments: dict[str, Any] | None = None, *, lang: str = "ru") -> dict[str, Any]:
    """Render an MCP prompt into a GetPromptResult with user messages."""
    if not isinstance(name, str) or name not in _PROMPTS_BY_NAME:
        raise MCPProtocolError(-32602, f"Unknown prompt: {name}")
    if arguments is None:
        raw_args = {}
    elif isinstance(arguments, dict):
        raw_args = arguments
    else:
        raise MCPProtocolError(-32602, "Prompt 'arguments' must be an object.")

    spec = _PROMPTS_BY_NAME[name]
    parsed = {}
    for arg in spec["arguments"]:
        key = arg["name"]
        value = raw_args.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            if arg["required"]:
                raise MCPProtocolError(-32602, f"Missing required prompt argument '{key}'.")
            continue
        if not isinstance(value, str):
            raise MCPProtocolError(-32602, f"Prompt argument '{key}' must be a string.")
        parsed[key] = value.strip()

    is_en = lang == "en"
    description = spec["desc_en"] if is_en else spec["desc_ru"]
    text = _render_prompt_text(name, parsed, is_en=is_en)
    return {
        "description": description,
        "messages": [
            {
                "role": "user",
                "content": {"type": "text", "text": text},
            }
        ],
    }


def _render_prompt_text(name: str, args: dict[str, Any], *, is_en: bool) -> str:
    if name == "morning-brief":
        focus = args.get("direction")
        if is_en:
            extra = f" Focus especially on direction '{focus}' via vault_overview(mode='states')." if focus else ""
            return (
                "Prepare a concise morning brief for this Second Brain vault. "
                "Start with vault_overview(mode='attention') to inspect new inbox items, open questions, "
                "overdue/delayed/upcoming tasks, pending Gantt feedback, and the latest vault check. "
                "Cite exact paths/IDs and do not invent missing dates or progress." + extra
            )
        extra = f" Отдельно сфокусируйся на направлении «{focus}» через vault_overview(mode='states')." if focus else ""
        return (
            "Подготовь короткую утреннюю сводку по Второму мозгу. "
            "Начни с одного вызова vault_overview(mode='attention'): покажи новые входящие, открытые вопросы, "
            "просроченные/отстающие/ближайшие задачи, необработанные правки Ганта и результат последней проверки. "
            "Приводи точные пути/ID и не додумывай отсутствующие даты или статусы." + extra
        )

    if name == "triage-inbox":
        limit = args.get("limit", "5")
        if is_en:
            return (
                f"Review up to {limit} new items in Inbox using inbox_read(action='new', limit={limit}) "
                "and inbox_read(action='rules'). Read previews via inbox_read(action='read'), preserve original attribution, "
                "and ask the owner before resolving uncertain items or applying changes with inbox_manage."
            )
        return (
            f"Разбери до {limit} новых материалов во входящих: вызови inbox_read(action='new', limit={limit}) "
            "и проверь правила направлений через inbox_read(action='rules'). Читай превью через inbox_read(action='read'), "
            "сохраняй привязку к оригиналам, а спорные пункты выноси на уточнение владельцу перед записью через inbox_manage."
        )

    if name == "weekly-review":
        parts = []
        if "plan_id" in args:
            parts.append(f"plan_id={args['plan_id']}")
        if "start" in args:
            parts.append(f"start={args['start']}")
        if "end" in args:
            parts.append(f"end={args['end']}")
        scope = f" ({', '.join(parts)})" if parts else ""
        if is_en:
            return (
                f"Prepare a weekly review of the closed plan{scope}. "
                "Find the closed plan with plan_read(action='list') if needed, then preview with "
                "report_read(action='weekly_review', ...). Group outcomes by direction and cite the exact source path and line for every conclusion."
            )
        return (
            f"Подготовь недельный обзор закрытого плана{scope}. "
            "Если ID плана не задан, найди закрытый план через plan_read(action='list'), затем сделай предпросмотр через "
            "report_read(action='weekly_review', ...). Сгруппируй итоги по направлениям и приведи путь и строку источника для каждого вывода."
        )

    if name == "prepare-report":
        topic = args["series_or_topic"]
        period = args.get("period")
        if is_en:
            period_note = f" Cover period: {period}." if period else ""
            return (
                f"Draft a report for '{topic}'.{period_note} "
                "First check existing series and templates via report_read(action='series') and "
                "report_read(action='templates'), inspect the previous issue via report_read(action='list'/'show'), "
                "gather grounded facts via vault_search and read_lines (use batch items when checking multiple files), "
                "and verify every citation with vault_inspect(action='verify_citations') before saving a draft."
            )
        period_note = f" Период событий: {period}." if period else ""
        return (
            f"Подготовь черновик отчёта по теме/серии «{topic}».{period_note} "
            "Сначала найди серию и действующий шаблон через report_read(action='series') и report_read(action='templates'), "
            "сверь прошлый выпуск через report_read(action='list'/'show'), собери подтверждённые факты через vault_search "
            "и read_lines (пакетно через items при проверке нескольких файлов) и проверь все ссылки через vault_inspect(action='verify_citations') перед сохранением черновика."
        )

    if name == "project-status":
        project = args["project"]
        if is_en:
            return (
                f"Provide the current status of project '{project}'. "
                "Locate the project card via record_get(type='project', match=...), read its brief and fieldSources via "
                "record_get(id=..., brief=true), inspect recent events with plan_read(action='project_updates', id=..., limit=5), "
                "and check linked timeline tasks via plan_read(action='project_gantt', id=...). Cite paths and line numbers; state explicitly if a due date or status is unset."
            )
        return (
            f"Покажи текущий статус проекта «{project}». "
            "Найди карточку через record_get(type='project', match=...), прочитай «Коротко» и fieldSources через "
            "record_get(id=..., brief=true), последние события через plan_read(action='project_updates', id=..., limit=5) "
            "и связанные задачи/вехи через plan_read(action='project_gantt', id=...). Приведи пути и строки источников; если срок или статус не задан — отметь это явно."
        )

    # check-vault
    if is_en:
        return (
            "Run a vault integrity check via vault_check(action='check', snapshot='new', limit=5). "
            "Report checkedAt, overall status, card/source counters, total issues, and for each issue report its exact path, line number, and cause."
        )
    return (
        "Выполни проверку целостности хранилища через vault_check(action='check', snapshot='new', limit=5). "
        "Сообщи время проверки (checkedAt), статус, счётчики проверенных карточек/оригиналов, общее число замечаний и для каждого замечания укажи путь, строку и причину."
    )

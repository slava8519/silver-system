"""MCP tool JSON schemas, protocol constants, and argument validation helpers."""

from __future__ import annotations

from typing import Any

from .mcp_tools_common import (
    SERVER_INSTRUCTIONS,
    SERVER_NAME,
    SERVER_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    TOOL_ANNOTATIONS,
    WEB_VIEWS,
    format_error,
    int_param,
    optional_bool,
    optional_str,
    pick_id,
    request_id,
    require_bool,
    require_dict,
    require_str,
)
from .mcp_tools_inbox import INBOX_READ_ACTIONS, tool_inbox_manage, tool_inbox_read
from .mcp_tools_overview import (
    tool_context_bundle,
    tool_draft_manage,
    tool_open_web,
    tool_read_lines,
    tool_vault_check,
    tool_vault_inspect,
    tool_vault_overview,
    tool_vault_search,
)
from .mcp_tools_people import PEOPLE_READ_ACTIONS, tool_people_manage, tool_people_read
from .mcp_tools_personalization import tool_personalization_manage, tool_personalization_read
from .mcp_tools_planning import (
    OKR_READ_ACTIONS,
    PLAN_READ_ACTIONS,
    PLAN_READ_GANTT_ACTIONS,
    tool_okr_manage,
    tool_okr_read,
    tool_ops_undo,
    tool_plan_gantt,
    tool_plan_read,
    tool_project_updates,
    tool_task_manage,
)
from .mcp_tools_records import tool_record_get, tool_record_lifecycle, tool_record_write
from .mcp_tools_reports import REPORT_READ_ACTIONS, tool_report_manage, tool_report_read


__all__ = [
    "INBOX_READ_ACTIONS",
    "OKR_READ_ACTIONS",
    "PEOPLE_READ_ACTIONS",
    "PLAN_READ_ACTIONS",
    "PLAN_READ_GANTT_ACTIONS",
    "REPORT_READ_ACTIONS",
    "SERVER_NAME",
    "SERVER_VERSION",
    "SUPPORTED_PROTOCOL_VERSIONS",
    "SERVER_INSTRUCTIONS",
    "WEB_VIEWS",
    "require_dict",
    "require_str",
    "optional_str",
    "optional_bool",
    "require_bool",
    "int_param",
    "pick_id",
    "request_id",
    "format_error",
    "tool_definitions",
]


def tool_definitions() -> list[dict[str, Any]]:
    tools = [
        tool_vault_overview(),
        tool_context_bundle(),
        tool_vault_search(),
        tool_read_lines(),
        tool_record_get(),
        tool_record_write(),
        tool_record_lifecycle(),
        tool_inbox_manage(),
        tool_people_manage(),
        tool_project_updates(),
        tool_plan_gantt(),
        tool_task_manage(),
        tool_okr_manage(),
        tool_report_manage(),
        tool_vault_check(),
        tool_inbox_read(),
        tool_people_read(),
        tool_plan_read(),
        tool_okr_read(),
        tool_report_read(),
        tool_vault_inspect(),
        tool_ops_undo(),
        tool_draft_manage(),
        tool_personalization_read(),
        tool_personalization_manage(),
        tool_open_web(),
    ]
    for tool in tools:
        tool["inputSchema"]["additionalProperties"] = False
        tool["annotations"] = dict(TOOL_ANNOTATIONS[tool["name"]])
    return tools

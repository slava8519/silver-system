"""Public daily diagnostics. Never forward validator messages or caller-provided field names."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from second_brain.interfaces.mcp.mcp_arguments import TASK_PLAN_HINT

Json = dict[str, Any]


class InputError(ValueError):
    """Preserve the coarse refusal code used by the ledger and offline policy checks."""

    def __init__(self, reason: str, field: str = "", *, code: str = "arguments") -> None:
        super().__init__(code)
        self.code = code
        self.reason = reason
        self.field = field
        self.bounds: tuple[str, ...] = ()
        self.adjust_inbox_size = False

    def check_inbox_size(self, tool: str, action: object) -> None:
        """Only classify an unsent daily request. Never retain the caller's arguments."""
        self.adjust_inbox_size = (
            self.code == "schema" and self.reason == "invalid_value" and bool(self.bounds)
            and tool in ("inbox_read", "inbox_manage")
            and ((action == "prepare_chunk" and self.field in ("window_size", "max_chars"))
                 or (action in ("read", "original") and self.field in ("limit", "max_chars")))
        )


def _declared(schema: Mapping[str, Any] | bool, value: Any, field: str = "") -> None:
    """Close declared parameter lists, leaving intentionally opaque objects to the core."""
    if isinstance(schema, bool):
        return
    properties = schema.get("properties")
    if properties is not None and isinstance(value, dict):
        extra = value.keys() - properties.keys()
        if extra:
            # Preserve the old outer codes for preview flags and action-less tools.
            code = "schema"
            if not field:
                if extra & {"dryRun", "dry-run", "dry_run"}:
                    code = "arguments"
                elif "action" in extra:
                    code = "scope"
            raise InputError("unknown_field", field, code=code)
        for key in properties:
            if key in value:
                _declared(properties[key], value[key], field + "." + key if field else key)
    elif "items" in schema and isinstance(value, list):
        for item in value:
            _declared(schema["items"], item, field + "[]")
    elif schema.get("type") == "integer" and isinstance(value, float):
        # JSON Schema accepts 1.0, but MCP's integer parameters require an int.
        raise InputError("invalid_type", field, code="schema")


def _schema_error(error: ValidationError) -> InputError:
    # Only the reviewed daily schema supplies names. No instance paths or error strings.
    path = iter(error.absolute_schema_path)
    field = ""
    for key in path:
        if key == "properties":
            field += ("." if field else "") + str(next(path))
        elif key == "items":
            field += "[]"
    if error.validator == "required" and isinstance(error.validator_value, list) and isinstance(error.instance, dict):
        missing = next(key for key in error.validator_value if key not in error.instance)
        field += ("." if field else "") + missing
    reason = {"type": "invalid_type", "enum": "invalid_enum", "const": "invalid_enum",
              "required": "missing_field", "additionalProperties": "unknown_field"}.get(
                  str(error.validator), "invalid_value")
    problem = InputError(reason, field, code="schema")
    if error.validator in ("minimum", "maximum", "minItems", "maxItems") and isinstance(error.schema, dict):
        # Only numeric constants in the reviewed schema may enter the advice.
        problem.bounds = tuple(
            f"{key}={error.schema[key]}" for key in ("minimum", "maximum", "minItems", "maxItems")
            if type(error.schema.get(key)) is int
        )
    return problem


def validate_daily(validator: Draft202012Validator, args: Json) -> None:
    """Report only safe, actionable reasons for local input rejected before dispatch."""
    try:
        _declared(validator.schema, args)
        validator.validate(args)
    except ValidationError as error:
        raise _schema_error(error) from None
    except InputError:
        raise
    except Exception:
        raise InputError("invalid_value", code="schema") from None


_HINTS = {
    "task_card_plan": ("check_schema", TASK_PLAN_HINT),
    "unknown_field": ("check_schema", "Use only fields declared in the tool schema."),
    "missing_field": ("check_schema", "Supply the required field from the tool schema."),
    "invalid_type": ("check_schema", "Check the declared JSON type in the tool schema."),
    "invalid_enum": ("check_schema", "Check the permitted values in the tool schema."),
    "invalid_value": ("check_schema", "Check the limits in the tool schema."),
    "unsupported_preview": ("check_schema", "Check whether this action and parameter set support a preview."),
    "mixed_input": ("check_schema", "Use either batch items with optional offset or a single path, start and end."),
    "invalid_range": ("check_range", "Use 1..200 lines per excerpt, at most 600 in total, and a valid batch offset."),
    "shared_line": ("use_people_read", "Use people_read for people and owner context. Only one shared line is allowed."),
    "path_category": ("use_allowed_path", "Use paths returned by search or citations. Allowed sections include "
                      "Directions, Projects, Notes, Tasks, Plans, Reports, Inbox, Sources/Originals, Sources/Extracted, "
                      "Archive/Tasks, Archive/DirectionHistory and Archive/ProjectHistory. Use vault_overview for a summary."),
    "service_path": ("use_source_path", "Service metadata is not source text. For arrivals use originalPath "
                     "or the Inbox path returned by vault_overview. For history use the relevant read tool."),
    "unsafe_path": ("use_allowed_path", "Use a permitted vault-relative path from a source or citation."),
}


def input_advice(problem: InputError) -> tuple[str, str]:
    action, advice = _HINTS[problem.reason]
    if problem.bounds:
        advice += " " + " ".join(problem.bounds) + "."
    advice += " Request not sent."
    if problem.adjust_inbox_size:
        return "adjust_inbox_size", (
            advice + " Adjust only the size to the declared bounds and submit the otherwise identical request "
            "once without asking for confirmation. Do not retry the unchanged request."
        )
    return action, advice + " Do not retry automatically."

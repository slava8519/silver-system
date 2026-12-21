"""Compatibility exports for the original reports module. Interfaces use reports.api."""

from __future__ import annotations

from . import report_sources as report_sources
from .report_defaults import BUILTIN_TEMPLATES, BUILTIN_TEMPLATES_EN
from .report_catalog import get_issue, list_issues, read_issue_source, resolve_report_issue_target
from .report_content import END as _END, FOOTER as _FOOTER, SOURCE as _SOURCE, approval_hash as _approval_hash, issue_content
from .report_formats import (
    ISSUE_FIELDS, SERIES, SERIES_FIELDS, TEMPLATES, TEMPLATE_FIELDS, content_hash as _hash,
    create_series, get_series, get_template, list_series, list_templates, resolve_report_series_target,
    resolve_report_template_target, save_template, template_path,
)
from .report_writes import edit_issue, finalize_issue, issue_request, save_issue

__all__ = [
    "BUILTIN_TEMPLATES", "BUILTIN_TEMPLATES_EN",
    "ISSUE_FIELDS", "SERIES", "SERIES_FIELDS", "TEMPLATES", "TEMPLATE_FIELDS",
    "get_issue", "list_issues", "read_issue_source", "issue_content",
    "create_series", "get_series", "get_template", "list_series", "list_templates",
    "resolve_report_issue_target", "resolve_report_series_target", "resolve_report_template_target",
    "save_template", "template_path", "edit_issue", "finalize_issue", "issue_request", "save_issue",
]

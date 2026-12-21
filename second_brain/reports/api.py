"""Public facade for the reports domain."""

from __future__ import annotations

from .report_audit import affected_citations as affected_citations
from .report_audit import ReportAudit as ReportAudit, coverage as report_coverage
from .report_defaults import BUILTIN_TEMPLATES as BUILTIN_TEMPLATES
from .report_defaults import BUILTIN_TEMPLATES_EN as BUILTIN_TEMPLATES_EN
from .reports import ISSUE_FIELDS as ISSUE_FIELDS
from .reports import SERIES as SERIES
from .reports import SERIES_FIELDS as SERIES_FIELDS
from .reports import TEMPLATES as TEMPLATES
from .reports import TEMPLATE_FIELDS as TEMPLATE_FIELDS
from .reports import create_series as create_series
from .reports import edit_issue as edit_issue
from .reports import finalize_issue as finalize_issue
from .reports import get_issue as get_issue
from .reports import get_series as get_series
from .reports import get_template as get_template
from .reports import issue_content as issue_content
from .reports import issue_request as issue_request
from .reports import list_issues as list_issues
from .reports import list_series as list_series
from .reports import list_templates as list_templates
from .reports import read_issue_source as read_issue_source
from .reports import resolve_report_issue_target as resolve_report_issue_target
from .reports import resolve_report_series_target as resolve_report_series_target
from .reports import resolve_report_template_target as resolve_report_template_target
from .reports import save_issue as save_issue
from .reports import save_template as save_template
from .reports import template_path as template_path
from .weekly_evidence import build_weekly_evidence as build_weekly_evidence
from .weekly_report import add_command as add_weekly_command
from .weekly_report import prepare_weekly_review_plan as prepare_weekly_review_plan
from .weekly_report import published_issues as published_issues
from .weekly_report import run as run_weekly
from .weekly_report import weekly_review as weekly_review

__all__ = [
    "ReportAudit",
    "affected_citations",
    "report_coverage",
    "BUILTIN_TEMPLATES",
    "BUILTIN_TEMPLATES_EN",
    "ISSUE_FIELDS",
    "SERIES",
    "SERIES_FIELDS",
    "TEMPLATES",
    "TEMPLATE_FIELDS",
    "add_weekly_command",
    "build_weekly_evidence",
    "create_series",
    "edit_issue",
    "finalize_issue",
    "get_issue",
    "get_series",
    "get_template",
    "issue_content",
    "issue_request",
    "list_issues",
    "list_series",
    "list_templates",
    "prepare_weekly_review_plan",
    "published_issues",
    "read_issue_source",
    "resolve_report_issue_target",
    "resolve_report_series_target",
    "resolve_report_template_target",
    "run_weekly",
    "save_issue",
    "save_template",
    "template_path",
    "weekly_review",
]

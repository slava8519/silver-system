"""Read-only inventory of report evidence. Keep counters and coordinates, never excerpts."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import report_sources
from .report_content import review_evidence
from .report_formats import Row


def coverage() -> dict[str, int]:
    return dict(reportIssues=0, reportSources=0, unavailableReportSources=0, skippedReports=0)


@dataclass
class ReportAudit:
    root: Path
    counts: dict[str, int] = field(default_factory=coverage)
    originals: dict[Path, Any] = field(default_factory=dict)

    def inspect(self, record: Row) -> list[tuple[str, int, str]]:
        """Validate one appendix, then resolve each source by the same rules as report-source."""
        self.counts["reportIssues"] += 1
        self.counts["skippedReports"] += 1
        review = review_evidence(self.root, record)
        findings = []
        if review.warning:
            line = record["field_lines"].get("evidence_hash", record["body_start"])
            findings.append(("report.evidence", line, review.warning))
        else:
            self.counts[review.category] = self.counts.get(review.category, 0) + 1
            self.counts["skippedReports"] -= 1
        for index, source in enumerate(review.sources, 1):
            self.counts["reportSources"] += 1
            resolved = report_sources.resolve(self.root, source, "", originals=self.originals)
            if not resolved["available"]:
                self.counts["unavailableReportSources"] += 1
                findings.append(("report.source_unavailable", 0, f"Не удалось подтвердить основание выпуска №{index}."))
        return findings


def affected_citations(root: Path, staged: Path, paths: set[str]) -> dict[str, Any]:
    """Compare exact stored references for changed work cards. An existing gap is not a new loss."""
    from ..core import storage
    from .report_formats import ISSUE_FIELDS

    result: dict[str, Any] = {"checked": 0, "lost": [], "unreadable": []}
    if not paths:
        return result
    originals: dict[Path, Any] = {}
    trial: dict[Path, Any] = {}
    for path in storage.versioned_paths(root, ("Reports",), storage.previous_versions(root)):
        try:
            raw = path.read_bytes()
            record, _ = storage.parse_record(path, raw, kinds=("report_issue",), optional_scalars=ISSUE_FIELDS)
            review = review_evidence(root, record)
        except storage.UnmanagedMarkdown:
            continue
        except (ValueError, OSError):
            result["unreadable"].append(path.relative_to(root).as_posix())
            continue
        for index, source in enumerate(review.sources):
            # A different stream can cite a changed brief or event as its own evidence.
            stream = source["path"].startswith(("Projects/", "Directions/", "Archive/ProjectHistory/",
                                                 "Archive/DirectionHistory/"))
            if not stream and source["path"] not in paths:
                continue
            result["checked"] += 1
            if (report_sources.resolve(root, source, "", originals=originals)["available"]
                    and not report_sources.resolve(staged, source, "", originals=trial)["available"]):
                result["lost"].append({"issueId": record["id"], "index": index, "path": source["path"]})
    return result

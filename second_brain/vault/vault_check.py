"""Read-only integrity checks for a vault or one committed Inbox source."""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Collection, Mapping, Sequence, TypedDict
from datetime import datetime, timezone
import os
from pathlib import Path
import re

from . import check_snapshots, ops_recovery
from .lifecycle.navigation import check_navigation
from .check_records import check_records
from ..inbox.receipts_api import Finding, QuoteRequest, SourceFindings, check_after_intake, check_quotes, check_sources
from ..core import brief, storage
from ..personalization import api as personalization_api
from ..reports.api import report_coverage
from ..inbox import api as inbox_core
from ..inbox.api import Routing, parse_rule_parts


SYNC_VERSION = 1
SYNC_PRECEDENCE = ("conflicts", "damaged", "orphans", "drift")
CONFLICT_CODES = frozenset({
    "state.sync_conflict", "record.duplicate_id", "record.duplicate_external_id",
    "glossary.duplicate", "glossary.alias_exists",
    "personalization.glossary.duplicate", "personalization.glossary.alias_exists",
})
ORPHAN_CODES = frozenset({
    "state.orphan", "record.reference", "record.template_version", "receipt_target_missing",
    "receipt_missing", "source_missing", "fact_source_missing",
    "glossary.missing_card", "glossary.missing_state", "glossary.missing_control", "glossary.unpaired",
    "personalization.glossary.missing_card", "personalization.glossary.missing_state",
    "personalization.glossary.missing_control", "personalization.glossary.unpaired",
    "context.missing_pair", "context.unpaired",
})
DRIFT_CODES = frozenset({
    "state.pair_drift", "report.evidence", "report.source_unavailable", "project.archive",
    "gantt.snapshot", "intake_rule_direction", "fact_quote_mismatch", "fact_source_path",
    "receipt_source_path", "org.parent_cycle", "okr.source_unavailable", "gantt.source_unavailable",
    "completion.source_unavailable", "readiness.source_unavailable", "resolution.source_unavailable",
    "context.invalid_scope", "context.changed_card", "context.invalid_version",
    "glossary.changed_card", "glossary.invalid_scope", "glossary.state_mismatch",
    "personalization.glossary.changed_card", "personalization.glossary.invalid_scope",
    "personalization.glossary.state_mismatch",
})


def _finding_category(code: str) -> str:
    if code in CONFLICT_CODES:
        return "conflicts"
    if code in ORPHAN_CODES:
        return "orphans"
    return "drift" if code in DRIFT_CODES else "damaged"


def build_sync_summary(
    item_entries: Sequence[tuple[Mapping[str, Any], str]],
    warning_entries: Sequence[tuple[Mapping[str, Any], str]],
    *,
    incomplete_areas: Collection[str],
) -> dict[str, Any]:
    """Aggregate deduplicated logical groups into the canonical §2.4 `sync` object."""
    group_cats: defaultdict[str, set[str]] = defaultdict(set)
    for finding, group_key in item_entries:
        group_cats[group_key].add(_finding_category(str(finding["code"])))
    counts: dict[str, int | None] = {"conflicts": 0, "damaged": 0, "orphans": 0, "drift": 0}
    for cats in group_cats.values():
        cat = next(c for c in SYNC_PRECEDENCE if c in cats)
        counts[cat] = int(counts[cat] or 0) + 1
    anomalies: int | None = sum(int(v or 0) for v in counts.values())
    uncertain: int | None = len({g for f, g in warning_entries if f["code"] == "state.uncertain"})
    areas = sorted(set(incomplete_areas))
    if "transaction.pending" in areas:
        return {
            "version": SYNC_VERSION, "complete": False, "anomalies": None, "conflicts": None,
            "damaged": None, "orphans": None, "drift": None, "uncertain": None, "incompleteFields": areas,
        }
    if areas:
        full_areas = {"check_interrupted", "vault_folder", "cards", "state", "settingsState", "archiveState", "archive", "records"}
        affected = {"anomalies", "conflicts", "damaged", "orphans", "drift", "uncertain"} if (
            full_areas.intersection(areas) or any(a.startswith("vault_folder:") for a in areas)
        ) else {"anomalies", "damaged", "orphans", "drift"}
        if "anomalies" in affected and anomalies == 0:
            anomalies = None
        if "uncertain" in affected and uncertain == 0:
            uncertain = None
        for key in SYNC_PRECEDENCE:
            if key in affected and counts[key] == 0:
                counts[key] = None
    return {
        "version": SYNC_VERSION, "complete": not areas, "anomalies": anomalies, "conflicts": counts["conflicts"],
        "damaged": counts["damaged"], "orphans": counts["orphans"], "drift": counts["drift"],
        "uncertain": uncertain, "incompleteFields": areas,
    }


class FactSource(TypedDict):
    id: str
    sourceId: str
    sourcePath: str
    cardLine: int
    line: int
    quote: str


def _infer_incomplete_area(code: str, rel: str) -> str:
    if code == "transaction.pending":
        return "transaction.pending"
    if code == "check_interrupted":
        return "check_interrupted"
    if code == "vault_folder":
        return f"vault_folder:{rel}"
    if code in ("source_directory_unreadable", "source_unreadable", "receipt_unreadable", "fact_source_unreadable"):
        return "sources"
    if code == "intake_rule_unreadable":
        return "intakeRules"
    return code


class Findings(SourceFindings):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self._ids: defaultdict[str, set[str]] = defaultdict(set)
        self._fact_sources: defaultdict[str, defaultdict[int, list[QuoteRequest]]] = defaultdict(lambda: defaultdict(list))
        self._item_entries: list[tuple[Finding, str]] = []
        self._warning_entries: list[tuple[Finding, str]] = []
        self.incomplete_areas: set[str] = set()

    def _rel_path(self, path: Path) -> str:
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return path.as_posix()

    def add(self, code: str, path: Path, line: int, message: str) -> None:
        self.emit("error", code, path, line, message)

    def warn(self, code: str, path: Path, line: int, message: str) -> None:
        self.emit("warn", code, path, line, message)

    def unreadable(self, code: str, path: Path, line: int, message: str) -> None:
        self.emit("unreadable", code, path, line, message)

    def emit(
        self,
        severity: str,
        code: str,
        path: Path,
        line: int,
        message: str,
        *,
        group: str | None = None,
        area: str | None = None,
    ) -> None:
        rel = self._rel_path(path)
        finding: Finding = {"code": code, "path": rel, "line": line, "message": message}
        group_key = group or (
            f"personalization:{code}" if code.startswith("personalization.")
            else f"glossary:{code}" if code.startswith("glossary.")
            else f"context:{code}" if code.startswith("context.")
            else f"{code}:{rel}:{line}"
        )
        if severity == "warn":
            self.warnings.append(finding)
            self._warning_entries.append((finding, group_key))
            return
        if severity == "unreadable":
            self.incomplete = True
            self.incomplete_areas.add(area or _infer_incomplete_area(code, rel))
        self.items.append(finding)
        self._item_entries.append((finding, group_key))

    def finalize_sync(self) -> dict[str, Any]:
        deduped_items: list[tuple[Finding, str]] = []
        seen_state_items: set[tuple[str, str, str]] = set()
        for finding, group_key in self._item_entries:
            if finding["code"].startswith(("state.", "personalization.", "context.", "glossary.")):
                key = (finding["code"], finding["path"], group_key)
                if key in seen_state_items:
                    continue
                seen_state_items.add(key)
            deduped_items.append((finding, group_key))

        deduped_warnings: list[tuple[Finding, str]] = []
        seen_warnings: set[tuple[str, str, str]] = set()
        for finding, group_key in self._warning_entries:
            if finding["code"].startswith("state."):
                wkey = (finding["code"], finding["path"], group_key)
                if wkey in seen_warnings:
                    continue
                seen_warnings.add(wkey)
            deduped_warnings.append((finding, group_key))

        deduped_items.sort(key=lambda pair: (pair[0]["path"], pair[0]["line"], pair[0]["code"], pair[0]["message"], pair[1]))
        deduped_warnings.sort(key=lambda pair: (pair[0]["path"], pair[0]["line"], pair[0]["code"], pair[0]["message"], pair[1]))
        self.items = [finding for finding, _ in deduped_items]
        self.warnings = [finding for finding, _ in deduped_warnings]
        return build_sync_summary(deduped_items, deduped_warnings, incomplete_areas=self.incomplete_areas)

    def record_id(self, kind: str, identifier: str) -> None:
        self._ids[kind].add(identifier)

    def fact_source(self, path: Path, fact: FactSource) -> None:
        self.record_id("fact", fact["id"])
        source_path = fact["sourcePath"]
        if (not re.fullmatch("[0-9a-f]{64}", fact["sourceId"])
                or source_path not in (f"Sources/Originals/{fact['sourceId']}{ext}" for ext in inbox_core.EXTENSIONS)):
            self.add("fact_source_path", path, fact["cardLine"], "Проверьте ссылку факта на архивный текст.")
            return
        self._fact_sources[source_path][fact["line"]].append((fact["quote"], path, fact["cardLine"]))

    def check_evidence(self) -> None:
        for path, line, kind, identifier in self._destinations:
            if identifier not in self._ids[kind]:
                self.add("receipt_target_missing", path, line,
                         "Не удалось найти указанную в разборе карточку или факт по сохранённому ID.")
        for relative, citations in self._fact_sources.items():
            try:
                original = storage.inside_vault(self.root, relative)
                if not original.is_file():
                    for entries in citations.values():
                        for _, path, line in entries:
                            self.add("fact_source_missing", path, line, "Отсутствует текстовый оригинал факта.")
                    continue
                check_quotes(original, citations, self, "fact_quote_mismatch")
            except (ValueError, OSError):
                self.unreadable("fact_source_unreadable", self.root / relative, 1,
                                "Не удалось прочитать оригинал для сверки фактов.")

    def check_rules(self) -> int:
        """Inspect the same file that routing uses for each live direction."""
        routing = Routing(self.root)
        count = 0
        for direction in self._ids["direction"]:
            path = self.root / "Settings/Intake"
            try:
                path = routing.rule_path(direction)
            except (OSError, ValueError):
                self.unreadable("intake_rule_unreadable", path, 1, "Не удалось открыть путь правила разбора Inbox.")
                continue
            try:
                if not path.exists():
                    continue  # This direction uses the default rule.
                count += 1
                if not path.is_file():
                    raise OSError
                fields, _, lines = parse_rule_parts(path.read_bytes())
                if fields["direction"] != direction:
                    self.add("intake_rule_direction", path, lines["direction"],
                             "ID направления в правиле расходится с ID его карточки.")
            except OSError:
                self.unreadable("intake_rule_unreadable", path, 1, "Не удалось прочитать правило разбора Inbox.")
            except (ValueError, TypeError):
                self.add("intake_rule_invalid", path, 1, "Проверьте поля, разрешения и текст правила разбора Inbox.")
        return count


def _scan(root: Path, source_id: str | None) -> tuple[dict[str, object], list[Finding]]:
    report = Findings(root)
    checked = dict(cards=0, originals=0, receipts=0)
    if source_id is None:
        checked["rules"] = 0
        checked.update(report_coverage())
    try:
        with storage.vault_lock(root, write=False):
            journal = storage.tx_journal(root)
            if journal.exists() or journal.is_symlink():
                report.emit(
                    "unreadable", "transaction.pending", journal, 0,
                    "Незавершённая запись. Повторите проверку после восстановления при следующей записи.",
                    group="transaction.pending", area="transaction.pending",
                )
                sync = report.finalize_sync()
                pending_summary: dict[str, object] = {
                    "status": "incomplete",
                    "scope": "source" if source_id is not None else "vault",
                    "checked": checked,
                }
                if source_id is None:
                    pending_summary["sync"] = sync
                return pending_summary, report.items
            folders = ["Sources/Processed", "Sources/Originals"]
            if source_id is None:
                folders.extend(["Inbox", *storage.KINDS.values()])
            for folder in folders:
                try:
                    valid = storage.inside_vault(root, folder).is_dir()
                except (OSError, ValueError):
                    valid = False
                if not valid:
                    report.emit(
                        "unreadable", "vault_folder", root / folder, 0,
                        "Для проверки нужна доступная папка хранилища.",
                        group=f"vault_folder:{folder}", area=f"vault_folder:{folder}",
                    )
            checked.update(check_sources(root, report, source_id=source_id))
            if source_id is None:
                checked["cards"] = check_records(root, report, coverage=checked)
                checked["rules"] = report.check_rules()
                report.check_evidence()
                _check_schedule_policy(root, report)
                ops_recovery.audit_ops_state(root, report)
    except (ValueError, OSError):
        report.emit(
            "unreadable", "check_interrupted", root, 0,
            "Не удалось завершить чтение хранилища.",
            group="check_interrupted", area="check_interrupted",
        )
    sync = report.finalize_sync()
    status = "incomplete" if (report.incomplete or not sync["complete"]) else "issues" if report.items else "ok"
    summary: dict[str, object] = {"status": status, "scope": "source" if source_id is not None else "vault", "checked": checked}
    if source_id is None:
        summary["sync"] = sync
    if report.warnings:
        summary["warnings"] = report.warnings
    return summary, report.items


def _check_schedule_policy(root: Path, report: Findings) -> None:
    sched_rel = personalization_api.SCHEDULE_POLICY_PATH
    sched_path = root / sched_rel
    try:
        storage.inside_vault(root, sched_rel)
    except ValueError:
        report.unreadable(
            "schedule_policy.unreadable", sched_path, 1,
            "Файл политики расписания недоступен по обычному пути хранилища.",
        )
        return
    if os.path.islink(sched_path):
        report.unreadable(
            "schedule_policy.unreadable", sched_path, 1,
            "Файл политики расписания является символической ссылкой.",
        )
        return
    if not os.path.lexists(sched_path):
        return
    if not sched_path.is_file():
        report.add("schedule_policy.invalid", sched_path, 1, "Ожидался обычный Markdown-файл Settings/Schedule.md.")
        return
    try:
        raw = sched_path.read_bytes()
    except OSError:
        report.unreadable("schedule_policy.unreadable", sched_path, 1, "Не удалось прочитать Settings/Schedule.md.")
        return
    try:
        personalization_api.validate_schedule_policy_bytes(raw, strict_egress=True)
    except ValueError as err:
        report.add(
            "schedule_policy.invalid", sched_path, 1,
            f"Проверьте формат и поля политики расписания в Settings/Schedule.md ({err}).",
        )


def check_vault(root: str | Path, *, limit: int = brief.DEFAULT_LIMIT, offset: int = 0,
                snapshot: str | None = None, links: bool = False) -> dict[str, Any]:
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы от 1 до 100 и неотрицательное смещение.")
    root = Path(root).expanduser().resolve()
    if type(links) is not bool:
        raise ValueError("Параметр links должен быть логическим значением.")
    if links:
        if snapshot is not None:
            raise ValueError("Проверка ссылок выполняется отдельно, без снимка проверки целостности.")
        navigation, link_issues = check_navigation(root)
        return {**navigation, "checkedAt": datetime.now(timezone.utc).isoformat(),
                "issues": brief.page(link_issues, limit, offset)}
    if snapshot is not None and snapshot != "new":
        return check_snapshots.read(root, snapshot, limit, offset)
    summary, issues = _scan(root, None)
    if snapshot == "new":
        summary["checkedAt"] = datetime.now(timezone.utc).isoformat()
        try:
            summary = check_snapshots.save(root, summary, issues)
        except (OSError, ValueError):
            summary.update(snapshot=None, snapshotWarning="Не удалось сохранить проверку в локальном кеше. "
                           "Открытие следующей страницы потребует нового прохода.")
    return {**summary, "issues": brief.page(issues, limit, offset)}

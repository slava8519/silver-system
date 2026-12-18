"""Read-only integrity checks for a vault or one committed Inbox source."""

from __future__ import annotations

from collections import defaultdict
from typing import Any, TypedDict
from datetime import datetime, timezone
from pathlib import Path
import re

from . import check_snapshots
from .lifecycle.navigation import check_navigation
from .check_records import check_records
from ..inbox.receipts_api import Finding, QuoteRequest, SourceFindings, check_after_intake, check_quotes, check_sources
from ..core import brief, storage
from ..reports.api import report_coverage
from ..inbox import api as inbox_core
from ..inbox.api import Routing, parse_rule_parts


class FactSource(TypedDict):
    id: str
    sourceId: str
    sourcePath: str
    cardLine: int
    line: int
    quote: str


class Findings(SourceFindings):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self._ids: defaultdict[str, set[str]] = defaultdict(set)
        self._fact_sources: defaultdict[str, defaultdict[int, list[QuoteRequest]]] = defaultdict(lambda: defaultdict(list))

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
            if journal.exists():
                report.unreadable("transaction.pending", journal, 0,
                                  "Незавершённая запись. Повторите проверку после восстановления при следующей записи.")
                return {"status": "incomplete", "scope": "vault", "checked": checked}, report.items
            folders = ["Sources/Processed", "Sources/Originals"]
            if source_id is None:
                folders.extend(["Inbox", *storage.KINDS.values()])
            for folder in folders:
                try:
                    valid = storage.inside_vault(root, folder).is_dir()
                except (OSError, ValueError):
                    valid = False
                if not valid:
                    report.unreadable("vault_folder", root / folder, 0,
                                      "Для проверки нужна доступная папка хранилища.")
            checked.update(check_sources(root, report, source_id=source_id))
            if source_id is None:
                checked["cards"] = check_records(root, report, coverage=checked)
                checked["rules"] = report.check_rules()
                report.check_evidence()
    except (ValueError, OSError):
        report.unreadable("check_interrupted", root, 0, "Не удалось завершить чтение хранилища.")
    status = "incomplete" if report.incomplete else "issues" if report.items else "ok"
    report.items.sort(key=lambda item: (item["path"], item["line"], item["code"], item["message"]))
    report.warnings.sort(key=lambda item: (item["path"], item["line"], item["code"], item["message"]))
    summary: dict[str, object] = {"status": status, "scope": "source" if source_id is not None else "vault", "checked": checked}
    if report.warnings:
        summary["warnings"] = report.warnings
    return summary, report.items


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

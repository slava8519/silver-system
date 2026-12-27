"""Read-only integrity checks for content-addressed Inbox originals and receipts."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from io import TextIOWrapper
from typing import BinaryIO, TypedDict
from contextlib import contextmanager
import os
from pathlib import Path
import re
import stat
from urllib.parse import unquote

from ..core import brief, storage
from . import inbox_core, receipt_authors
from ..people import api as people


_DIGEST = re.compile(r"[0-9a-f]{64}")
_DESTINATION = re.compile(r"<!-- (person|fact)-id: (.+) -->")


class Finding(TypedDict):
    code: str
    path: str
    line: int
    message: str


QuoteRequest = tuple[str, Path, int]


class SourceFindings:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.items: list[Finding] = []
        self.warnings: list[Finding] = []
        self.incomplete = False
        self._destinations: list[tuple[Path, int, str, str]] = []

    def add(self, code: str, path: Path, line: int, message: str) -> None:
        self.items.append({"code": code, "path": path.relative_to(self.root).as_posix(),
                           "line": line, "message": message})

    def warn(self, code: str, path: Path, line: int, message: str) -> None:
        self.warnings.append({"code": code, "path": path.relative_to(self.root).as_posix(),
                              "line": line, "message": message})

    def unreadable(self, code: str, path: Path, line: int, message: str) -> None:
        self.incomplete = True
        self.add(code, path, line, message)

    def destination(self, path: Path, line: int, kind: str, identifier: str) -> None:
        self._destinations.append((path, line, kind, identifier))


@contextmanager
def _regular_file(path: Path) -> Iterator[BinaryIO]:
    def open_regular(name: str, flags: int) -> int:
        return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))

    if path.is_symlink():
        raise OSError("Символическая ссылка")
    with open(path, "rb", opener=open_regular) as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise OSError("Ожидался обычный файл")
        yield stream


def _entries(root: Path, subfolder: str, report: SourceFindings, source_id: str | None) -> list[Path] | None:
    try:
        directory = storage.inside_vault(root, Path("Sources") / subfolder)
    except ValueError:
        return None  # The caller checks the vault's directory structure.
    try:
        if not directory.is_dir():
            return None
        if source_id and subfolder == "Processed":
            receipt = directory / (source_id + ".md")
            try:
                receipt.lstat()
            except FileNotFoundError:
                return []
            return [receipt]
        return sorted(p for p in directory.iterdir() if (source_id is None or p.stem == source_id)
                      and _DIGEST.fullmatch(p.stem))
    except OSError:
        report.unreadable("source_directory_unreadable", directory, 0, "Не удалось перечислить файлы.")
        return None


def receipt_header_error(lines: Sequence[str], digest: str) -> int:
    """Return the header's first invalid line, or zero for a valid receipt."""
    if not lines or lines[0] != "---":
        return 1
    required = {"type": "processed_source", "schema_version": "1", "source_id": digest}
    found: dict[str, str] = {}
    for number, row in enumerate(lines[1:], 2):
        if row == "---":
            return 0 if set(required).issubset(found) else number
        key, sep, value = row.partition(":")
        if not sep or key not in (*required, "inbox_path"):
            continue
        try:
            value = storage.parse_scalar(value)
        except ValueError:
            return number
        if key in found or (key in required and value != required[key]):
            return number
        if key == "inbox_path" and not inbox_core.is_stored_path(value, "Inbox"):
            return number
        found[key] = value
    return 1


def _broken_event(markers: list[tuple[int, str]], digest: str) -> int:
    # The journal reader rejects the first invalid event and all longer prefixes.
    lo, hi = 0, len(markers) - 1
    while lo < hi:
        middle = (lo + hi) // 2
        try:
            inbox_core.read_journal("\n".join(row for _, row in markers[:middle + 1]).encode(), digest)
        except (ValueError, RecursionError):
            hi = middle
        else:
            lo = middle + 1
    return markers[lo][0]


def check_quotes(original: Path, requests: Mapping[int, Sequence[QuoteRequest]], report: SourceFindings, code: str) -> None:
    """Match receipt and card citations using the same Unicode line boundaries as Inbox."""
    pending = dict(requests)
    try:
        with _regular_file(original) as raw, TextIOWrapper(raw, encoding="utf-8-sig", newline="") as stream:
            number = 0
            for physical_line in stream:
                for line in physical_line.splitlines():
                    number += 1
                    selected = pending.pop(number, ())
                    for quote, path, location in selected:
                        if quote not in line:
                            report.add(code, path, location, f"Цитата отсутствует в строке {number} оригинала.")
                if not pending:
                    break
    except OSError:
        report.unreadable("source_unreadable", original, 1, "Не удалось прочесть строки оригинала.")
        return
    except UnicodeError:
        report.add("source_encoding", original, 1, "Цитата ссылается на строки оригинала с повреждённой кодировкой.")
        return
    for number, items in pending.items():
        for _, path, location in items:
            report.add(code, path, location, f"В оригинале отсутствует строка {number}.")


def _check_receipt(root: Path, receipt: Path, original: Path | None, report: SourceFindings) -> None:
    try:
        with _regular_file(receipt) as stream:
            raw = stream.read()
    except OSError:
        report.unreadable("receipt_unreadable", receipt, 1, "Не удалось прочесть обычный файл разбора.")
        return
    try:
        # Batch markers are delimited by byte newlines. Other Unicode line
        # separators can occur inside their JSON string values.
        lines = [line.decode("utf-8") for line in raw.removeprefix(storage.BOM_UTF8).splitlines()]
    except UnicodeError:
        report.add("receipt_encoding", receipt, 1, "Текст разбора повреждён или сохранён вне UTF-8.")
        return
    bad_line = receipt_header_error(lines, receipt.stem)
    if bad_line:
        report.add("receipt_header", receipt, bad_line, "Сверьте шапку разбора и ID источника с именем файла.")
        return
    try:
        remainder = inbox_core.manual_remainder(raw, root=root, digest=receipt.stem)
        if remainder and original:
            location = next((i for i, line in enumerate(lines, 1) if line.startswith(inbox_core.REMAINDER_MARKER)), 1)
            # The marker is sorted. Existence of its last line covers all previous coordinates.
            check_quotes(original, {remainder["lines"][-1]: [("", receipt, location)]}, report, "receipt_remaining")
    except ValueError:
        location = next((i for i, line in enumerate(lines, 1) if line.startswith(inbox_core.REMAINDER_MARKER)), 1)
        report.add("receipt_remaining", receipt, location, "Проверьте отметку оставшихся строк ручного разбора.")
    markers = []
    md_has_fact = False
    for number, row in enumerate(lines, 1):
        destination = _DESTINATION.fullmatch(row)
        if destination:
            report.destination(receipt, number, destination[1], unquote(destination[2]))
            if destination[1] == "fact":
                md_has_fact = True
        elif row.startswith(inbox_core.BATCH_MARKER):
            markers.append((number, row))

    state_data = None
    try:
        state_data = inbox_core.load_receipt_state(root, receipt.stem)
    except storage.ConflictError:
        report.add("receipt_journal", receipt, 1, "Повреждён файл состояния разбора.")
        return

    state_events = []
    state_has_fact = False
    if state_data is not None:
        for pid in (state_data.get("participants") or ()):
            if isinstance(pid, str) and pid:
                report.destination(receipt, 1, "person", pid)
        for fid in (state_data.get("facts") or ()):
            if isinstance(fid, str) and fid:
                report.destination(receipt, 1, "fact", fid)
                state_has_fact = True
        if isinstance(state_data.get("events"), list):
            state_events = list(state_data["events"])

    body_start = next((i for i, row in enumerate(lines[1:], 2) if row == "---"), len(lines))
    has_body_prose = any(
        row.strip() and not row.startswith("<!-- ")
        for row in lines[body_start:]
    )
    if (not markers and not md_has_fact and not has_body_prose) or (
        not markers and not state_events and not md_has_fact and not state_has_fact
    ):
        report.add("receipt_empty", receipt, 1,
                   "В разборе отсутствуют метки фактов и журнал обработки. Сверьте квитанцию с оригиналом.")
        return
    if not markers and not state_events:
        return
    try:
        jobs, _ = inbox_core.read_journal(raw, receipt.stem, root=root)
        if state_data and "authorCorrections" in state_data:
            receipt_authors.clarification_authors(root, receipt.stem)
    except (ValueError, RecursionError):
        loc = _broken_event(markers, receipt.stem) if markers else 1
        report.add("receipt_journal", receipt, loc,
                   "Нарушена последовательность или структура служебных строк разбора.")
        return
    requested: defaultdict[int, list[QuoteRequest]] = defaultdict(list)
    legacy_events = [(number, people.parse_markup(row, inbox_core.BATCH_MARKER)) for number, row in markers]
    if legacy_events and state_events and len(state_events) >= len(legacy_events) and state_events[:len(legacy_events)] == [ev for _, ev in legacy_events]:
        parsed_events = [*legacy_events, *((1, ev) for ev in state_events[len(legacy_events):])]
    else:
        parsed_events = [*legacy_events, *((1, ev) for ev in state_events)]
    for number, event in parsed_events:
        if event["op"] == "step":
            step = event["result"]
            kind = step["kind"]
            target = "project" if kind in inbox_core.PROJECT_ACTIONS else "person" if kind == "person" else None
            if target:
                identifier = step.get(target)
                if people.is_single_line(identifier):
                    report.destination(receipt, number, target, identifier)
                else:
                    report.add("receipt_destination", receipt, number, "В применённом действии отсутствует ID адресата.")
        elif event["op"] == "begin":
            job = jobs[event["job"]]
            if not job["done"]:
                report.add("receipt_unfinished", receipt, number,
                           "Пакетный разбор прерван. Продолжите обработку входящих, чтобы завершить его.")
            if original and event["source_path"] != original.relative_to(root).as_posix():
                report.add("receipt_source_path", receipt, number, "Путь оригинала в разборе расходится с архивом.")
            steps = job["steps"]
            for idx, action in enumerate(event["actions"]):
                step = steps.get(str(idx), steps.get(idx))
                if step and step.get("kind") == "triage" and action["kind"] != "triage":
                    continue
                line, quote = action["line"], action["quote"]
                if line == 0 and quote == "" and action["kind"] in ("triage", "context", "transcript"):
                    continue  # Unreadable materials and binary attachments carry no source line.
                if line < 1 or not quote.strip():
                    report.add("receipt_quote", receipt, number, "Для действия отсутствуют строка или цитата оригинала.")
                else:
                    requested[line].append((quote, receipt, number))
    if original and requested:
        check_quotes(original, requested, report, "receipt_quote")


def check_sources(root: Path, report: SourceFindings, *, source_id: str | None = None) -> dict[str, int]:
    root = Path(root).resolve()
    if source_id is not None and (not isinstance(source_id, str) or not _DIGEST.fullmatch(source_id)):
        raise ValueError("Некорректный ID оригинала.")
    entries = _entries(root, "Originals", report, source_id)
    archives = defaultdict(list)
    verified = {}
    for path in entries or ():
        if not inbox_core.ARCHIVE_SUFFIX.fullmatch(path.suffix):
            continue
        digest = path.stem
        archives[digest].append(path)
        try:
            if path.is_symlink():
                raise OSError()
            actual, _ = inbox_core.file_digest(path)
        except (ValueError, OSError):
            report.unreadable("source_unreadable", path, 0, "Не удалось прочесть обычный файл оригинала.")
            continue
        if actual != digest:
            report.add("source_digest", path, 0, "SHA-256 содержимого расходится с ID оригинала.")
        else:
            verified[digest] = path
    for digest, paths in archives.items():
        if len(paths) > 1:
            report.add("source_ambiguous", paths[0], 0, f"Одному ID соответствуют оригиналы в {len(paths)} файлах.")
            verified.pop(digest, None)
    processed = _entries(root, "Processed", report, source_id)
    receipts = [p for p in processed or () if p.suffix == ".md"]
    if source_id and processed is not None and not receipts:
        expected = root / "Sources/Processed" / (source_id + ".md")
        report.add("receipt_missing", expected, 0, "Для завершённого разбора отсутствует ожидаемая квитанция.")
    for receipt in receipts:
        if entries is not None and receipt.stem not in archives:
            report.add("source_missing", receipt, 1, "Для этого разбора отсутствует архивный оригинал.")
        _check_receipt(root, receipt, verified.get(receipt.stem), report)
    return {"receipts": len(receipts), "originals": sum(map(len, archives.values()))}


def check_after_intake(root: Path | str, source_id: str) -> dict[str, object]:
    """Check the archived version returned by a successful write or replay."""
    if not isinstance(source_id, str) or not _DIGEST.fullmatch(source_id):
        raise ValueError("Для проверки разбора нужен ID сохранённого оригинала.")
    resolved = Path(root).expanduser().resolve()
    report = SourceFindings(resolved)
    checked = dict(cards=0, originals=0, receipts=0)
    try:
        with storage.vault_lock(resolved, write=False):
            for folder in ("Sources/Processed", "Sources/Originals"):
                try:
                    valid = storage.inside_vault(resolved, folder).is_dir()
                except (OSError, ValueError):
                    valid = False
                if not valid:
                    report.unreadable("vault_folder", resolved / folder, 0,
                                      "Для проверки нужна доступная папка хранилища.")
            checked.update(check_sources(resolved, report, source_id=source_id))
    except (ValueError, OSError):
        report.unreadable("check_interrupted", resolved, 0, "Не удалось завершить чтение хранилища.")
    status = "incomplete" if report.incomplete else "issues" if report.items else "ok"
    report.items.sort(key=lambda item: (item["path"], item["line"], item["code"], item["message"]))
    return {"status": status, "scope": "source", "checked": checked, "issues": brief.page(report.items, 1)}

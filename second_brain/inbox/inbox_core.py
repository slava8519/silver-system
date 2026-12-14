"""Low-level Inbox file helpers, original readers, and receipt/journal parsers."""

from __future__ import annotations

from typing import Any, BinaryIO, Iterable, Iterator, Sequence

import hashlib
import io
import os
from pathlib import Path
import re
import stat

from ..core import state_store, storage
from ..core.originals import (
    ARCHIVE_SUFFIX as ARCHIVE_SUFFIX, EXTENSIONS as EXTENSIONS,
    bytes_digest as bytes_digest, decode_lines as decode_lines,
    ensure_inbox_folders as ensure_inbox_folders, original_path as original_path,
    original_text as original_text,
)
from ..people import api as people


REMAINDER_MARKER = "<!-- inbox-remaining: "
HEADING_RE = re.compile(r"^\s{0,3}#{1,6}(?:\s|$)")
SECTION_LABELS = {
    "", "встреча", "встреча команды", "протокол", "протокол встречи", "повестка",
    "участники", "итоги", "решения", "договорённости", "следующие шаги",
    "контекст", "заметки", "вопросы", "расшифровка", "стенограмма",
    "meeting", "meeting notes", "minutes", "agenda", "attendees", "decisions",
    "action items", "next steps", "notes", "transcript",
}
TRANSCRIPT_HEADING_RE = re.compile(
    r"# Расшифровка \[исходного вложения\]\(\.\./\.\./Sources/Originals/([0-9a-f]{64})\.[a-z0-9]{1,16}\)")
KINDS = {"role": "Роль", "fact": "Факт", "observation": "Наблюдение"}
VISIBILITY = {"shared": "Общее", "personal": "Личное"}

BATCH_MARKER = "<!-- inbox-batch: "
INITIAL_JOB = "initial"
_WINDOW_JOB = re.compile(r"^window:(\d+)-(\d+)$")
DECISION_FIELDS = {
    "person": ("direction", "fact_kind", "visibility"),
    "project": ("direction", "project", "field", "expected_revision", "value"),
    "project_event": ("direction", "project", "expected_revision"),
    "direction": ("direction", "field", "expected_revision", "value"),
    "direction_event": ("direction", "expected_revision"),
    "direction_desk": ("direction", "expected_revision"),
}
PROJECT_ACTIONS = ("project", "project_event")
DIRECTION_ACTIONS = ("direction", "direction_event", "direction_desk")

# Only failures of a verified write attempt can enter this lane. A user-supplied
# triage reason, even if it quotes a diagnostic verbatim, is never a retry token.
_TECHNICAL_FAILURES = {
    "Проект изменился. Перечитайте карточку и сверьте решение.": "revision_conflict",
    "Направление изменилось. Перечитайте карточку и сверьте решение.": "revision_conflict",
    "Правила направления изменились. Сверьте фрагмент с текущими правилами.": "rule_conflict",
    "Дата события должна быть подтверждена цитатой источника.": "unconfirmed_date",
    "Укажите точную цитату из выбранной строки (до 600 символов).": "invalid_quote",
    "Цитата события не совпадает со строкой оригинала.": "invalid_quote",
}


def retry_code(action: dict[str, Any], reason: str) -> str | None:
    if action.get("kind") not in (*PROJECT_ACTIONS, *DIRECTION_ACTIONS):
        return None
    if reason.startswith("Проверьте основание даты события. "):
        return "unconfirmed_date"
    return _TECHNICAL_FAILURES.get(reason)


def _destinations(action: dict[str, Any]) -> list[tuple[Any, ...]]:
    targets = action.get("targets", [])
    if not isinstance(targets, list) or not all(isinstance(t, dict) for t in targets):
        raise ValueError("Для targets укажите список объектов.")
    return [(t.get("kind"), t.get("id"), t.get("plan_id")) for t in targets]


def retry_target(
    jobs: dict[str, dict[str, Any]], question: dict[str, Any], actions: list[dict[str, Any]],
) -> str:
    """Bind the repair to the failed operation, never to a free-form owner question."""
    for job in jobs.values():
        for index, result in job["steps"].items():
            if result.get("id") != question["id"] or result["kind"] != "triage":
                continue
            previous = job["actions"][index]
            code = retry_code(previous, result["reason"])
            if not code or question["status"] != "open" or not job["done"]:
                raise storage.ConflictError("Для этого фрагмента нужен ответ владельца или завершение разбора.")
            if len(actions) != 1 or not isinstance(actions[0], dict) or any(
                previous.get(key) != actions[0].get(key)
                for key in ("kind", "line", "direction", "project", "field", "value", "fact_key")
            ):
                raise ValueError("Повтор должен относиться к тому же действию, строке и карточке.")
            if _destinations(previous) != _destinations(actions[0]):
                raise ValueError("Технический повтор не меняет адресатов записи.")
            return code
    raise storage.ConflictError("Не найден исходный шаг технического повтора.")


def file_digest(path: Path, destination: BinaryIO | None = None) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as reader:
        if not stat.S_ISREG(os.fstat(reader.fileno()).st_mode):
            raise ValueError("В Inbox ожидается обычный файл.")
        for chunk in iter(lambda: reader.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
            if destination is not None:
                destination.write(chunk)
    return digest.hexdigest(), size


def frontmatter_formatting(lines: Sequence[str]) -> set[int]:
    """Identify formatting in a leading properties block, preserving original line numbers."""
    if not lines or lines[0].rstrip() != "---":
        return set()
    formatting = {1}
    has_property = skip_value = False
    for number, line in enumerate(lines[1:], 2):
        if line.rstrip() in ("---", "..."):
            return formatting | {number} if has_property else set()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0].isspace() or line.startswith("- "):
            if not has_property:
                return set()
            if skip_value:
                formatting.add(number)
            continue
        field = re.fullmatch(r"([^:#]+):(?:[ \t]+(.*)|$)", line)
        if not field:
            return set()
        has_property = True
        key = field[1].strip(" \"'").casefold()
        value = (field[2] or "").strip(" \"'").casefold()
        skip_value = key in ("cssclasses", "cssclass")
        document_kind = key == "type" and value in ("meeting", "minutes", "note", "встреча", "протокол", "заметка")
        if skip_value or document_kind:
            formatting.add(number)
    return set()


def review_lines(lines: Sequence[str], *, markdown: bool = True) -> set[int]:
    formatting = frontmatter_formatting(lines) if markdown else set()
    result = set()
    for number, line in enumerate(lines, 1):
        if number in formatting or not line.strip() or TRANSCRIPT_HEADING_RE.fullmatch(line):
            continue
        heading = HEADING_RE.match(line)
        if heading:
            label = re.sub(r"(?:^|\s)#+\s*$", "", line[heading.end():]).strip().rstrip(":").casefold()
            if label in SECTION_LABELS:
                continue
        result.add(number)
    return result


def is_stored_path(value: object, folder: str) -> bool:
    if not isinstance(value, str) or "\0" in value:
        return False
    path = Path(value)
    return (not path.is_absolute() and len(path.parts) >= 2 and path.parts[0] == folder
            and all(not part.startswith(".") for part in path.parts))


def question_id(digest: str, job: str, index: int) -> str:
    suffix = hashlib.sha256(f"{job}/{index}".encode()).hexdigest()[:20]
    return f"{digest}:{suffix}"


def attachment_actions(actions: list[dict[str, Any]], question: bool) -> list[dict[str, Any]]:
    empty = {"line": 0, "quote": ""}
    if not actions:
        return [{**empty, "kind": "triage", "reason": "Как разобрать это вложение? Нужны текст или уточнение."}]
    if len(actions) == 1 and isinstance(actions[0], dict):
        action = actions[0]
        if action == {**empty, "kind": "context"} and question:
            return actions
        if action.get("quote") == "" and type(action.get("line")) is int and action["line"] == 0:
            if action.get("kind") == "triage" and people.is_single_line(action.get("reason")):
                return actions
            if action.get("kind") == "transcript":
                text = action.get("text")
                if isinstance(text, str) and text.strip() and "\0" not in text:
                    return actions
    raise ValueError("Для вложения нужна одна расшифровка или вопрос со строкой 0 и пустой цитатой.")


def window_job_name(start: int, end: int) -> str:
    return f"window:{start}-{end}"


def parse_window_job(name: str) -> tuple[int, int] | None:
    if not isinstance(name, str):
        return None
    match = _WINDOW_JOB.fullmatch(name)
    if not match:
        return None
    start, end = int(match.group(1)), int(match.group(2))
    return (start, end) if 1 <= start <= end else None


def window_remaining(jobs: dict[str, dict[str, Any]]) -> list[int] | None:
    """Return remaining line numbers from the latest completed window job, or None if not windowed."""
    if not jobs or INITIAL_JOB in jobs:
        return None
    latest = None
    for name, job in jobs.items():
        if parse_window_job(name) is None:
            continue
        if job.get("done") and isinstance(job.get("remaining"), list):
            latest = list(job["remaining"])
    return latest


def load_receipt_state(root: Path | None, digest: str | None) -> dict[str, Any] | None:
    if root is None or not digest:
        return None
    data = state_store.read_state(Path(root), "receipt", digest)
    if data is None:
        return None
    if not isinstance(data, dict):
        raise storage.ConflictError("Повреждён файл состояния разбора.")
    return dict(data)


def _replay_begin(event: dict[str, Any], digest: str, jobs: dict[str, dict[str, Any]],
                 questions: dict[str, dict[str, Any]]) -> None:
    name, path, source = event["job"], event["path"], event["source_path"]
    window_bounds = parse_window_job(name)
    first_job = next(iter(jobs.values()), None)
    if (name in jobs or (name != INITIAL_JOB and window_bounds is None and name not in questions)
            or not is_stored_path(path, "Inbox") or not isinstance(source, str)
            or not re.fullmatch(rf"Sources/Originals/{digest}\.[a-z0-9]{{1,16}}", source)
            or (first_job is not None and (path != first_job["path"] or source != first_job["source_path"]))
            or not isinstance(event["actions"], list)
            or not all(isinstance(a, dict) and a.get("kind") in (*DECISION_FIELDS, "triage", "context", "transcript")
                       and type(a.get("line")) is int and isinstance(a.get("quote"), str)
                       for a in event["actions"])):
        raise ValueError()
    if window_bounds is not None:
        win = event.get("window")
        if win != [window_bounds[0], window_bounds[1]]:
            raise ValueError()
    if Path(path).suffix.lower() not in EXTENSIONS:
        if window_bounds is not None or not event["actions"] or attachment_actions(event["actions"], name != INITIAL_JOB) != event["actions"]:
            raise ValueError()
    elif any(action["kind"] == "transcript" for action in event["actions"]):
        raise ValueError()
    if "retry" in event and (event.get("actor") != "ai"
                             or retry_target(jobs, questions[name], event["actions"]) != event["retry"]):
        raise ValueError()
    jobs[name] = {**event, "steps": {}, "done": False}


def _replay_step(event: dict[str, Any], digest: str, jobs: dict[str, dict[str, Any]],
                 questions: dict[str, dict[str, Any]]) -> None:
    name, index, result = event["job"], event["index"], event["result"]
    job = jobs[name]
    if (job["done"] or type(index) is not int or index != len(job["steps"])
            or index >= len(job["actions"]) or result["line"] != job["actions"][index]["line"]
            or result["quote"] != job["actions"][index]["quote"]
            or result["kind"] not in (job["actions"][index]["kind"], "triage")):
        raise ValueError()
    job["steps"][index] = result
    if result["kind"] == "triage":
        if (result["id"] != question_id(digest, name, index) or result["path"] != job["path"]
                or result["revision"] != digest or result["source_path"] != job["source_path"]
                or not people.is_single_line(result["reason"])):
            raise ValueError()
        question = {**result, "status": "open"}
        code = retry_code(job["actions"][index], result["reason"])
        if code:
            question.update(reasonCode=code, retryable=True)
        questions[result["id"]] = question
    if result["kind"] in PROJECT_ACTIONS and not all(isinstance(result[k], str) for k in
            ("project", "initial_revision", "chain_revision", "path", "revision")):
        raise ValueError()
    if result["kind"] in DIRECTION_ACTIONS and not all(isinstance(result[k], str) for k in
            ("direction", "initial_revision", "chain_revision", "path", "revision")):
        raise ValueError()
    if result["kind"] in ("project", "direction") and not all(isinstance(result[k], str) for k in ("field", "value")):
        raise ValueError()
    if result["kind"] in ("project_event", "direction_event", "direction_desk") and not isinstance(result["eventId"], str):
        raise ValueError()
    if result["kind"] == "transcript" and result["path"] != f"Inbox/Transcripts/{digest}.md":
        raise ValueError()


def _replay_journal_events(
    event_rows: Iterable[tuple[dict[str, Any], bytes]], digest: str,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Validate and replay (event_dict, raw_bytes_for_revision) pairs into (jobs, questions)."""
    jobs: dict[str, dict[str, Any]] = {}
    questions: dict[str, dict[str, Any]] = {}
    try:
        for event, rev_bytes in event_rows:
            if not isinstance(event, dict):
                raise ValueError()
            op = event["op"]
            if op == "begin":
                _replay_begin(event, digest, jobs, questions)
            elif op == "step":
                _replay_step(event, digest, jobs, questions)
            elif op == "end":
                job = jobs[event["job"]]
                if job["done"] or len(job["steps"]) != len(job["actions"]):
                    raise ValueError()
                if parse_window_job(event["job"]) is not None and "remaining" in event:
                    rem = event["remaining"]
                    if (not isinstance(rem, list)
                            or any(type(n) is not int or n < 1 for n in rem)
                            or sorted(set(rem)) != rem):
                        raise ValueError()
                    job["remaining"] = rem
                job["done"] = True
                questions.pop(event["job"], None)
            elif op in ("clarify", "correct"):
                item = questions[event["id"]]
                if (item["id"] in jobs or event.get("author", "owner") != "owner"
                        or not people.is_single_line(event["clarification"])
                        or (op == "clarify" and item["status"] != "open")
                        or (op == "correct" and (item["status"] != "ready"
                            or event["previous"] != item["clarification_revision"]))):
                    raise ValueError()
                item.update(status="ready", author="owner", clarification=event["clarification"], retryable=False,
                            clarification_revision=bytes_digest(rev_bytes), corrected=op == "correct")
            else:
                raise ValueError()
    except (ValueError, TypeError, KeyError, IndexError) as error:
        raise storage.ConflictError("Повреждены служебные строки разбора. Сверьте файл разбора в Obsidian.") from error
    return jobs, questions


def journal_rows(
    previous: bytes | None, digest: str, *, root: Path | None = None,
) -> list[tuple[dict[str, Any], bytes]]:
    """Merge old and new storage without recomputing a legacy answer's original bytes."""
    legacy_rows = []
    if previous and BATCH_MARKER.encode() in previous:
        try:
            for row in previous.splitlines():
                if not row.startswith(BATCH_MARKER.encode()):
                    continue
                event = people.parse_markup(row.decode("utf-8"), BATCH_MARKER)
                legacy_rows.append((event, row))
        except (ValueError, UnicodeDecodeError) as error:
            raise storage.ConflictError("Повреждены служебные строки разбора. Сверьте файл разбора в Obsidian.") from error
    state_rows = []
    state_data = load_receipt_state(root, digest)
    if state_data is not None and "events" in state_data:
        raw_events = state_data["events"]
        if not isinstance(raw_events, list):
            raise storage.ConflictError("Повреждены служебные строки разбора. Сверьте файл разбора в Obsidian.")
        for event in raw_events:
            if not isinstance(event, dict):
                raise storage.ConflictError("Повреждены служебные строки разбора. Сверьте файл разбора в Obsidian.")
            state_rows.append((event, people.format_marker(BATCH_MARKER, event).encode("utf-8")))
    if legacy_rows and state_rows and len(state_rows) >= len(legacy_rows):
        if [ev for ev, _ in state_rows[:len(legacy_rows)]] == [ev for ev, _ in legacy_rows]:
            event_rows = state_rows
        else:
            event_rows = [*legacy_rows, *state_rows]
    else:
        event_rows = [*legacy_rows, *state_rows]
    return event_rows


def read_journal(
    previous: bytes | None, digest: str, *, root: Path | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Rebuild jobs and questions from legacy Markdown comments and/or Settings/State/receipts/."""
    return _replay_journal_events(journal_rows(previous, digest, root=root), digest)


def _validate_remainder(state: object, *, has_batch: bool) -> dict[str, Any]:
    if (has_batch or not isinstance(state, dict)
            or not is_stored_path(state.get("path"), "Inbox")
            or Path(state["path"]).suffix.lower() not in EXTENSIONS
            or not isinstance(state.get("lines"), list) or not state["lines"]
            or any(type(n) is not int or n < 1 for n in state["lines"])
            or sorted(set(state["lines"])) != state["lines"]):
        raise ValueError("Invalid remainder state")
    return state


def manual_remainder(raw: bytes | None, *, root: Path | None = None, digest: str | None = None) -> dict[str, Any] | None:
    """Read the optional line selection from legacy marker OR Settings/State/receipts/."""
    if raw and REMAINDER_MARKER.encode() in raw:
        markers = [row.decode() for row in raw.splitlines() if row.startswith(REMAINDER_MARKER.encode())]
        if markers:
            try:
                marker, = markers
                state = people.parse_markup(marker, REMAINDER_MARKER)
                has_batch = any(row.startswith(BATCH_MARKER.encode()) for row in raw.splitlines())
                return _validate_remainder(state, has_batch=has_batch)
            except (KeyError, TypeError, ValueError) as error:
                raise storage.ConflictError("Проверьте отметку оставшихся строк в квитанции разбора.") from error
    if root is not None and digest:
        state_data = load_receipt_state(root, digest)
        if state_data is not None and state_data.get("remaining") is not None:
            has_batch = bool(state_data.get("events")) or bool(raw and BATCH_MARKER.encode() in raw)
            try:
                return _validate_remainder(state_data["remaining"], has_batch=has_batch)
            except (KeyError, TypeError, ValueError) as error:
                raise storage.ConflictError("Проверьте отметку оставшихся строк в квитанции разбора.") from error
    return None


def receipt_participants_and_facts(root: Path, previous: bytes | None, digest: str) -> tuple[set[str], set[str]]:
    """Return (participant_ids, fact_ids) from Settings/State/receipts/ + legacy receipt markers."""
    participants = set()
    facts = set()
    if previous:
        for line in previous.decode("utf-8", errors="replace").splitlines():
            if line.startswith("<!-- person-id: ") and line.endswith(" -->"):
                participants.add(line[len("<!-- person-id: "):-4].strip())
            elif line.startswith("<!-- fact-id: ") and line.endswith(" -->"):
                facts.add(line[len("<!-- fact-id: "):-4].strip())
    state_data = load_receipt_state(root, digest)
    if state_data is not None:
        if isinstance(state_data.get("participants"), list):
            participants.update(x for x in state_data["participants"] if isinstance(x, str) and x)
        if isinstance(state_data.get("facts"), list):
            facts.update(x for x in state_data["facts"] if isinstance(x, str) and x)
    return participants, facts


def without_remainder(text: str) -> str:
    return "".join(line for line in text.splitlines(keepends=True) if not line.startswith(REMAINDER_MARKER))


def incoming_path(root: Path, name: str, *, attachments: bool = False, missing_ok: bool = False) -> Path:
    if not isinstance(name, str) or not name or "\0" in name:
        raise ValueError("Укажите путь к файлу в Inbox.")
    path = Path(name)
    if (path.is_absolute() or len(path.parts) < 2 or path.parts[0] != "Inbox"
            or any(part.startswith(".") for part in path.parts)):
        raise ValueError("Нужен относительный путь к файлу внутри Inbox.")
    if not attachments and path.suffix.lower() not in EXTENSIONS:
        raise ValueError("Для вложения откройте сам файл. Построчный просмотр доступен для Markdown и TXT.")
    file = storage.inside_vault(root, path)
    if not file.is_file() and not (missing_ok and not file.exists()):
        raise FileNotFoundError("Входящий файл не найден.")
    return file


def receipt_path(root: Path, source_id: str) -> Path:
    return storage.inside_vault(root, Path("Sources/Processed") / (source_id + ".md"))


def receipt_bytes(path: Path, source_id: str) -> bytes | None:
    if not path.exists():
        return None
    data = path.read_bytes()
    with io.BytesIO(data) as stream:
        if not storage.frontmatter_start(stream.readline()):
            raise storage.ConflictError("У существующего разбора изменилась шапка.")
        ids = []
        for raw in stream:
            line = raw.rstrip(b"\r\n")
            if line == b"---":
                break
            if line.startswith(b"source_id:"):
                ids.append(storage.parse_scalar(line.partition(b":")[2].decode("utf-8")))
        else:
            raise storage.ConflictError("У существующего разбора изменилась шапка.")
    if ids != [source_id]:
        raise storage.ConflictError("Существующий разбор указывает на другой источник.")
    return data


def list_inbox_files(root: Path) -> Iterator[Path]:
    for parent_name, dirs, files in os.walk(storage.inside_vault(root, "Inbox")):
        parent = Path(parent_name)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (parent / d).is_symlink())
        for name in sorted(files):
            file = parent / name
            if name.startswith(".") or file.is_symlink() or not file.is_file():
                continue
            yield file

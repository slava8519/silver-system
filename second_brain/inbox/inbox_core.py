"""Low-level Inbox file helpers, original readers, and receipt/journal parsers."""

import hashlib
import io
import os
from pathlib import Path
import re
import stat

from ..core import state_store, storage
from ..people import people


EXTENSIONS = {".md", ".txt"}
ARCHIVE_SUFFIX = re.compile(r"\.[a-z0-9]{1,16}\Z")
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


def bytes_digest(data):
    return hashlib.sha256(data).hexdigest()


def file_digest(path, destination=None):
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


def decode_lines(data):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError("Для разбора нужен текстовый файл в UTF-8.") from error
    if "\0" in text:
        raise ValueError("Во входящем файле обнаружены двоичные данные.")
    return text.splitlines()


def frontmatter_formatting(lines):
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


def review_lines(lines, *, markdown=True):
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


def is_stored_path(value, folder):
    if not isinstance(value, str) or "\0" in value:
        return False
    path = Path(value)
    return (not path.is_absolute() and len(path.parts) >= 2 and path.parts[0] == folder
            and all(not part.startswith(".") for part in path.parts))


def question_id(digest, job, index):
    suffix = hashlib.sha256(f"{job}/{index}".encode()).hexdigest()[:20]
    return f"{digest}:{suffix}"


def attachment_actions(actions, question):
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


def window_job_name(start, end):
    return f"window:{start}-{end}"


def parse_window_job(name):
    if not isinstance(name, str):
        return None
    match = _WINDOW_JOB.fullmatch(name)
    if not match:
        return None
    start, end = int(match.group(1)), int(match.group(2))
    return (start, end) if 1 <= start <= end else None


def window_remaining(jobs):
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


def load_receipt_state(root, digest):
    if root is None or not digest:
        return None
    data = state_store.read_state(Path(root), "receipt", digest)
    if data is None:
        return None
    if not isinstance(data, dict):
        raise storage.ConflictError("Повреждён файл состояния разбора.")
    return data


def _replay_journal_events(event_rows, digest):
    """Validate and replay (event_dict, raw_bytes_for_revision) pairs into (jobs, questions)."""
    jobs, questions = {}, {}
    try:
        for event, rev_bytes in event_rows:
            if not isinstance(event, dict):
                raise ValueError()
            op = event["op"]
            if op == "begin":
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
                jobs[name] = {**event, "steps": {}, "done": False}
            elif op == "step":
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
                    questions[result["id"]] = {**result, "status": "open"}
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
                if (item["id"] in jobs or not people.is_single_line(event["clarification"])
                        or (op == "clarify" and item["status"] != "open")
                        or (op == "correct" and (item["status"] != "ready"
                            or event["previous"] != item["clarification_revision"]))):
                    raise ValueError()
                item.update(status="ready", clarification=event["clarification"],
                            clarification_revision=bytes_digest(rev_bytes), corrected=op == "correct")
            else:
                raise ValueError()
    except (ValueError, TypeError, KeyError, IndexError) as error:
        raise storage.ConflictError("Повреждены служебные строки разбора. Сверьте файл разбора в Obsidian.") from error
    return jobs, questions


def read_journal(previous, digest, *, root=None):
    """Rebuild jobs and questions from legacy Markdown comments and/or Settings/State/receipts/."""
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
    if not event_rows:
        return {}, {}
    return _replay_journal_events(event_rows, digest)


def _validate_remainder(state, *, has_batch):
    if (has_batch or not isinstance(state, dict)
            or not is_stored_path(state.get("path"), "Inbox")
            or Path(state["path"]).suffix.lower() not in EXTENSIONS
            or not isinstance(state.get("lines"), list) or not state["lines"]
            or any(type(n) is not int or n < 1 for n in state["lines"])
            or sorted(set(state["lines"])) != state["lines"]):
        raise ValueError("Invalid remainder state")
    return state


def manual_remainder(raw, *, root=None, digest=None):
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


def receipt_participants_and_facts(root, previous, digest):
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


def without_remainder(text):
    return "".join(line for line in text.splitlines(keepends=True) if not line.startswith(REMAINDER_MARKER))


def ensure_inbox_folders(root):
    root = Path(root).expanduser().resolve()
    for folder in ("Inbox", "Sources/Originals", "Sources/Processed"):
        if not storage.inside_vault(root, folder).is_dir():
            raise ValueError("Сначала подготовьте хранилище командой init.")
    return root


def incoming_path(root, name, *, attachments=False, missing_ok=False):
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


def receipt_path(root, source_id):
    return storage.inside_vault(root, Path("Sources/Processed") / (source_id + ".md"))


def receipt_bytes(path, source_id):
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


def original_path(root, source_id, extension=None):
    if not isinstance(source_id, str) or not re.fullmatch("[0-9a-f]{64}", source_id):
        raise ValueError("Некорректный ID оригинала.")
    folder = storage.inside_vault(root, "Sources/Originals")
    existing = []
    for entry in folder.glob(source_id + ".*"):
        if not ARCHIVE_SUFFIX.fullmatch(entry.name[len(source_id):]):
            continue
        file = storage.inside_vault(folder, entry.name)
        if not file.is_file():
            raise storage.ConflictError("Путь оригинала занят каталогом.")
        existing.append(file)
    if len(existing) > 1:
        raise storage.ConflictError("У источника несколько файлов с одним ID.")
    if existing:
        return existing[0]
    if extension is None:
        raise FileNotFoundError("Оригинал источника не найден.")
    suffix = extension if ARCHIVE_SUFFIX.fullmatch(extension) else ".bin"
    return storage.inside_vault(folder, source_id + suffix)


def original_text(root, source_id):
    """Return the original path and decoded lines after validating the archived bytes."""
    root = ensure_inbox_folders(root)
    path = original_path(root, source_id)
    if path.suffix not in EXTENSIONS:
        raise ValueError("Для просмотра архивного вложения откройте исходный файл.")
    raw = path.read_bytes()
    if bytes_digest(raw) != source_id:
        raise storage.ConflictError("Содержимое оригинала не совпадает с сохранённой версией.")
    return path, decode_lines(raw)


def list_inbox_files(root):
    for parent, dirs, files in os.walk(storage.inside_vault(root, "Inbox")):
        parent = Path(parent)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (parent / d).is_symlink())
        for name in sorted(files):
            file = parent / name
            if name.startswith(".") or file.is_symlink() or not file.is_file():
                continue
            yield file

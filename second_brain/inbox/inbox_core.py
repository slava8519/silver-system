"""Low-level Inbox file helpers, original readers, and receipt/journal parsers."""

from __future__ import annotations

from typing import Any, BinaryIO, Iterable, Iterator, Mapping, Sequence

import hashlib
import json
import os
from pathlib import Path
import re
import stat

from ..core import storage
from ..core.types import REASON_CODES, RETRYABLE_REASON_CODES, TRIAGE_KINDS, ReasonCode
from ..core.receipts import (
    BATCH_MARKER as BATCH_MARKER, VISIBILITY as VISIBILITY, journal_rows as journal_rows,
    load_receipt_state as load_receipt_state, receipt_path as receipt_path, receipt_bytes as receipt_bytes,
)
from ..core.originals import (
    PendingArrivals,
    ARCHIVE_SUFFIX as ARCHIVE_SUFFIX, EXTENSIONS as EXTENSIONS,
    bytes_digest as bytes_digest, decode_lines as decode_lines,
    ensure_inbox_folders as ensure_inbox_folders, original_path as original_path,
    original_text as original_text,
)
from ..people import api as people


REMAINDER_MARKER = "<!-- inbox-remaining: "
TRANSCRIPT_HEADING_RE = re.compile(
    r"# Расшифровка \[исходного вложения\]\(\.\./\.\./Sources/Originals/([0-9a-f]{64})\.[a-z0-9]{1,16}\)")
KINDS = {"role": "Роль", "fact": "Факт", "observation": "Наблюдение"}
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

# Read-only fallback map for historical uncoded receipts only. Never used for new steps.
_LEGACY_TECHNICAL_FAILURES = {
    "Проект изменился. Перечитайте карточку и сверьте решение.": "revision_conflict",
    "Карточка изменилась. Перечитайте её перед записью.": "revision_conflict",
    "Карточка изменилась. Перечитайте прежнее событие.": "revision_conflict",
    "Направление изменилось. Перечитайте карточку и сверьте решение.": "revision_conflict",
    "Правила направления изменились. Сверьте фрагмент с текущими правилами.": "rule_conflict",
    "Дата события должна быть подтверждена цитатой источника.": "unconfirmed_date",
    "Укажите точную цитату из выбранной строки (до 600 символов).": "invalid_quote",
    "Цитата события не совпадает со строкой оригинала.": "invalid_quote",
}

_RETRY_EDITABLE_FIELDS: dict[str, frozenset[str]] = {
    "revision_conflict": frozenset({"expected_revision", "rule_revision"}),
    "rule_conflict": frozenset({"expected_revision", "rule_revision"}),
    "invalid_quote": frozenset({
        "line", "quote", "date", "date_basis", "reported_on", "reported_basis",
        "sources", "expected_revision", "rule_revision",
    }),
    "unconfirmed_date": frozenset({
        "line", "quote", "date", "date_basis", "reported_on", "reported_basis",
        "sources", "expected_revision", "rule_revision",
    }),
    "invalid_target_link": frozenset({
        "targets", "project", "direction", "sources", "expected_revision", "rule_revision",
    }),
    "invalid_value": frozenset({"value", "field", "text", "summary", "expected_revision", "rule_revision"}),
    "source_pending": frozenset({
        "quote", "sources", "date", "date_basis", "reported_on", "reported_basis",
        "expected_revision", "rule_revision",
    }),
}

_FINGERPRINT_KEYS = (
    "kind", "line", "quote", "direction", "project", "field", "value",
    "text", "summary", "date", "date_basis", "reported_on", "reported_basis",
    "targets", "sources", "fact_key", "same_as", "expected_revision", "rule_revision",
    "person", "fact_kind", "visibility", "personal", "skip",
)


class StepConflictError(storage.ConflictError):
    """Structured Inbox step conflict carrying a closed ReasonCode."""

    def __init__(
        self,
        message: str,
        *,
        reason_code: ReasonCode,
        mask_reason: bool = False,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        if reason_code not in REASON_CODES:
            raise ValueError(f"Unsupported reason_code: {reason_code!r}")
        super().__init__(message)
        self.reason_code: ReasonCode = reason_code
        self.mask_reason: bool = mask_reason
        self.details: dict[str, Any] | None = dict(details) if details else None


def retry_code(action: Mapping[str, Any], reason: str) -> str | None:
    """Legacy read-only classifier for pre-spec receipts lacking stored reasonCode."""
    if action.get("kind") == "triage":
        return None
    if reason.startswith("Проверьте основание даты события. "):
        return "unconfirmed_date"
    return _LEGACY_TECHNICAL_FAILURES.get(reason)


def _destinations(action: Mapping[str, Any]) -> list[tuple[Any, ...]]:
    targets = action.get("targets", [])
    if not isinstance(targets, list) or not all(isinstance(t, dict) for t in targets):
        raise ValueError("Для targets укажите список объектов.")
    return [(t.get("kind"), t.get("id"), t.get("plan_id")) for t in targets]


def _targets_without_revision(targets: object) -> list[dict[str, Any]] | None:
    if targets is None:
        return None
    if not isinstance(targets, list) or not all(isinstance(t, dict) for t in targets):
        raise ValueError("Для targets укажите список объектов.")
    return [{k: v for k, v in t.items() if k != "revision"} for t in targets]


def action_fingerprint(actions: Sequence[Mapping[str, Any]]) -> str:
    """Compute canonical SHA-256 fingerprint of normalized retry actions."""
    normalized: list[dict[str, Any]] = []
    for action in actions:
        item: dict[str, Any] = {}
        for key in _FINGERPRINT_KEYS:
            if key not in action or action[key] is None:
                continue
            val = action[key]
            if key in ("targets", "sources") and val == []:
                continue
            item[key] = val
        normalized.append(item)
    payload = json.dumps(normalized, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def triage_chain_info(
    jobs: Mapping[str, Mapping[str, Any]], parent_triage_id: str | None,
) -> tuple[str | None, list[tuple[str | None, str]]]:
    """Walk retry_of -> begin -> step backwards to resolve rootTriageId and prior failures."""
    if not parent_triage_id:
        return None, []
    by_id: dict[str, tuple[str, Mapping[str, Any], int, Mapping[str, Any]]] = {}
    for j_name, job in jobs.items():
        for idx, step in job.get("steps", {}).items():
            if step.get("kind") == "triage" and isinstance(step.get("id"), str):
                by_id[step["id"]] = (j_name, job, idx, step)
    chain: list[tuple[str | None, str]] = []
    visited: set[str] = set()
    cur_id: str | None = parent_triage_id
    root_id: str | None = None
    while cur_id and cur_id in by_id and cur_id not in visited:
        visited.add(cur_id)
        j_name, job, idx, step = by_id[cur_id]
        if root_id is None and isinstance(step.get("rootTriageId"), str):
            root_id = step["rootTriageId"]
        code = step.get("reasonCode")
        if code is None and "triageKind" not in step and job["actions"][idx].get("kind") != "triage":
            code = retry_code(job["actions"][idx], step["reason"])
        fp = step.get("actionFingerprint")
        if not isinstance(fp, str):
            fp = action_fingerprint([job["actions"][idx]])
        chain.append((code if isinstance(code, str) else None, fp))
        parent = job.get("retry_of") or (j_name if (job.get("retry") or j_name in by_id) else None)
        if not isinstance(parent, str):
            if root_id is None:
                root_id = cur_id
            break
        cur_id = parent
    chain.reverse()
    return (root_id or parent_triage_id), chain


def consecutive_failure_count(
    chain_entries: Sequence[tuple[str | None, str]], reason_code: str, fingerprint: str,
) -> int:
    """Count consecutive identical (reasonCode, fingerprint) failures ending with current attempt."""
    count = 1
    for prev_code, prev_fp in reversed(chain_entries):
        if prev_code == reason_code and prev_fp == fingerprint:
            count += 1
        else:
            break
    return count


def retry_target(
    jobs: dict[str, dict[str, Any]], question: dict[str, Any], actions: list[dict[str, Any]],
    *, replay: bool = False,
) -> str:
    """Bind the repair to the failed operation, never to a free-form owner question."""
    for job in jobs.values():
        for index, result in job["steps"].items():
            if result.get("id") != question["id"] or result["kind"] != "triage":
                continue
            previous = job["actions"][index]
            if "triageKind" in result:
                if result["triageKind"] != "technical":
                    code = None
                else:
                    raw_code = result.get("reasonCode")
                    code = (
                        raw_code
                        if isinstance(raw_code, str)
                        and raw_code in RETRYABLE_REASON_CODES
                        and not result.get("retryStopped")
                        and result.get("retryable", True) is True
                        else None
                    )
            elif "reasonCode" in result:
                raw_code = result["reasonCode"]
                code = (
                    raw_code
                    if isinstance(raw_code, str)
                    and raw_code in RETRYABLE_REASON_CODES
                    and not result.get("retryStopped")
                    and result.get("retryable", True) is True
                    else None
                )
            else:
                raw_code = retry_code(previous, result["reason"]) if previous.get("kind") != "triage" else None
                code = (
                    raw_code
                    if isinstance(raw_code, str)
                    and raw_code in RETRYABLE_REASON_CODES
                    and not result.get("retryStopped")
                    and result.get("retryable", True) is True
                    else None
                )
            editable = _RETRY_EDITABLE_FIELDS.get(code) if code else None
            if not code or editable is None or question["status"] != "open" or not job["done"]:
                raise storage.ConflictError("Для этого фрагмента нужен ответ владельца или завершение разбора.")
            if len(actions) != 1 or not isinstance(actions[0], dict):
                raise ValueError("Повтор должен относиться к тому же действию, строке и карточке.")
            candidate = actions[0]
            if ("same_as" in previous) != ("same_as" in candidate) or previous.get("same_as") != candidate.get("same_as"):
                raise ValueError("Повтор должен относиться к тому же действию, строке и карточке.")
            if code != "invalid_target_link" and _destinations(previous) != _destinations(candidate):
                raise ValueError("Технический повтор не меняет адресатов записи.")
            if replay and "triageKind" not in result:
                if any(
                    previous.get(key) != candidate.get(key)
                    for key in ("kind", "line", "direction", "project", "field", "value", "fact_key", "same_as")
                ):
                    raise ValueError("Повтор должен относиться к тому же действию, строке и карточке.")
                return code
            for key in (set(previous) | set(candidate)) - editable:
                if key == "targets":
                    if not previous.get("targets") and not candidate.get("targets"):
                        continue
                    if code != "invalid_target_link":
                        if _targets_without_revision(previous.get("targets")) != _targets_without_revision(candidate.get("targets")):
                            raise ValueError("Технический повтор не меняет адресатов записи.")
                        continue
                if previous.get(key) != candidate.get(key) or (key in previous) != (key in candidate):
                    raise ValueError("Повтор должен относиться к тому же действию, строке и карточке.")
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
    """Identify YAML frontmatter fence lines (--- / ...) without filtering property words."""
    if not lines or lines[0].rstrip() != "---":
        return set()
    has_property = False
    for number, line in enumerate(lines[1:], 2):
        if line.rstrip() in ("---", "..."):
            return {1, number} if has_property else set()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0].isspace() or line.startswith("- "):
            if not has_property:
                return set()
            continue
        field = re.fullmatch(r"([^:#]+):(?:[ \t]+(.*)|$)", line)
        if not field:
            return set()
        has_property = True
    return set()


def review_lines(lines: Sequence[str], *, markdown: bool = True) -> set[int]:
    formatting = frontmatter_formatting(lines) if markdown else set()
    result = set()
    for number, line in enumerate(lines, 1):
        if number in formatting or not line.strip() or TRANSCRIPT_HEADING_RE.fullmatch(line):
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


def unfinished_window(jobs: Mapping[str, dict[str, Any]]) -> str | None:
    return next((name for name, job in jobs.items() if not job["done"] and parse_window_job(name)), None)


def review_job(
    plan: Mapping[str, Any], jobs: Mapping[str, dict[str, Any]],
) -> tuple[str, tuple[int, int] | None]:
    """Keep resume requests on their interrupted window even without a cached chunk ID."""
    window = plan.get("window")
    pending = unfinished_window(jobs)
    if window is None:
        if "triage_id" in plan:
            return plan["triage_id"], None
        if pending and not plan["actions"]:
            return pending, parse_window_job(pending)
        if INITIAL_JOB not in jobs and any(parse_window_job(job) for job in jobs):
            raise storage.ConflictError("Продолжите разбор этого источника по окнам.")
        return INITIAL_JOB, None
    if (not isinstance(window, (list, tuple)) or len(window) != 2
            or type(window[0]) is not int or type(window[1]) is not int
            or not 1 <= window[0] <= window[1]):
        raise ValueError("Для оконного разбора укажите window: [start_line, end_line].")
    if "triage_id" in plan:
        raise ValueError("Нельзя одновременно указывать window и triage_id.")
    name = window_job_name(*window)
    if pending and name != pending and name not in jobs:
        raise storage.ConflictError("Сначала завершите прерванное окно разбора.")
    return name, (window[0], window[1])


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
        if "manualLines" in event:
            _validate_remainder({"path": path, "lines": event["manualLines"]}, has_batch=False)
    if Path(path).suffix.lower() not in EXTENSIONS:
        if window_bounds is not None or not event["actions"] or attachment_actions(event["actions"], name != INITIAL_JOB) != event["actions"]:
            raise ValueError()
    elif any(action["kind"] == "transcript" for action in event["actions"]):
        raise ValueError()
    if "retry" in event and (event.get("actor") != "ai"
                             or retry_target(jobs, questions[name], event["actions"], replay=True) != event["retry"]):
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
        if "triageKind" in result:
            if result["triageKind"] not in TRIAGE_KINDS:
                raise ValueError()
            if result["triageKind"] == "owner_question":
                if result.get("reasonCode") is not None:
                    raise ValueError()
                question["retryable"] = False
            else:
                code = result.get("reasonCode")
                if not isinstance(code, str) or code not in REASON_CODES:
                    raise ValueError()
                if question.get("retryStopped"):
                    question["retryable"] = False
                elif "retryable" not in question:
                    question["retryable"] = code in RETRYABLE_REASON_CODES
        elif "reasonCode" in result:
            code = result["reasonCode"]
            if code is None:
                question["triageKind"] = "owner_question"
                question["retryable"] = False
            else:
                if not isinstance(code, str) or code not in REASON_CODES:
                    raise ValueError()
                question["triageKind"] = "technical"
                if question.get("retryStopped"):
                    question["retryable"] = False
                elif "retryable" not in question:
                    question["retryable"] = code in RETRYABLE_REASON_CODES
        else:
            code = (
                retry_code(job["actions"][index], result["reason"])
                if job["actions"][index]["kind"] != "triage"
                else None
            )
            if code:
                question.update(reasonCode=code, retryable=True, triageKind="technical")
            else:
                question.update(triageKind="owner_question", retryable=False)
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
    if file in PendingArrivals(root):
        raise storage.ConflictError("Приём не завершён. Проверьте состояние операции перед продолжением.")
    if not file.is_file() and not (missing_ok and not file.exists()):
        raise FileNotFoundError("Входящий файл не найден.")
    return file


def list_inbox_files(root: Path) -> Iterator[Path]:
    with storage.vault_lock(root, write=False):
        pending = PendingArrivals(root)
        paths = [path for path in _inbox_paths(root) if path not in pending]
    yield from paths


def _inbox_paths(root: Path) -> Iterator[Path]:
    for parent_name, dirs, files in os.walk(storage.inside_vault(root, "Inbox")):
        parent = Path(parent_name)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (parent / d).is_symlink())
        for name in sorted(files):
            file = parent / name
            if name.startswith(".") or file.is_symlink() or not file.is_file():
                continue
            yield file

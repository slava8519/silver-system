"""Pure models, validation, conflict detection, and input loading for Inbox batch review."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence, Union

from . import event_sources, inbox, inbox_core
from ..core import state_store, storage
from ..core.types import IntakeStepError, RETRYABLE_REASON_CODES, ReasonCode
from ..people import api as people


Action = dict[str, Any]
Journal = dict[str, dict[str, Any]]
RevisionChain = dict[tuple[str, str, str], str]
Destination = tuple[Union[str, int], ...]


def source_bytes(raw: bytes | None) -> bytes:
    if raw is None:
        raise storage.ConflictError("Текст оригинала недоступен. Перечитайте входящий.")
    return raw


def question_digest(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}:[0-9a-f]{20}", value):
        raise ValueError("Укажите ID вопроса из очереди владельца.")
    return value.split(":")[0]


def pending_from_journal(digest: str, jobs: Journal, questions: Journal) -> list[dict[str, Any]]:
    if not jobs:
        return []
    first = jobs.get(inbox_core.INITIAL_JOB) or next(iter(jobs.values()))
    base: dict[str, Any] = {"path": first["path"], "revision": digest, "source_path": first["source_path"]}
    if Path(first["path"]).suffix.lower() not in inbox.EXTENSIONS:
        base["attachment"] = True
    result: list[dict[str, Any]] = []
    win_rem = inbox_core.window_remaining(jobs)
    if win_rem and not inbox_core.unfinished_window(jobs):
        result.append({
            **base,
            "status": "remaining",
            "remainingLines": len(win_rem),
            "nextStart": win_rem[0],
            "chunked": True,
        })
    for name, job in jobs.items():
        if not job["done"]:
            item = {**base, "status": "resume"}
            win = inbox_core.parse_window_job(name)
            if win is not None:
                item["window"] = [win[0], win[1]]
            elif name != inbox_core.INITIAL_JOB:
                item["triage_id"] = name
            result.append(item)
    for item in questions.values():
        if item["status"] == "ready" and item["id"] not in jobs:
            result.append({
                **base, "status": "ready", "triage_id": item["id"], "line": item["line"],
                "quote": item["quote"], "reason": item["reason"], "clarification": item["clarification"],
                "clarification_revision": item["clarification_revision"],
            })
    return result


def review_conflicts(actions: Sequence[Action], digest: str) -> list[Action]:
    """Catch incompatible choices before either value is published to a card."""
    destinations: list[Destination | None] = []
    choices: dict[Destination, set[object]] = {}
    for action in actions:
        destination: Destination | None = None
        kind = action["kind"]
        if kind in inbox_core.DECISION_FIELDS:
            if ("rule_revision" not in action
                    or (action["rule_revision"] is not None and not people.is_single_line(action["rule_revision"]))
                    or not all(people.is_single_line(action.get(key)) for key in inbox_core.DECISION_FIELDS[kind])):
                raise ValueError("У действия отсутствует обязательное текстовое поле или ревизия.")
            if kind == "person":
                identity = people.selected_id(action.get("person"), digest)
                destination = (kind, identity, action["direction"], action["fact_kind"], action["line"], action["quote"])
                value: object = action["visibility"]
            elif kind in ("project_event", "direction_event", "direction_desk"):
                if kind == "direction_desk" and action.get("summary") is not None:
                    raise ValueError("Для пункта «На столе» сводка summary не указывается.")
                for field in ("text", "date", "reported_on", "summary"):
                    if action.get(field) is not None and not people.is_single_line(action[field]):
                        raise ValueError("Текст события, его дата и сводка должны занимать по одной строке.")
                target = action["project"] if kind == "project_event" else action["direction"]
                if "fact_key" in action and (not people.is_single_line(action["fact_key"]) or len(action["fact_key"]) > 120):
                    raise ValueError("Укажите непустой ключ факта до 120 символов в одной строке.")
                if "targets" in action and (not isinstance(action["targets"], list)
                                            or not all(isinstance(t, dict) for t in action["targets"])):
                    raise ValueError("Для targets укажите список объектов.")
                destination = (kind, target, action["line"], action["quote"], action.get("fact_key", ""))
                value = (
                    action.get("text") or action["quote"], action.get("date"), action.get("summary"),
                    json.dumps(action.get("sources") or [], sort_keys=True),
                    json.dumps(action.get("date_basis"), sort_keys=True), action.get("reported_on"),
                    json.dumps(action.get("reported_basis"), sort_keys=True),
                    json.dumps(action.get("targets") or [], sort_keys=True),
                )
            else:
                target = action["project"] if kind == "project" else action["direction"]
                destination = (kind, target, action["field"])
                value = action["value"]
            choices.setdefault(destination, set()).add(value)
        destinations.append(destination)
    reviewed: list[Action] = []
    disputed: set[tuple[Destination, Any, Any]] = set()
    reasons = {
        "person": "Какую видимость назначить этому факту?",
        "project": "Для одного поля предложены разные значения. Какое решение действует?",
        "project_event": "Для одного фрагмента предложены разные записи события. Какую сохранить?",
        "direction": "Для одного поля направления предложены разные значения. Какое решение действует?",
        "direction_event": "Для одного фрагмента предложены разные записи события направления. Какую сохранить?",
        "direction_desk": "Для одного фрагмента предложены разные пункты «На столе». Какой сохранить?",
    }
    for action, destination in zip(actions, destinations):
        if not destination or len(choices[destination]) == 1:
            reviewed.append(action)
            continue
        conflict = (destination, action["line"], action["quote"])
        if conflict not in disputed:
            reviewed.append({
                "kind": "triage", "line": action["line"], "quote": action["quote"],
                "reason": reasons[action["kind"]],
                **({"personal": True} if action["kind"] == "person" else {}),
            })
            disputed.add(conflict)
    return reviewed


def normalize_actions(
    actions: list[Action],
    raw: bytes,
    question: Mapping[str, Any] | None,
    digest: str,
    remaining: set[int] | None = None,
    *,
    markdown: bool = True,
    window: tuple[int, int] | None = None,
    default_context: bool = False,
    retry_reason: str | None = None,
) -> list[Action]:
    try:
        lines = inbox_core.decode_lines(raw)
    except ValueError as error:
        if question and actions:
            if actions == [{"kind": "context", "line": 0, "quote": ""}]:
                return actions
            raise ValueError("Содержимое файла недоступно для извлечения фактов.")
        if actions:
            raise ValueError("Для нечитаемого файла передайте пустой список действий.")
        return [{"kind": "triage", "line": 0, "quote": "", "reason": str(error)}]
    if remaining and max(remaining) > len(lines):
        raise storage.ConflictError("Квитанция указывает на отсутствующую строку оригинала.")
    covered: set[int] = set()
    normalized: list[Action] = []
    for raw_action in actions:
        action = raw_action
        if (isinstance(action, dict) and action.get("kind") == "project_event"
                and "project" in action and action.get("project") is None and action.get("direction")):
            action = {k: v for k, v in action.items() if k != "project"}
            action["kind"] = "direction_event"
        if not isinstance(action, dict) or action.get("kind") not in (*inbox_core.DECISION_FIELDS, "triage", "context"):
            raise ValueError("Укажите вид действия: person, project, project_event, direction, direction_event, direction_desk, triage или context.")
        number, quote = action.get("line"), action.get("quote", "")
        if (type(number) is not int or not 1 <= number <= len(lines) or not isinstance(quote, str)
                or "\0" in quote or quote.splitlines() not in ([], [quote])):
            raise ValueError("Проверьте номер строки и дословную цитату в каждом действии.")
        if action["kind"] == "triage" and (not people.is_single_line(quote) or quote not in lines[number - 1]):
            raise ValueError("Проверьте номер строки и дословную цитату в каждом действии.")
        if question and retry_reason not in ("invalid_quote", "unconfirmed_date") and (
            number != question["line"] or quote not in question["quote"]
        ):
            raise ValueError("Уточнение относится только к исходному отложенному фрагменту.")
        if window is not None:
            win_start, win_end = window
            if not win_start <= number <= win_end:
                raise ValueError(f"Строка {number} выходит за пределы окна [{win_start}, {win_end}].")
            if remaining is not None and action["kind"] != "context" and number not in remaining and number in inbox.review_lines(lines, markdown=markdown):
                raise storage.ConflictError("Эта строка уже разобрана или не входит в оставшиеся строки окна.")
        elif remaining is not None and number not in remaining:
            raise storage.ConflictError("Эта строка не входит в оставшиеся для разбора. Перечитайте очередь.")
        if "skip" in action and (type(action["skip"]) is not bool or action["kind"] != "context"):
            raise ValueError("Явный пропуск skip доступен только для контекста.")
        if "same_as" in action and (question and not question.get("retryable") or action["kind"] != "context" or action.get("skip")
                                    or action.get("personal") or action.get("visibility", "shared") != "shared"):
            raise ValueError("Для второго подтверждения укажите общую строку context без уточнений.")
        if (action["kind"] not in ("direction_event", "direction_desk", "project_event")
                and (action.get("reported_on") is not None or action.get("reported_basis") is not None)):
            raise ValueError("Укажите дату сообщения для отдельного события или пункта «На столе» без same_as.")
        if action["kind"] == "triage" and not people.is_single_line(action.get("reason")):
            raise ValueError("Для вопроса владельцу нужна причина.")
        if "citedExcerpts" in action:
            raise ValueError("Укажите подтверждающие цитаты в sources события.")
        covered.add(number)
        normalized.append(action)
    reviewed = review_conflicts(normalized, digest)
    if question:
        if not actions:
            raise ValueError("Укажите действие для уточнённого фрагмента.")
        return reviewed
    candidates = inbox.review_lines(lines, markdown=markdown) if remaining is None else remaining
    if window is not None:
        candidates = {n for n in candidates if window[0] <= n <= window[1]}
    skipped: list[Action]
    if default_context:
        skipped = [{"kind": "context", "line": num, "quote": lines[num - 1].strip() or lines[num - 1]}
                   for num in sorted(candidates - covered)]
    else:
        skipped = [{"kind": "triage", "line": num, "quote": lines[num - 1],
                    "reason": "Для этой строки не указано подтверждённое действие."}
                   for num in sorted(candidates - covered)]
        citations: dict[int, list[str]] = {}
        for item in reviewed:
            if (item["kind"] not in ("direction_event", "project_event", "direction_desk")
                    or not isinstance(item.get("sources"), list)):
                continue
            for ref in item["sources"]:
                if (isinstance(ref, dict) and type(ref.get("line")) is int and "path" not in ref
                        and ref.get("source_id", digest) == digest and isinstance(ref.get("quote"), str)):
                    citations.setdefault(ref["line"], []).append(ref["quote"])
        for row in skipped:
            if row["line"] in citations:
                row["citedExcerpts"] = citations[row["line"]]
    return [*reviewed, *skipped]


def format_batch_result(job: Mapping[str, Any], source: Mapping[str, str], receipt: str) -> dict[str, Any]:
    steps = list(job["steps"].values())
    result: dict[str, Any] = {
        "path": job["path"], "revision": source["id"], "source": source, "processedPath": receipt, "job": job["job"],
        "applied": [{k: v for k, v in s.items() if k != "projection"} for s in steps if s["kind"] in inbox_core.DECISION_FIELDS],
        "triage": [s for s in steps if s["kind"] == "triage"],
        "context": sum(s["kind"] == "context" for s in steps),
    }
    if any(a["kind"] == "context" and "same_as" in a for a in job["actions"]):
        result["corroboration"] = True
    if "window" in job:
        rem = job.get("remaining") or []
        result.update(
            window=list(job["window"]),
            remainingLines=len(rem),
            nextStart=rem[0] if rem else None,
            fileComplete=not rem,
        )
    for step in steps:
        if step["kind"] == "transcript":
            result["transcript"] = {"path": step["path"]}
    if job.get("retry"):
        result.update(retry=job["retry"], actor="ai")
    return result


def load_input(
    inbox_svc: inbox.Inbox,
    root: Path,
    plan: Mapping[str, Any],
    digest: str,
    name: str,
    jobs: Journal,
    remainder: Mapping[str, Any] | None,
    window: tuple[int, int] | None,
) -> tuple[Path, Path, bytes | None, bool]:
    raw: bytes | None = None
    if jobs or remainder:
        first = (jobs.get(inbox_core.INITIAL_JOB) or next(iter(jobs.values()))) if jobs else (remainder or {})
        incoming = root / first["path"]
        original = inbox_svc.original_path(digest)
    else:
        if name != inbox_core.INITIAL_JOB and window is None:
            raise FileNotFoundError("Разбор для этого вопроса не найден.")
        incoming = inbox_svc.incoming(plan["path"], attachments=True)
        original = inbox_svc.original_path(digest, incoming.suffix.lower())
    attachment = incoming.suffix.lower() not in inbox.EXTENSIONS
    if attachment:
        if window is not None:
            raise ValueError("Оконный разбор поддерживается только для текстовых материалов.")
        if jobs:
            if inbox_core.file_digest(original)[0] != digest:
                raise storage.ConflictError("Архивное вложение изменилось.")
        else:
            inbox_core.attachment_actions(plan["actions"], False)
            original = inbox_svc.archive_attachment(incoming, digest)
    elif not jobs and not remainder:
        raw = incoming.read_bytes()
        if inbox_core.bytes_digest(raw) != digest:
            raise storage.ConflictError("Входящий изменился. Перечитайте его и проверьте строки.")
    if not attachment and original.exists():
        raw = original.read_bytes()
        if inbox_core.bytes_digest(raw) != digest:
            raise storage.ConflictError("Архивный оригинал изменился.")
    return incoming, original, raw, attachment


_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_UUID_OR_HEX_RE = re.compile(r"^[a-zA-Z0-9_-]{1,128}$")
PERMITTED_DRAFT_ACTION_KINDS = frozenset({"context", "triage", "project_event"})


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_permitted_draft_output_path(rel_path: str, action: str) -> bool:
    rel = Path(rel_path)
    parts = rel.parts
    if not parts or rel.is_absolute() or ".." in parts or any(p.startswith(".") for p in parts):
        return False
    parent_rel = rel.parent.as_posix()
    if parts[0] == "Inbox" and rel.suffix.lower() == ".md" and parts[:2] != ("Inbox", "Transcripts"):
        return action == "delete"
    if parts[:2] == ("Archive", "Inbox") and rel.suffix.lower() == ".md":
        return action == "create"
    if parts[:2] == ("Sources", "Originals") and len(parts) == 3 and rel.suffix.lower() == ".md" and _HEX64_RE.fullmatch(rel.stem):
        return action == "create"
    if parts[:2] == ("Sources", "Arrivals") and len(parts) == 3 and rel.suffix == ".md" and _HEX64_RE.fullmatch(rel.stem):
        return action == "create"
    if parts[:2] == ("Sources", "Processed") and len(parts) == 3 and rel.suffix == ".md" and _HEX64_RE.fullmatch(rel.stem):
        return action in ("create", "update")
    if parent_rel == state_store.state_bucket_rel_dir("receipt") and rel.suffix == ".json" and _HEX64_RE.fullmatch(rel.stem):
        return action in ("create", "update")
    if parent_rel == state_store.HISTORY_LINKS_REL_DIR and rel.suffix == ".json" and _HEX64_RE.fullmatch(rel.stem):
        return action in ("create", "update")
    if parts[0] == "Projects" and rel.suffix.lower() == ".md":
        return action == "update"
    if parent_rel == state_store.state_bucket_rel_dir("project") and rel.suffix == ".json" and _UUID_OR_HEX_RE.fullmatch(rel.stem):
        return action in ("create", "update")
    return False


def enforce_draft_whitelist(
    actions: Sequence[Any],
    suggestions: Sequence[Any] | None,
    expanded: Mapping[str, Any],
    overlay: Mapping[str, Any],
) -> None:
    if suggestions:
        raise ValueError("Предложения suggest_project/suggest_okr_task запрещены в пакете 1А.4.")
    for raw in actions:
        if isinstance(raw, dict) and raw.get("kind") not in PERMITTED_DRAFT_ACTION_KINDS:
            raise ValueError(f"Неподдерживаемое действие в пакете 1А.4: {raw.get('kind')}.")
        if isinstance(raw, dict) and "same_as" in raw:
            raise ValueError("Подтверждение same_as не поддерживается в пакете 1А.4.")
    if expanded["resolved_suggestions"]:
        raise ValueError("Предложения suggest_project/suggest_okr_task запрещены в пакете 1А.4.")
    if expanded["anchor_mismatches"]:
        raise ValueError(expanded["anchor_mismatches"][0]["reason"])
    event_count = int(overlay.get("projectEventCount") or 0)
    for act in expanded["expanded_actions"]:
        kind = act.get("kind")
        if kind not in PERMITTED_DRAFT_ACTION_KINDS:
            raise ValueError(f"Неподдерживаемое действие в пакете 1А.4: {kind}.")
        if kind == "context" and "same_as" in act:
            raise ValueError("Подтверждение same_as не поддерживается в пакете 1А.4.")
        if kind == "project_event":
            event_count += 1
            if event_count > 1:
                raise ValueError("В пакете 1А.4 допускается не более одного события проекта.")
            if not act.get("project") or act.get("visibility", "shared") != "shared" or act.get("personal"):
                raise ValueError("В пакете 1А.4 разрешено только общее событие проекта.")
            if act.get("targets") or "fact_key" in act:
                raise ValueError("В пакете 1А.4 запрещены targets и fact_key на событии проекта.")


def record_meta_for_path(
    rel_path: str, digest: str, record_meta: Mapping[str, Mapping[str, Any]], is_private: bool,
) -> dict[str, Any]:
    if rel_path in record_meta:
        return {**record_meta[rel_path], "private": is_private}
    prefixes = (
        ("Sources/Processed/", "processed_source", digest),
        (f"{state_store.state_bucket_rel_dir('receipt')}/", "receipt_state", digest),
        (f"{state_store.HISTORY_LINKS_REL_DIR}/", "history_links", Path(rel_path).stem),
        ("Sources/Originals/", "inbox_original", digest),
        ("Sources/Arrivals/", "inbox_arrival", digest),
        ("Archive/Inbox/", "inbox_archive", digest),
        ("Inbox/", "inbox_item", digest),
    )
    for prefix, rkind, rid in prefixes:
        if rel_path.startswith(prefix):
            return {"record_kind": rkind, "record_id": rid, "private": is_private}
    return {"record_kind": None, "record_id": None, "private": is_private}


def verify_inbox_undo_guards(root: Path | str, op: Mapping[str, Any]) -> dict[str, Any]:
    """Verify Sources/Originals SHA-256 and inbox_batch invariants before undo or undo-of-undo."""
    live_root = Path(root).expanduser().resolve()
    conflicts: list[dict[str, Any]] = []
    preserved: list[str] = []
    seen: set[str] = set()
    for entry in op.get("entries") or ():
        rel = str(entry.get("relPath") or "")
        if rel.startswith("Sources/Originals/") and rel not in seen:
            seen.add(rel)
            preserved.append(rel)
        elif rel.startswith("Sources/Processed/") and len(Path(rel).parts) == 3:
            digest = Path(rel).stem
            if _HEX64_RE.fullmatch(digest):
                try:
                    orel = inbox_core.original_path(live_root, digest).relative_to(live_root).as_posix()
                    if orel not in seen:
                        seen.add(orel)
                        preserved.append(orel)
                except (FileNotFoundError, ValueError, storage.ConflictError):
                    conflicts.append({"code": "original_missing", "relPath": f"Sources/Originals/{digest}.md", "message": "Не найден оригинал в Sources/Originals/."})
    for guard in op.get("guards") or ():
        if guard.get("guardType") == "original_verified":
            rel = str(guard.get("relPath") or "")
            if rel and rel not in seen:
                seen.add(rel)
                preserved.append(rel)
    for orel in preserved:
        digest = Path(orel).stem
        try:
            op_path = storage.inside_vault(live_root, orel)
            if op_path.is_symlink() or not op_path.is_file():
                conflicts.append({"code": "original_missing", "relPath": orel, "message": f"Отсутствует оригинал: {orel}"})
            elif sha256_hex(op_path.read_bytes()) != digest:
                conflicts.append({"code": "original_digest_mismatch", "relPath": orel, "message": f"Контрольная сумма оригинала не совпадает: {orel}"})
        except (OSError, ValueError):
            conflicts.append({"code": "original_unreadable", "relPath": orel, "message": f"Не удалось прочесть оригинал: {orel}"})
    return {"conflicts": conflicts, "preservedOriginals": sorted(preserved), "originalPreserved": bool(preserved) and not conflicts}


def step_error_details(error: BaseException) -> dict[str, Any]:
    return event_sources.step_error_details(error)


def classify_step_error(error: BaseException) -> tuple[ReasonCode, bool, str]:
    if isinstance(error, (IntakeStepError, inbox_core.StepConflictError)):
        code = error.reason_code
        masked = getattr(error, "mask_reason", False) or code in ("source_restricted", "storage_error")
    elif isinstance(error, storage.ConflictError):
        code, masked = "revision_conflict", False
    elif isinstance(error, (FileNotFoundError, PermissionError, OSError)):
        code, masked = "storage_error", True
    else:
        code, masked = "invalid_value", False
    retryable = code in RETRYABLE_REASON_CODES
    if code == "source_restricted":
        reason = event_sources.format_restricted_reason(getattr(error, "details", None))
    elif code == "storage_error" or masked:
        reason = "Ошибка доступа к хранилищу при выполнении шага."
    else:
        reason = str(error) or code
    return code, retryable, reason


def finalize_triage_result(
    result: Action,
    action: Mapping[str, Any],
    *,
    digest: str,
    job_name: str,
    index: int,
    job_path: str,
    source_path: str,
    is_retry: bool,
    root_triage_id: str | None,
    chain_entries: Sequence[tuple[str | None, str]],
) -> None:
    tid = inbox_core.question_id(digest, job_name, index)
    result.update(id=tid, path=job_path, source_path=source_path, revision=digest, status="open")
    if result.get("triageKind") == "technical":
        fp = inbox_core.action_fingerprint([action])
        result["rootTriageId"] = root_triage_id or tid
        result["actionFingerprint"] = fp
        if is_retry and isinstance(result.get("reasonCode"), str):
            if inbox_core.consecutive_failure_count(chain_entries, result["reasonCode"], fp) >= 2:
                result["retryStopped"] = True
                result["retryable"] = False
    else:
        result.update(triageKind="owner_question", reasonCode=None, retryable=False)


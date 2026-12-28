"""Resolve explicit secondary citations without extending the reviewed Inbox window."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from ..core import evidence, state_store, storage
from ..core.entry_dates import validate_due
from ..project_records.api import verify_source
from ..people.visibility_api import require_shared_sources
from . import inbox_core
from .inbox import Inbox
from .receipt_visibility import private_excerpts, quotes_overlap as quotes_overlap, require_public_quote
from .recovery_store import digest as checksum, encode


_RESTRICTED = "Личную или явно пропущенную строку нельзя использовать в общей истории."
_STREAM_ACTIONS = ("project_event", "direction_event", "direction_desk")
_OCCUPIED = "Сверьте границы цитаты. Этот фрагмент уже использован для другого решения."
FragmentSet = set[tuple[str, int, str]]


def _source_info(
    source_id: str,
    line: int,
    *,
    role: str,
    source_index: int,
    additional_index: int | None = None,
) -> dict[str, Any]:
    info: dict[str, Any] = {
        "role": role,
        "sourceIndex": source_index,
        "sourceId": source_id,
        "line": line,
    }
    if additional_index is not None:
        info["additionalIndex"] = additional_index
    return info


def _block_details(
    source_info: Mapping[str, Any] | None,
    blocked_by: Mapping[str, Any],
) -> dict[str, Any]:
    details: dict[str, Any] = {"blockedBy": dict(blocked_by)}
    if source_info is not None:
        details["blockedSource"] = dict(source_info)
    return details


def _window_blocked_message(source_info: Mapping[str, Any] | None, line: int) -> str:
    if isinstance(source_info, Mapping) and source_info.get("role") == "additional":
        idx = source_info.get("sourceIndex")
        if type(idx) is int:
            return (
                f"Дополнительное основание #{idx} (строка {line}) находится вне проверенного окна разбора. "
                "Повторите после разбора окна."
            )
    return f"Строка {line} находится вне проверенного окна разбора. Повторите после разбора окна."


def format_restricted_reason(details: Mapping[str, Any] | None) -> str:
    """Format a safe visibility diagnostic from structural coordinates only, never raw quotes."""
    if not isinstance(details, Mapping):
        return "Источник или фрагмент недоступен по ограничениям видимости."
    src = details.get("blockedSource")
    by = details.get("blockedBy")
    if not isinstance(src, Mapping):
        return "Источник или фрагмент недоступен по ограничениям видимости."
    role, line, idx = src.get("role"), src.get("line"), src.get("sourceIndex")
    if isinstance(by, Mapping) and by.get("kind") == "skipped_context" and type(by.get("stepIndex")) is int:
        step_no = by["stepIndex"] + 1
        if role == "additional" and type(idx) is int and type(line) is int:
            return f"Дополнительное основание #{idx} (строка {line}) недоступно: фрагмент явно пропущен (шаг {step_no})."
        if role == "primary" and type(line) is int:
            return f"Основная цитата (строка {line}) недоступна: фрагмент явно пропущен (шаг {step_no})."
    if role == "additional" and type(idx) is int and type(line) is int:
        return f"Дополнительное основание #{idx} (строка {line}) недоступно по ограничениям видимости."
    if role == "primary" and type(line) is int:
        return f"Основная цитата (строка {line}) недоступна по ограничениям видимости."
    return "Источник или фрагмент недоступен по ограничениям видимости."


def step_error_details(error: BaseException) -> dict[str, Any]:
    """Extract safe structural diagnostics (blockedSource/blockedBy) without exposing private text."""
    raw = getattr(error, "details", None)
    if not isinstance(raw, Mapping):
        return {}
    return {key: dict(raw[key]) for key in ("blockedSource", "blockedBy") if isinstance(raw.get(key), Mapping)}


def _pending_blocked_message(
    source_info: Mapping[str, Any] | None,
    blocker: Mapping[str, Any],
    line: int,
) -> str:
    triage_id = blocker["triageId"]
    action_kind = blocker["actionKind"]
    step_no = int(blocker["stepIndex"]) + 1
    if isinstance(source_info, Mapping) and source_info.get("role") == "additional":
        idx = source_info.get("sourceIndex")
        if type(idx) is int:
            return (
                f"Дополнительное основание #{idx} (строка {line}) временно заблокировано незавершённым действием "
                f"{triage_id} ({action_kind}, шаг {step_no}). Повторите после его завершения."
            )
    return (
        f"Основная цитата (строка {line}) временно заблокирована незавершённым действием "
        f"{triage_id} ({action_kind}, шаг {step_no}). Повторите после его завершения."
    )


def _find_private_source_info(root: Path, refs: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    for index, ref in enumerate(refs):
        try:
            require_shared_sources(root, [ref])
        except storage.ConflictError:
            if isinstance(ref.get("id"), str) and type(ref.get("line")) is int:
                return _source_info(
                    ref["id"], ref["line"],
                    role="primary" if index == 0 else "additional",
                    source_index=index,
                    additional_index=None if index == 0 else index - 1,
                )
            return None
    return None


def _reviewed_jobs(
    inbox: Inbox,
    digest: str,
    line: int,
    quote: str,
    *,
    primary_text: str | None = None,
    source_info: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Read both completed receipts and all actions in the in-flight begin marker."""
    previous = inbox.receipt_bytes(inbox.receipt(digest), digest)
    jobs, questions = inbox_core.read_journal(previous, digest, root=inbox.root)
    windows = [job["window"] for job in jobs.values() if "window" in job]
    if windows and not any(first <= line <= last for first, last in windows):
        raise inbox_core.StepConflictError(
            _window_blocked_message(source_info, line),
            reason_code="source_pending",
            mask_reason=False,
            details=_block_details(source_info, {"kind": "unreviewed_window", "line": line}),
        )
    try:
        require_public_quote(private_excerpts(previous, jobs), line, quote, primary_text)
    except storage.ConflictError as error:
        raise inbox_core.StepConflictError(
            str(error),
            reason_code="source_restricted",
            mask_reason=True,
            details=_block_details(source_info, {"kind": "visibility_restriction"}),
        ) from error
    pending_blocker: dict[str, Any] | None = None
    for job_name, job in jobs.items():
        for index, action in enumerate(job["actions"]):
            if action["line"] != line:
                continue
            if action["kind"] == "triage" and quote in action.get("citedExcerpts", []):
                continue
            if action.get("personal") or action.get("visibility", "shared") != "shared":
                if primary_text is None or quotes_overlap(primary_text, quote, action["quote"]):
                    raise inbox_core.StepConflictError(
                        _RESTRICTED,
                        reason_code="source_restricted",
                        mask_reason=True,
                        details=_block_details(source_info, {"kind": "visibility_restriction"}),
                    )
                continue
            if action.get("skip"):
                if primary_text is None or quotes_overlap(primary_text, quote, action["quote"]):
                    raise inbox_core.StepConflictError(
                        _RESTRICTED,
                        reason_code="source_restricted",
                        mask_reason=True,
                        details=_block_details(
                            source_info,
                            {"kind": "skipped_context", "job": job_name, "stepIndex": index, "line": line},
                        ),
                    )
                continue
            if primary_text is not None and quote not in primary_text:
                continue
            if primary_text is not None and not quotes_overlap(primary_text, quote, action["quote"]):
                continue
            step = job["steps"].get(index)
            if step and step["kind"] == "triage":
                # The answer/retry has its own begin marker. Respect that decision instead.
                if step["id"] not in questions or step["id"] in jobs:
                    continue
                if pending_blocker is None:
                    triage_kind = (
                        step.get("triageKind")
                        if "triageKind" in step
                        else ("technical" if step.get("reasonCode") is not None else "owner_question")
                    )
                    pending_blocker = {
                        "kind": triage_kind,
                        "triageId": step["id"],
                        "job": job_name,
                        "stepIndex": index,
                        "actionKind": action["kind"],
                        "line": line,
                        **({"reasonCode": step["reasonCode"]} if step.get("reasonCode") else {}),
                    }
            elif step is None and action["kind"] == "triage" and pending_blocker is None:
                pending_blocker = {
                    "kind": "owner_question",
                    "triageId": inbox_core.question_id(digest, job_name, index),
                    "job": job_name,
                    "stepIndex": index,
                    "actionKind": "triage",
                    "line": line,
                }
    if pending_blocker is not None:
        raise inbox_core.StepConflictError(
            _pending_blocked_message(source_info, pending_blocker, line),
            reason_code="source_pending",
            mask_reason=False,
            details=_block_details(source_info, pending_blocker),
        )
    return jobs


def verify_event_visibility(root: Path, refs: Sequence[Mapping[str, Any]]) -> None:
    """Recheck existing original citations before reusing them on another card or correcting a date."""
    try:
        require_shared_sources(root, refs)
    except storage.ConflictError as error:
        source_info = _find_private_source_info(root, refs)
        raise inbox_core.StepConflictError(
            str(error),
            reason_code="source_restricted",
            mask_reason=True,
            details=_block_details(source_info, {"kind": "visibility_restriction"}),
        ) from error
    for index, ref in enumerate(refs):
        if not evidence.is_original_path(ref["path"]) or len(Path(ref["path"]).parts) != 3:
            continue
        inbox = Inbox(root)
        text = inbox.evidence(ref["id"], ref["line"])["text"]
        source_info = _source_info(
            ref["id"], ref["line"],
            role="primary" if index == 0 else "additional",
            source_index=index,
            additional_index=None if index == 0 else index - 1,
        )
        _reviewed_jobs(inbox, ref["id"], ref["line"], ref["quote"], primary_text=text, source_info=source_info)


def fragment_key(line: int, quote: str) -> str:
    return checksum(encode([line, quote]))


def fragment_log(root: Path, digest: str) -> dict[str, dict[str, Any]]:
    """Read the narrowly scoped review history. This does not grant access to new citations."""
    present, entries = state_store.get_domain(root, "receipt", digest, "reviewedFragments")
    if not present:
        return {}

    def valid_rows(rows: Any, keys: set[str], required: set[str]) -> bool:
        return isinstance(rows, list) and all(
            isinstance(row, dict) and required <= row.keys() <= keys
            and all(isinstance(v, str) and v.strip() for v in row.values()) for row in rows
        )

    if (not isinstance(entries, dict) or not all(
        isinstance(k, str) and isinstance(v, dict) and type(v.get("line")) is int and v["line"] > 0
        and all(isinstance(v.get(field), str) and v[field].strip() for field in ("quote", "direction", "reason"))
        and k == fragment_key(v["line"], v["quote"])
        and valid_rows(v.get("references", []), {"cardId", "entryId", "reason"}, {"cardId", "entryId", "reason"})
        and valid_rows(v.get("targets", []), {"kind", "id", "plan_id", "entry_id"}, {"kind", "id"})
        and (v.get("references") or v.get("targets"))
        and (not v.get("targets") or all(isinstance(v.get(field), str) and v[field].strip() for field in ("text", "factId")))
        for k, v in entries.items()
    )):
        raise storage.ConflictError("Проверьте журнал повторно разобранных фрагментов.")
    return entries


def validate_fragment(
    inbox: Inbox, digest: str, line: int, quote: str, direction: str,
) -> None:
    """Require a uniquely located, unused excerpt next to a completed public action."""
    if type(line) is not int or line < 1 or not quote.strip() or len(quote) > 600:
        raise ValueError("Для нового фрагмента нужны номер строки и точная цитата.")
    text = inbox.evidence(digest, line)["text"]
    start = text.find(quote)
    if (start < 0 or start != text.rfind(quote) or not any(c.isalnum() for c in quote)
            or start and text[start - 1].isalnum() and quote[0].isalnum()
            or text[start + len(quote):start + len(quote) + 1].isalnum() and quote[-1].isalnum()):
        raise ValueError("Выберите однозначную цитату с целыми словами из строки оригинала.")
    jobs = _reviewed_jobs(inbox, digest, line, quote, primary_text=text)
    found = False
    for name, job in jobs.items():
        for index, action in enumerate(job["actions"]):
            step = job["steps"].get(index, {})
            if action["line"] == line:
                # Never reinterpret a user decision, unresolved question or incomplete window.
                if (not job["done"] or step.get("kind") == "triage"
                        or name != inbox_core.INITIAL_JOB and inbox_core.parse_window_job(name) is None):
                    raise storage.ConflictError(_RESTRICTED)
                if action["kind"] == "context" and "same_as" not in action:
                    continue
                if quotes_overlap(text, quote, action["quote"]):
                    raise storage.ConflictError(_OCCUPIED)
                if (step.get("kind") in _STREAM_ACTIONS and action.get("visibility", "shared") == "shared"
                        and not action.get("personal") and not action.get("skip")):
                    found = True
            refs = action.get("sources", [])
            if not isinstance(refs, list):
                continue
            for ref in refs:
                if (isinstance(ref, dict) and ref.get("line") == line
                        and ref.get("source_id", digest) == digest and ref.get("path", job["source_path"]) == job["source_path"]
                        and (not isinstance(ref.get("quote"), str) or quotes_overlap(text, quote, ref["quote"]))):
                    raise storage.ConflictError(_OCCUPIED)
    if not found:
        raise storage.ConflictError("Нужна ранее разобранная строка с подтверждённым общим событием.")
    for old in fragment_log(inbox.root, digest).values():
        if (old["line"] == line and quotes_overlap(text, quote, old["quote"])
                and (old["quote"] != quote or old["direction"] != direction)):
            raise storage.ConflictError(_OCCUPIED)


def _check_original_scope(
    jobs: Mapping[str, dict[str, Any]], digest: str, direction: str, line: int, quote: str,
) -> None:
    """Another original must already have shared evidence in the selected direction."""
    for job in jobs.values():
        if not job["done"]:
            continue
        for index, result in job["steps"].items():
            if result["kind"] not in _STREAM_ACTIONS:
                continue
            action = job["actions"][index]
            if action["direction"] != direction or action.get("visibility", "shared") != "shared":
                continue
            if result["line"] == line and quote in result["quote"]:
                return
            for ref in action.get("sources") or ():
                if (not isinstance(ref, dict) or ref.get("line") != line or not isinstance(ref.get("quote"), str)
                        or quote not in ref["quote"]):
                    continue
                if ("path" not in ref and ref.get("source_id", digest) == digest
                        or ref.get("path") == job["source_path"]):
                    return
    raise ValueError("Для другого оригинала выберите уже подтверждённую общую цитату этого направления.")


def _witnessed_header(
    jobs: Mapping[str, dict[str, Any]], digest: str, direction: str,
    line: int, quote: str, witnesses: Sequence[Mapping[str, Any]], reviewed_fragments: FragmentSet | None,
) -> bool:
    # Only the date token may cross the original boundary. An already reviewed public
    # fact in the same direction must tie this document to the event being dated.
    if not 1 <= line <= 5 or len(quote) > 64 or not quote[:1].isdigit():
        return False
    if not any(a["kind"] == "context" and a["line"] == line and quote in a["quote"]
               and job["steps"].get(n, {}).get("kind") == "context"
               for job in jobs.values() if job["done"] for n, a in enumerate(job["actions"])):
        return False
    for ref in witnesses:
        if ref["id"] == digest and ref["line"] != line:
            if reviewed_fragments and (digest, ref["line"], ref["quote"]) in reviewed_fragments:
                return True
            try:
                _check_original_scope(jobs, digest, direction, ref["line"], ref["quote"])
            except ValueError:
                continue
            return True
    return False


def _check_fragment_supplement(
    jobs: Mapping[str, dict[str, Any]], digest: str, direction: str, line: int, quote: str,
) -> None:
    """A new destination does not grant access to other decisions on the same original."""
    context = False
    for name, job in jobs.items():
        for index, action in enumerate(job["actions"]):
            if action["line"] != line:
                continue
            if (not job["done"] or name != inbox_core.INITIAL_JOB and inbox_core.parse_window_job(name) is None
                    or job["steps"][index]["kind"] == "triage" or "same_as" in action):
                raise storage.ConflictError(_RESTRICTED)
            if action["kind"] != "context":
                _check_original_scope(jobs, digest, direction, line, quote)
                return
            context |= quote in action["quote"]
    if not context:
        raise storage.ConflictError("Для основания фрагмента нужен ранее проверенный общий контекст.")


def additional_event_source(
    inbox: Inbox, ref: Any, originals: set[str], direction: str | None,
    *, calendar_witnesses: Sequence[Mapping[str, Any]] = (), reviewed_fragments: FragmentSet | None = None,
    fragment_supplement: bool = False, source_index: int | None = None, additional_index: int | None = None,
) -> dict[str, Any]:
    """Accept an exact quote from this material, another shared receipt, or a scoped card."""
    if (not isinstance(ref, dict)
            or type(ref.get("line")) is not int or ref["line"] < 1
            or not isinstance(ref.get("quote"), str) or not ref["quote"].strip()
            or "path" in ref and not isinstance(ref["path"], str)):
        raise ValueError("Для дополнительного основания нужны строка и точная цитата.")
    if "reviewed_fragment" in ref or "review_reason" in ref:
        reason = ref.get("review_reason")
        if (reviewed_fragments is None or ref.get("reviewed_fragment") is not True or not direction
                or set(ref) != {"line", "quote", "source_id", "reviewed_fragment", "review_reason"}
                or not isinstance(ref["source_id"], str) or ref["source_id"] in originals
                or not isinstance(reason, str) or not reason.strip() or len(reason) > 600
                or reason.splitlines() != [reason] or not any(ch.isalpha() for ch in reason)):
            raise ValueError("Для повторной сверки укажите другой оригинал и краткую причину проверки фрагмента.")
        digest = ref["source_id"]
        validate_fragment(inbox, digest, ref["line"], ref["quote"], direction)
        for previous, line, quote in reviewed_fragments:
            if (previous == digest and line == ref["line"] and quote != ref["quote"]
                    and quotes_overlap(inbox.evidence(digest, line)["text"], quote, ref["quote"])):
                raise storage.ConflictError(_OCCUPIED)
        path = inbox.original_path(digest).relative_to(inbox.root).as_posix()
        source = verify_source(inbox.root, dict(id=digest, path=path, line=ref["line"], quote=ref["quote"]))
        reviewed_fragments.add((digest, ref["line"], ref["quote"]))
        return dict(source)
    if set(ref) - {"line", "quote", "source_id", "path", "id", "ref", "section", "archivePlan"}:
        raise ValueError("Для дополнительного основания нужны строка и точная цитата.")
    relative = ref.get("path")
    if relative is not None and not evidence.is_original_path(relative):
        rel = Path(relative)
        if ("source_id" in ref or not direction or len(rel.parts) < 2 or rel.as_posix() != relative
                or rel.parts[0] not in ("Directions", "Projects", "Notes") or rel.suffix.lower() != ".md"
                or any(part.startswith(".") for part in rel.parts)):
            raise ValueError("Выберите общую карточку этого направления.")
        card_path = storage.inside_vault(inbox.root, relative)
        if not card_path.is_file():
            raise ValueError("Дополнительная карточка недоступна.")
        card = storage.read_record(card_path)
        owner = card["id"] if card["type"] == "direction" else card.get("direction")
        if owner != direction or storage.find_record(inbox.root, card["id"]) != card_path:
            raise ValueError("Дополнительная карточка должна принадлежать тому же направлению.")
        if ref["line"] < card["body_start"]:
            raise ValueError("Выберите цитату из текста карточки, вне её служебной шапки.")
        return dict(verify_source(inbox.root, ref))
    if relative is not None:
        digest = Path(relative).stem
    elif "source_id" in ref:
        digest = ref["source_id"]
    elif len(originals) == 1:
        digest = next(iter(originals))
    else:
        raise ValueError("Уточните оригинал даты по source_id или пути.")
    path = inbox.original_path(digest).relative_to(inbox.root).as_posix()
    if ref.get("path", path) != path or ref.get("source_id", digest) != digest or ref.get("id", digest) != digest:
        raise ValueError("ID и путь сохранённого оригинала не совпадают.")
    source_info = _source_info(
        digest, ref["line"], role="additional",
        source_index=source_index if source_index is not None else 1,
        additional_index=additional_index,
    )
    original_text = inbox.evidence(digest, ref["line"])["text"]
    jobs = _reviewed_jobs(
        inbox, digest, ref["line"], ref["quote"],
        primary_text=original_text, source_info=source_info,
    )
    if fragment_supplement and digest in originals:
        _check_fragment_supplement(jobs, digest, direction or "", ref["line"], ref["quote"])
    if digest not in originals and not (calendar_witnesses and _witnessed_header(
            jobs, digest, direction or "", ref["line"], ref["quote"], calendar_witnesses, reviewed_fragments)):
        _check_original_scope(jobs, digest, direction or "", ref["line"], ref["quote"])
    citation = {k: v for k, v in ref.items() if k != "source_id"}
    citation.update(id=digest, path=path)
    try:
        return dict(verify_source(inbox.root, citation))
    except storage.ConflictError as error:
        raise inbox_core.StepConflictError(
            str(error),
            reason_code="source_restricted",
            mask_reason=True,
            details=_block_details(source_info, {"kind": "visibility_restriction"}),
        ) from error


def calendar_witnesses(
    basis: Any, raw: Any, refs: Sequence[Mapping[str, Any]],
) -> Sequence[Mapping[str, Any]]:
    """Restrict the header exception to the explicitly selected expression or anchor."""
    if isinstance(basis, dict) and isinstance(raw, dict):
        for key, index in (("expression", "source"), ("anchor", "anchor_source")):
            idx = basis.get(index)
            if type(idx) is not int or idx < 0 or raw.get("quote") != basis.get(key):
                continue
            if idx == len(refs):
                duplicate = any(r["line"] == raw.get("line") and r["quote"] == raw.get("quote")
                                and (r["id"] == raw.get("source_id") or r["path"] == raw.get("path")) for r in refs)
                if not duplicate:
                    return refs
            if (idx < len(refs) and all(refs[idx][k] == raw.get(k) for k in ("line", "quote"))
                    and (refs[idx]["id"] == raw.get("source_id") or refs[idx]["path"] == raw.get("path"))):
                return refs
    return ()


def confirmed_date_basis(
    root: Path, day: str, refs: Sequence[Mapping[str, Any]], basis: Any,
) -> dict[str, Any] | None:
    try:
        evidence.require_event_date(day, refs, basis, root=root)
    except ValueError as exc:
        if basis is not None:
            raise ValueError(f"Проверьте основание даты события. {exc}") from exc
        raise ValueError("Дата события должна быть подтверждена цитатой источника.") from exc
    return dict(basis) if basis is not None else None


def confirmed_message_basis(
    root: Path, day: str, refs: Sequence[Mapping[str, Any]], basis: Any,
) -> dict[str, Any] | None:
    """Keep the reporting date tied to a literal dated citation in the primary material."""
    if not validate_due(day) or not refs:
        raise ValueError("Для даты сообщения нужны день и проверенная цитата.")
    same = {i for i, row in enumerate(refs)
            if all(row.get(k) == refs[0].get(k) for k in ("path", "id"))}
    try:
        if basis is None:
            basis = next(({"expression": refs[i]["quote"][a:b], "source": i}
                          for i in sorted(same) for (a, b), d in evidence.date_spans(refs[i]["quote"]).items()
                          if d == day), None)
        if (not isinstance(basis, dict) or not {"expression", "source"} <= basis.keys()
                or basis.keys() - {"expression", "source", "span"}
                or type(basis["source"]) is not int or basis["source"] not in same):
            raise ValueError("Укажите дату с годом из того же материала, что и сообщение.")
        evidence.require_event_date(day, refs, basis, root=root)
    except ValueError as exc:
        raise ValueError(f"Проверьте основание даты сообщения. {exc}") from exc
    return dict(basis)


def event_sources(
    root: Path, source: Mapping[str, str], action: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return one primary excerpt plus reviewed secondary evidence and date provenance."""
    inbox = Inbox(root)
    line, quote = action["line"], action["quote"]
    original = inbox.evidence(source["id"], line)
    if not isinstance(quote, str) or not quote.strip() or quote not in original["text"]:
        raise ValueError("Цитата события не совпадает со строкой оригинала.")
    primary_info = _source_info(source["id"], line, role="primary", source_index=0)
    if action.get("personal") or action.get("skip") or action.get("visibility", "shared") != "shared":
        raise inbox_core.StepConflictError(
            _RESTRICTED,
            reason_code="source_restricted",
            mask_reason=True,
            details=_block_details(primary_info, {"kind": "action_visibility"}),
        )
    _reviewed_jobs(
        inbox, source["id"], line, quote,
        primary_text=original["text"] if action.get("kind") != "context" or "same_as" in action else None,
        source_info=primary_info,
    )
    refs = [{"id": source["id"], "path": original["path"], "line": line, "quote": quote}]
    extra = action.get("sources", [])
    if not isinstance(extra, list) or len(extra) > 7:
        raise ValueError("Для события допускается до семи дополнительных оснований.")
    for add_index, raw in enumerate(extra):
        ref = additional_event_source(
            inbox, raw, {source["id"]}, action["direction"],
            fragment_supplement=action.get("kind") == "fragment",
            calendar_witnesses=calendar_witnesses(action.get("date_basis"), raw, refs),
            source_index=add_index + 1,
            additional_index=add_index,
        )
        if not any(all(r[k] == ref[k] for k in ("path", "line", "quote")) for r in refs):
            refs.append(ref)
    info: dict[str, Any] = {}
    reported = validate_due(action.get("reported_on"))
    if reported:
        info["reportedOn"] = reported
        info["reportedEvidence"] = confirmed_message_basis(root, reported, refs, action.get("reported_basis"))
    elif action.get("reported_basis") is not None:
        raise ValueError("Укажите дату сообщения вместе с её основанием.")
    date = validate_due(action.get("date"))
    if date is None:
        if action.get("date_basis") is not None:
            raise ValueError("Укажите подтверждённую дату вместе с основанием.")
        return refs, {**info, "dateReason": "no_confirmed_date"}
    basis = confirmed_date_basis(root, date, refs, action.get("date_basis"))
    if basis:
        return refs, {**info, "date": date, "dateBasis": "derived", "dateEvidence": basis, "dateSourceIndex": basis["source"]}
    index = next(i for i, ref in enumerate(refs) if evidence.dated_quote(date, [ref]))
    return refs, {**info, "date": date, "dateBasis": "primary" if not index else "additional", "dateSourceIndex": index}

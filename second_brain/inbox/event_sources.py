"""Resolve explicit secondary citations without extending the reviewed Inbox window."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from ..core import evidence, storage
from ..core.event_calendar import short_date_basis
from ..core.entry_dates import validate_due
from ..project_records.api import verify_source
from . import inbox_core
from .inbox import Inbox


_RESTRICTED = "Личную, явно пропущенную или ожидающую решения строку нельзя использовать в общей истории."


def _overlap(text: str, quote: str, restricted: str) -> bool:
    """Only unambiguously disjoint excerpts on a mixed line may be shared."""
    first, second = text.find(quote), text.find(restricted)
    if not restricted or first < 0 or second < 0:
        return True
    while first >= 0 and second >= 0:
        if first + len(quote) <= second:
            first = text.find(quote, first + 1)
        elif second + len(restricted) <= first:
            second = text.find(restricted, second + 1)
        else:
            return True
    return False


def _reviewed_jobs(
    inbox: Inbox, digest: str, line: int, quote: str, *, primary_text: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Read both completed receipts and all actions in the in-flight begin marker."""
    previous = inbox.receipt_bytes(inbox.receipt(digest), digest)
    jobs, questions = inbox_core.read_journal(previous, digest, root=inbox.root)
    windows = [job["window"] for job in jobs.values() if "window" in job]
    if windows and not any(first <= line <= last for first, last in windows):
        raise storage.ConflictError("Для этой строки сначала проверьте видимость в её окне разбора.")
    # Older standalone person imports record their visibility in the shared receipt only.
    marker = f" · {inbox_core.VISIBILITY['personal']} · строка {line} — "
    for row in (previous or b"").decode("utf-8").splitlines():
        if marker in row and (primary_text is None or _overlap(
                storage.markdown_label(primary_text), storage.markdown_label(quote), row.partition(marker)[2])):
            raise storage.ConflictError(_RESTRICTED)
    for job in jobs.values():
        for index, action in enumerate(job["actions"]):
            if action["line"] != line:
                continue
            if action["kind"] == "triage" and quote in action.get("citedExcerpts", []):
                continue
            step = job["steps"].get(index)
            if step and step["kind"] == "triage":
                # The answer/retry has its own begin marker. Respect that decision instead.
                if step["id"] not in questions or step["id"] in jobs:
                    continue
                restricted = True
            else:
                restricted = (action["kind"] == "triage" or action.get("skip") or action.get("personal")
                              or action.get("visibility", "shared") != "shared")
            if restricted and (primary_text is None or _overlap(primary_text, quote, action["quote"])):
                raise storage.ConflictError(_RESTRICTED)
    return jobs


def verify_event_visibility(root: Path, refs: Sequence[Mapping[str, Any]]) -> None:
    """Recheck existing original citations before reusing them on another card or correcting a date."""
    for index, ref in enumerate(refs):
        if not evidence.is_original_path(ref["path"]) or len(Path(ref["path"]).parts) != 3:
            continue
        inbox = Inbox(root)
        text = inbox.evidence(ref["id"], ref["line"])["text"] if index == 0 else None
        _reviewed_jobs(inbox, ref["id"], ref["line"], ref["quote"], primary_text=text)


def _check_original_scope(
    jobs: Mapping[str, dict[str, Any]], digest: str, direction: str, line: int, quote: str,
) -> None:
    """Another original must already have shared evidence in the selected direction."""
    for job in jobs.values():
        if not job["done"]:
            continue
        for index, result in job["steps"].items():
            if result["kind"] not in ("project_event", "direction_event", "direction_desk"):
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
    line: int, quote: str, witnesses: Sequence[Mapping[str, Any]],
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
            try:
                _check_original_scope(jobs, digest, direction, ref["line"], ref["quote"])
            except ValueError:
                continue
            return True
    return False


def additional_event_source(
    inbox: Inbox, ref: Any, originals: set[str], direction: str | None,
    *, calendar_witnesses: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Accept an exact quote from this material, another shared receipt, or a scoped card."""
    if (not isinstance(ref, dict) or set(ref) - {"line", "quote", "source_id", "path", "id", "ref", "section", "archivePlan"}
            or type(ref.get("line")) is not int or ref["line"] < 1
            or not isinstance(ref.get("quote"), str) or not ref["quote"].strip()
            or "path" in ref and not isinstance(ref["path"], str)):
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
    jobs = _reviewed_jobs(inbox, digest, ref["line"], ref["quote"])
    if digest not in originals and not (calendar_witnesses and _witnessed_header(
            jobs, digest, direction or "", ref["line"], ref["quote"], calendar_witnesses)):
        _check_original_scope(jobs, digest, direction or "", ref["line"], ref["quote"])
    citation = {k: v for k, v in ref.items() if k != "source_id"}
    citation.update(id=digest, path=path)
    return dict(verify_source(inbox.root, citation))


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
        if basis is None and not evidence.dated_quote(day, refs):
            basis = short_date_basis(day, refs)
        evidence.require_event_date(day, refs, basis, root=root)
    except ValueError as exc:
        if basis is not None:
            raise ValueError(f"Проверьте основание даты события. {exc}") from exc
        raise ValueError("Дата события должна быть подтверждена цитатой источника.") from exc
    return dict(basis) if basis is not None else None


def event_sources(
    root: Path, source: Mapping[str, str], action: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return one primary excerpt plus reviewed secondary evidence and date provenance."""
    inbox = Inbox(root)
    line, quote = action["line"], action["quote"]
    original = inbox.evidence(source["id"], line)
    if not isinstance(quote, str) or not quote.strip() or quote not in original["text"]:
        raise ValueError("Цитата события не совпадает со строкой оригинала.")
    if action.get("personal") or action.get("skip") or action.get("visibility", "shared") != "shared":
        raise storage.ConflictError(_RESTRICTED)
    _reviewed_jobs(inbox, source["id"], line, quote,
                   primary_text=original["text"] if action.get("kind") != "context" else None)
    refs = [{"id": source["id"], "path": original["path"], "line": line, "quote": quote}]
    extra = action.get("sources", [])
    if not isinstance(extra, list) or len(extra) > 7:
        raise ValueError("Для события допускается до семи дополнительных оснований.")
    for raw in extra:
        ref = additional_event_source(inbox, raw, {source["id"]}, action["direction"],
                                      calendar_witnesses=calendar_witnesses(action.get("date_basis"), raw, refs))
        if not any(all(r[k] == ref[k] for k in ("path", "line", "quote")) for r in refs):
            refs.append(ref)
    date = validate_due(action.get("date"))
    if date is None:
        if action.get("date_basis") is not None:
            raise ValueError("Укажите подтверждённую дату вместе с основанием.")
        return refs, {"dateReason": "no_confirmed_date"}
    basis = confirmed_date_basis(root, date, refs, action.get("date_basis"))
    if basis:
        return refs, {"date": date, "dateBasis": "derived", "dateEvidence": basis, "dateSourceIndex": basis["source"]}
    index = next(i for i, ref in enumerate(refs) if evidence.dated_quote(date, [ref]))
    return refs, {"date": date, "dateBasis": "primary" if not index else "additional", "dateSourceIndex": index}

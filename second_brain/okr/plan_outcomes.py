"""The explicit reporting choice for a goal or KR belongs to its plan.

Events are full replacements. Displaying a deadline does not edit or remove
the underlying criteria, their history, or any of their calendar links.
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Iterator, Mapping

from ..core import evidence, state_store, storage
from ..core.entry_dates import validate_due
from ..people.visibility_api import require_shared_sources
from .okr_core import observation_reference, protect_evidence_text

Row = dict[str, Any]
_FIELDS = {"mode", "due", "dueQuarter", "completed", "confirmedOnTime", "reason", "changedOn", "actor", "sources"}


def _quarter(day: str) -> str:
    return day[:4] + "-Q" + str((int(day[5:7]) - 1) // 3 + 1)


_PROPOSAL = {"proposedMonth", "proposalActor", "proposalReason", "proposalSources"}
_MONTH = re.compile(r"(?!0000)[0-9]{4}-(?:0[1-9]|1[0-2])")


def commitment(event: Mapping[str, Any]) -> str | None:
    """Return a stored precision, without filling an unknown day or month."""
    return event.get("due") or event.get("dueMonth") or event.get("dueQuarter")


def _validate_extensions(event: Row) -> None:
    month = event.get("dueMonth")
    for value in (month, event.get("proposedMonth")):
        if value is not None:
            if not isinstance(value, str) or not _MONTH.fullmatch(value):
                raise ValueError("Укажите месяц в формате ГГГГ-ММ.")
            if event.get("start") and event["start"][:7] > value:
                raise ValueError("Плановое начало КР позже месяца сдачи.")
    if month and (event["due"] or event["dueQuarter"]):
        raise ValueError("Укажите один срок с точностью до дня, месяца или квартала.")
    if event.get("proposedMonth") and event["dueQuarter"] and _quarter(event["proposedMonth"]) != event["dueQuarter"]:
        raise ValueError("Предложите месяц внутри согласованного квартала или сначала подтвердите перенос.")
    if event.keys() & _PROPOSAL:
        if (not _PROPOSAL <= event.keys() or event["proposalActor"] not in ("manual", "ai")
                or not isinstance(event["proposalReason"], str) or not event["proposalReason"].strip()
                or len(event["proposalReason"]) > 600 or any(ord(c) < 32 for c in event["proposalReason"])
                or not isinstance(event["proposalSources"], list) or not 1 <= len(event["proposalSources"]) <= 8
                or not event["proposedMonth"]):
            raise ValueError("Для предложения месяца укажите обоснование и источники.")
    if "proposalOnly" in event and (event["proposalOnly"] is not True or commitment(event) or event.get("start")
                                     or event.get("completed") or event.get("confirmedOnTime")):
        raise ValueError("Проверьте состояние предложения месяца.")
    if "customerApproved" in event and (event["customerApproved"] is not True or not event["sources"]
                                          or not event["reason"].strip()):
        raise ValueError("Для решения заказчика требуется основание и источник.")


def _validate(event: Row, before: Row) -> None:
    if event["mode"] not in ("metric", "deadline") or event["actor"] not in ("manual", "ai"):
        raise ValueError("Укажите вид результата (metric или deadline) и автора (manual или ai).")
    day = validate_due(event["changedOn"])
    if not day or day < before.get("changedOn", ""):
        raise ValueError("Проверьте последовательность дат решений по результату.")
    due = validate_due(event["due"])
    quarter = event["dueQuarter"]
    if quarter is not None:
        if due or not isinstance(quarter, str) or not re.fullmatch(r"(?!0000)[0-9]{4}-Q[1-4]", quarter):
            raise ValueError("Укажите либо дату срока, либо квартал в формате 2027-Q1.")
    start = validate_due(event.get("start"))
    if start and ((due and start > due) or (quarter and _quarter(start) > quarter)):
        raise ValueError("Плановое начало КР позже согласованного срока.")
    completed = validate_due(event["completed"])
    if completed and completed > day:
        raise ValueError("Факт завершения нельзя датировать будущим днём.")
    confirmed = event["confirmedOnTime"]
    if type(confirmed) is not bool or (confirmed and completed):
        raise ValueError("Укажите дату завершения или отметку о выполнении в срок без точной даты.")
    if event["mode"] == "metric" and (completed or confirmed):
        raise ValueError("Для метрики укажите замер в критериях КР.")
    reason = event["reason"]
    if not isinstance(reason, str) or len(reason) > 600 or any(ord(c) < 32 for c in reason) or len(reason.splitlines()) > 1:
        raise ValueError("Опишите основание одной строкой до 600 символов.")
    _validate_extensions(event)
    previous = commitment(before)
    if previous and previous != commitment(event) and not reason.strip():
        raise ValueError("Укажите причину изменения согласованного срока.")
    sources = event["sources"]
    if not isinstance(sources, list) or len(sources) > 8:
        raise ValueError("Укажите до восьми ссылок на строки источников.")
    if "recordedBy" in event:
        # A proposal records its own editor, including a withdrawal, without
        # changing the author or effective value of an existing commitment.
        if event["recordedBy"] not in ("manual", "ai"):
            raise ValueError("Проверьте автора и вид результата.")
        if event["recordedBy"] == "ai" and (before.get("proposalActor") == "manual" or
                before.get("recordedBy") == "manual" and not before.get("proposedMonth")):
            raise storage.ConflictError("Ручное предложение может изменить только владелец.")
        if not event.get("proposalOnly") and (not before or any(
                event.get(k) != before.get(k) for k in _FIELDS - {"changedOn"} | {"dueMonth", "start"})):
            raise ValueError("Предложение не меняет согласованные даты.")
        return
    if event["actor"] == "ai":
        if (before.get("actor") == "manual" or
                before.get("proposalActor") == "manual" and before.get("proposedMonth") != event.get("proposedMonth")):
            raise storage.ConflictError("Решение владельца можно изменить только вручную.")
        if not sources and (start or before.get("start") or commitment(event) or completed or confirmed or previous
                            or before.get("completed") or before.get("confirmedOnTime")):
            raise ValueError("Для изменения дат результата укажите подтверждающие источники.")
        if not (sources or reason.strip()):
            raise ValueError("Укажите основание выбора вида результата.")


def _quarter_expression(quarter: str) -> re.Pattern[str]:
    year, n = quarter.split("-Q")
    roman, ordinal, english = (
        ("I", "перв", "first"), ("II", "втор", "second"),
        ("III", "треть?", "third"), ("IV", "четв[её]рт", "fourth"),
    )[int(n) - 1]
    russian = rf"(?:{n}(?:-(?:й|м|го|му))?|{roman}|{ordinal}(?:ий|ый|ой|ом|ем|его|ого|ему|ому))"
    label = rf"(?:Q{n}|{russian}\s*(?:квартал\w*|кв\.?)|{english}\s+quarter)"
    return re.compile(rf"(?<!\w)(?:{year}[\s-]+{label}|{label}[\s-]+(?:of\s+)?{year})(?!\w)", re.I)


_ON_TIME = re.compile(
    r"\b(?:(?:выполнен|сдан|заверш[её]н|принят|закрыт|сделан)(?:а|о|ы)?\s+"
    r"(?:в\s+(?:согласованный\s+)?срок|вовремя)|(?:completed|delivered|accepted)\s+on time)\b", re.I)
_TENTATIVE = re.compile(
    r"\?|\b(?:не|нет|если|ли|якобы|почти|возможно|вероятно|частичн\w*|предварительн\w*|"
    r"ожида\w*|планир\w*|прогноз\w*|предлож\w*|предполага\w*|ориентир\w*|может|могут|бы|без\s+подтверждения|"
    r"no|not|never|without|cannot|[a-z]+n['’]t|if|expected|propos\w*|tentative\w*|forecast\w*|"
    r"might|could|maybe|almost|partially|unconfirmed|unverified|предстоит)\b", re.I)
_PENDING = re.compile(r"\b(?:долж\w*|буд(?:ет|ут)|запланир\w*|will|should|planned|may\s+be)\b", re.I)
_COMMITMENT = re.compile(
    r"\b(?:(?<!в )срок(?:а|и|ом)?|дедлайн\w*|"
    r"(?:согласован\w*|согласовал\w*|договорил\w*|назначен\w*|утвердил\w*|утвержд[её]н\w*)"
    r"\s+(?:на|до|к|в|перенос)|"
    r"перенес[её]н\w*|перен[её]сл\w*|перен[её]с|не\s+поз(?:же|днее)|сдать\s+(?:к|до)|"
    r"deadline|due|(?:agreed|committed|scheduled|rescheduled|moved)\s+(?:for|to|from|by)|no later than)\b", re.I)
_DATE_LABEL = re.compile(r"^\s*[-–—:]\s*(?:срок|дедлайн|deadline|due date)\b", re.I)
_REVOKED = re.compile(
    r"\b(?:отмен\w*|снят\w*|снял\w*|отозв\w*|аннулир\w*|опроверг\w*|отклон\w*|отверг\w*|"
    r"cancel(?:l?ed|lation)|withdrawn|removed|cleared|revoked|retracted|denied|reject\w*|declined)\b", re.I)
_CLEAR = re.compile(
    r"\b(?:(?:срок|дедлайн|дат[ау])\s+(?:снят|отмен[её]н|отозван)(?:а|ы)?|"
    r"(?:снял|отменил|отозвал)[аи]?\s+(?:срок|дедлайн|дату)|без\s+(?:срока|дедлайна)|"
    r"(?:deadline|due date)\s+(?:was\s+)?(?:removed|cleared|withdrawn|cancelled|canceled))\b", re.I)
_START_LABEL = re.compile(
    r"\b(?:дат[ау] начала|начало(?:\s+(?:работы?|окна|КР|по плану))?|старт|start(?:\s+date)?)\b"
    r"\s*(?:(?:на|с|on|is)\s+)?(?:[-–—:]\s*)?$", re.I)
_CLEAR_START = re.compile(
    r"\b(?:(?:начало|старт|дат[ау] начала)\s+(?:снят|отмен[её]н)[ао]?|"
    r"(?:снял|отменил)[аи]?\s+(?:плановое\s+)?(?:начало|старт|дату начала)|"
    r"start(?: date)?\s+(?:was\s+)?(?:removed|cleared|withdrawn|cancelled|canceled))\b", re.I)


def _statements(root: Path, sources: list[Row]) -> Iterator[tuple[str, str]]:
    """Keep enough context to reject an abbreviated quotation of a proposal or negation."""
    for source in sources:
        _, line = evidence.verify_source_line(root, source, allow_originals=True)
        quotes = re.finditer(re.escape(source["quote"]), line)
        current = next(quotes, None)
        start = 0
        # Preserve numeric dates, fractional numbers and the abbreviation "кв.".
        for end in re.finditer(r"[;!?]|(?<!кв)\.(?!\d)|\Z", line, re.I):
            while current and current.start() < end.end():
                yield line[start:end.end()], line[max(start, current.start()):min(end.end(), current.end())]
                if current.end() > end.end():
                    break
                current = next(quotes, None)
            if not current:
                break
            start = end.end()


def _due_in_statement(sentence: str, quote: str, due: str) -> bool:
    """A deadline label does not apply to a later measurement or actual completion."""
    for clause in sentence.split(","):
        dates = sorted(evidence.date_spans(clause).items())
        previous = 0
        for (start, end), value in dates:
            if value == due and clause[start:end] in quote:
                context = clause[previous:start]
                if _COMMITMENT.search(context) or len(dates) == 1 and _DATE_LABEL.match(clause[end:]):
                    return True
                if (previous and _COMMITMENT.search(clause[:previous])
                        and re.fullmatch(r"\s*(?:на|to|→|->)\s*", context, re.I)):
                    return True
            previous = end
    return False


def _check_commitment(root: Path, event: Row, before: Row, sources: list[Row]) -> None:
    due, quarter = event["due"], event["dueQuarter"]
    month = event.get("dueMonth")
    removed = commitment(before) and not commitment(event)
    start = event.get("start")
    clear_start = before.get("start") and not start
    if not (start or clear_start or due or quarter or month or removed or event["confirmedOnTime"]):
        return
    deadline, confirmed = False, False
    starts: set[str] = set()
    cleared = False
    expression = _quarter_expression(quarter) if quarter else None
    for sentence, quote in _statements(root, sources):
        context = re.sub(r"\b(?:не\s+(?=позднее|позже)|no\s+(?=later than))", "", sentence, flags=re.I)
        if _TENTATIVE.search(context):
            continue
        if removed and any(m[0] in quote for m in _CLEAR.finditer(sentence)):
            deadline = True
        if clear_start and any(m[0] in quote for m in _CLEAR_START.finditer(sentence)):
            cleared = True
        if _REVOKED.search(sentence):
            continue
        if start and not re.search(r"\b(?:фактическ\w*|actual)\b", sentence, re.I):
            for (left, right), day in evidence.date_spans(sentence).items():
                if sentence[left:right] in quote and _START_LABEL.search(sentence[:left]):
                    starts.add(day)
        if month and any(_COMMITMENT.search(clause) and re.search(rf"(?<![0-9]){month}(?![0-9-])", clause)
                         and month in quote for clause in sentence.split(",")):
            deadline = True
        if due and _due_in_statement(sentence, quote, due):
            deadline = True
        if expression and any(_COMMITMENT.search(clause) and any(m[0] in quote for m in expression.finditer(clause))
                              for clause in sentence.split(",")):
            deadline = True
        if not (_TENTATIVE.search(sentence) or _PENDING.search(sentence)) and any(
                m[0] in quote for m in _ON_TIME.finditer(sentence)):
            confirmed = True
    if (start and starts != {start}) or (clear_start and not cleared):
        raise ValueError("Укажите цитату с плановой датой начала КР или её снятием.")
    if (due or quarter or month or removed) and not deadline:
        raise ValueError("Укажите цитату с подтверждением согласованного срока или его снятия.")
    if event["confirmedOnTime"] and not confirmed:
        raise ValueError("Нужна цитата с прямым подтверждением выполнения в срок.")


_CUSTOMER = re.compile(
    r"\b(?:(?:заказчик|клиент)(?:и|ы|ка)?\s+(?:(?:явно|официально)\s+)?"
    r"(?:решил|согласова|утверд|одобр|подтверд|перен[её]с|сдвин|отлож)\w*|"
    r"(?:решени\w*|согласовани\w*|поручени\w*)\s+(?:заказчик|клиент)(?:а|ов)|"
    r"(?:согласован|одобрен|утвержд[её]н|перенес[её]н|подтвержд[её]н)\w*\s+(?:заказчиком|клиентом)|"
    r"(?:customer|client)\s+(?:(?:has|officially)\s+)?(?:decision|agreed|decided|approved|moved|rescheduled|deferred)|"
    r"(?:approved|moved|rescheduled|deferred)\s+by\s+(?:the\s+)?(?:customer|client))\b", re.I)
_MOVE = re.compile(r"\b(?:перенос\w*|перен[её]с\w*|перенести|сдвин\w*|сдвиг\w*|отлож\w*|"
                   r"reschedul\w*|mov(?:e|ed|ing)|postpon\w*|transfer\w*|defer\w*)\b", re.I)
_DECIDED = re.compile(r"\b(?:решени\w*|решил\w*|перен[её]с\w*|согласова\w*|утверд\w*|"
                      r"одобр\w*|сдвин\w*|подтверд\w*|отлож\w*|утвержд[её]н\w*|approved|decided|moved|deferred|rescheduled|agreed|decision)\b", re.I)


def _target_present(quote: str, target: str) -> bool:
    if "-Q" in target:
        return bool(_quarter_expression(target).search(quote))
    if _MONTH.fullmatch(target):
        return bool(re.search(rf"(?<![0-9]){target}(?![0-9-])", quote))
    return target in evidence.date_spans(quote).values()


def decision_sources(
    root: Path, sources: list[Row], *, customer: bool, actor: str, transfer: bool = False,
    target: str | None = None,
) -> list[Row]:
    """A date, forecast, proposal or correction alone cannot attribute a decision."""
    if not isinstance(sources, list) or not 1 <= len(sources) <= 8 or not all(isinstance(s, dict) for s in sources):
        raise ValueError("Укажите от одного до восьми источников.")
    if actor not in ("ai", "manual") or (target is not None and not isinstance(target, str)):
        raise ValueError("Проверьте автора и новый срок.")
    checked = evidence.verify_sources(root, sources, allow_originals=True)
    require_shared_sources(root, checked)
    refs = [{key: value for key, value in ref.items() if key != "href"} for ref in checked]
    if customer or (transfer and actor == "ai"):
        for sentence, quote in _statements(root, refs):
            if _TENTATIVE.search(sentence) or _REVOKED.search(sentence):
                continue
            if customer and not _CUSTOMER.search(quote):
                continue
            if not (_DECIDED.search(quote) and _MOVE.search(quote)):
                continue
            if target and actor == "ai" and not _target_present(quote, target):
                continue
            return refs
        raise ValueError("Укажите строку о принятом решении заказчика." if customer else
                         "Укажите строку с подтверждением переноса КР.")
    return refs


def propose_month(
    root: Path, before: Row, *, month: str | None, reason: str, actor: str, mode: str,
    sources: list[Row], day: str,
) -> Row:
    """A proposal can coexist with a manual commitment without taking ownership of it."""
    if actor not in ("ai", "manual") or mode not in ("metric", "deadline"):
        raise ValueError("Проверьте автора и вид результата.")
    if before and before["mode"] != mode:
        raise ValueError("Предложение не меняет тип результата.")
    event = {key: value for key, value in before.items() if key not in _PROPOSAL | {"customerApproved"}}
    if not before:
        event = {"start": None, "mode": mode, "due": None, "dueQuarter": None, "completed": None,
                 "confirmedOnTime": False, "reason": reason, "actor": actor, "sources": [], "proposalOnly": True}
    event.update(changedOn=day, recordedBy=actor)
    if month is not None:
        refs = decision_sources(root, sources, customer=False, actor=actor)
        event.update(proposedMonth=month, proposalReason=reason, proposalActor=actor, proposalSources=refs)
        if event.get("proposalOnly"):
            event.update(actor=actor, sources=refs, reason=reason)
    _validate(event, before)
    return event


def prepare_outcome(root: Path, event: Row, before: Row) -> Row:
    """Check all submitted references, keeping only persistent citation data."""
    _validate(event, before)
    ai = event["actor"] == "ai"
    checked = evidence.verify_sources(
        root, event["sources"], allow_originals=True,
        completion_date=event["completed"] if ai else None,
        clear_completion=ai and bool(before.get("completed") or before.get("confirmedOnTime"))
        and not (event["completed"] or event["confirmedOnTime"]),
    )
    require_shared_sources(root, checked)
    refs = [{key: value for key, value in ref.items() if key != "href"} for ref in checked]
    if event.get("customerApproved"):
        decision_sources(root, event["sources"], customer=True, actor=event["actor"], target=commitment(event))
    if ai:
        _check_commitment(root, event, before, refs)
    return {**event, "sources": refs}


def transfer_events(root: Path, plan_id: str) -> list[Row]:
    present, values = state_store.get_domain(root, "plan", plan_id, "resultTransfers")
    if not present:
        return []
    fields = {"sourcePlanId", "targetPlanId", "objectiveId", "targetObjectiveId", "resultId", "reason",
              "sources", "title", "from", "to", "changedOn", "customerDecision", "token", "request"}
    if (not isinstance(values, list) or not all(isinstance(e, dict) and fields <= e.keys()
            and plan_id in (e["sourcePlanId"], e["targetPlanId"]) and isinstance(e["sources"], list)
            and all(isinstance(r, dict) for r in e["sources"]) for e in values)):
        raise storage.ConflictError("Проверьте историю переносов КР.")
    return values


def outcome_events(root: Path, plan_id: str) -> dict[str, list[Row]]:
    """Validate all stored streams before returning or extending any one of them."""
    present, raw = state_store.get_domain(root, "plan", plan_id, "outcomeHistory")
    if not present:
        return {}
    try:
        if not isinstance(raw, dict):
            raise ValueError
        for key, entries in raw.items():
            kind, _, identifier = key.partition("/")
            if kind not in ("objective", "result") or not identifier.strip() or not isinstance(entries, list) or not entries:
                raise ValueError
            # Legacy records have no start. No other keys are optional.
            shapes = (_FIELDS, _FIELDS | {"start"}) if kind == "result" else (_FIELDS,)
            before: Row = {}
            for entry in entries:
                if not isinstance(entry, dict):
                    raise ValueError
                extras = _PROPOSAL | {"dueMonth", "proposalOnly", "customerApproved", "recordedBy"} if kind == "result" else set()
                if set(entry) - extras not in shapes:
                    raise ValueError
                _validate(entry, before)
                for source in entry["sources"] + entry.get("proposalSources", []):
                    if not isinstance(source, dict):
                        raise ValueError
                    evidence.linked_source(source, allow_originals=True)
                before = entry
    except (ValueError, KeyError, TypeError, storage.ConflictError) as exc:
        raise storage.ConflictError("Проверьте историю результатов в состоянии плана.") from exc
    return raw


def _refinement(previous: Row, event: Row) -> bool:
    # Setting an exact day inside the promised quarter clarifies the same
    # delivery window. Preserve any earlier transfer into that quarter.
    day = event["due"] or event.get("dueMonth")
    if previous.get("dueMonth") and event["due"]:
        return bool(previous["dueMonth"] == event["due"][:7])
    if not previous.get("dueQuarter") or not day:
        return False
    return bool(previous["dueQuarter"] == _quarter(day))


def effective_outcome(event: Mapping[str, Any]) -> Row:
    """Keep recorded decisions in history, withholding unverified AI claims from live totals."""
    if any(s.get("unavailable") for s in event.get("proposalSources", [])):
        event = {**event, "proposedMonth": None, "proposalReason": "", "proposalUnavailable": True}
    if event.get("actor") == "ai" and any(s.get("unavailable") for s in event.get("sources", ())):
        return {**event, **({"start": None} if "start" in event else {}),
                "due": None, "dueQuarter": None, "dueMonth": None, "completed": None, "confirmedOnTime": False,
                "previousDue": None, "previousQuarter": None, "dueChangedOn": None, "dueReason": None,
                "reason": "", "evidenceUnavailable": True}
    return dict(event)


def project_outcome(root: Path, entries: list[Row]) -> Row:
    """Retain the latest change of commitment even after completion is recorded."""
    records: dict[Path, Any] = {}
    history: list[Row] = []
    previous: Row = {}
    shift: Row = {"previousDue": None, "previousQuarter": None, "dueChangedOn": None, "dueReason": None}
    decision: Row | None = None
    for event in entries:
        changed = commitment(previous) != commitment(event)
        if changed and not _refinement(previous, event):
            moved = bool(commitment(previous))
            shift = {"previousDue": previous.get("due"), "previousQuarter": previous.get("dueQuarter"),
                     "dueChangedOn": event["changedOn"] if moved else None, "dueReason": event["reason"] if moved else None}
            if previous.get("dueMonth"):
                shift["previousMonth"] = previous.get("dueMonth")
            decision = None
        refs = [observation_reference(root, s, records=records) for s in event["sources"]]
        visible = protect_evidence_text({**event, **shift, "sources": refs})
        if event.get("customerApproved"):
            decision = {"from": commitment(previous), "to": commitment(event), "reason": visible["reason"],
                        "sources": refs, "changedOn": event["changedOn"]}
        if decision and not any(s.get("unavailable") for s in decision["sources"]):
            visible["customerDecision"] = decision
        if event.get("proposedMonth"):
            proposed = [observation_reference(root, s, records=records) for s in event["proposalSources"]]
            visible.update(proposalSources=proposed)
            if any(s.get("unavailable") for s in proposed):
                visible.update(proposalReason="", proposedMonth=None, proposalUnavailable=True)
        history.append(visible)
        shift["dueReason"] = history[-1]["dueReason"]
        previous = effective_outcome(history[-1])
        if previous.get("evidenceUnavailable"):
            shift = {key: None for key in shift}
    return {**previous, "history": history}

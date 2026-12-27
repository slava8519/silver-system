"""Review contradictions between cards in Inbox, without manufacturing an arrival."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence, TypedDict, cast

from ..core import state_store, storage
from ..core.types import ReasonCode, TriageKind
from .question_sources import approval, execute, phrase, sources

KIND = "card_question"
_CARD_ID = re.compile("card-[a-f0-9]{64}")


class _QuestionSourceRefRequired(TypedDict):
    id: str
    line: int
    revision: str
    quote: str
    path: str
    type: str


class QuestionSourceRef(_QuestionSourceRefRequired, total=False):
    title: str
    ref: str
    field: str
    reviewed: str
    action: str | None
    origins: list[dict[str, Any]]
    changed: bool
    currentLine: int
    currentRef: str


class QuestionChange(TypedDict):
    action: str
    target: str
    value: str | None


class _QuestionHistoryEventRequired(TypedDict):
    action: str
    actor: str
    at: str


class QuestionHistoryEvent(_QuestionHistoryEventRequired, total=False):
    text: str
    change: QuestionChange | None


class _QuestionOutcomeRequired(TypedDict):
    action: str


class QuestionOutcome(_QuestionOutcomeRequired, total=False):
    text: str
    targetId: str
    revision: str
    dateRevision: str


class _CardQuestionStateRequired(TypedDict):
    id: str
    status: str
    reason: str
    sources: list[QuestionSourceRef]
    history: list[QuestionHistoryEvent]


class CardQuestionState(_CardQuestionStateRequired, total=False):
    reviewReason: str
    clarification: str
    change: QuestionChange | None
    outcome: QuestionOutcome
    lastRequest: str


class _CardQuestionItemRequired(TypedDict):
    kind: str
    id: str
    status: str
    sources: list[QuestionSourceRef]


class CardQuestionItem(_CardQuestionItemRequired, total=False):
    triageKind: TriageKind
    retryable: bool
    reasonCode: ReasonCode | None
    revision: str
    stale: bool
    reason: str
    reviewReason: str
    clarification: str
    change: QuestionChange | None
    outcome: QuestionOutcome
    history: list[QuestionHistoryEvent]
    replayed: bool


def _digest(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _key(pair: Sequence[Mapping[str, Any]]) -> str:
    return "card-" + _digest(sorted((s["id"], s["revision"], s["line"]) for s in pair))


def _event(
    action: str,
    actor: str,
    *,
    text: str | None = None,
    change: QuestionChange | None = None,
    include_change: bool = False,
) -> QuestionHistoryEvent:
    event: QuestionHistoryEvent = {"action": action, "actor": actor, "at": datetime.now(timezone.utc).isoformat()}
    if text is not None:
        event["text"] = text
    if include_change:
        event["change"] = change
    return event


def _bytes(row: CardQuestionState) -> bytes:
    return state_store.serialize(KIND, row["id"], row)


def parse_card_question(root: Path, path: Path, raw: bytes) -> CardQuestionState:
    data: dict[str, Any] = dict(state_store.parse_state(root, path, raw, expected_kind=KIND))
    try:
        if (not isinstance(data["sources"], list) or len(data["sources"]) != 2 or data["id"] != _key(data["sources"])
                or data["status"] not in ("open", "deferred", "ready", "resolved")
                or not data["history"] or not isinstance(data["history"], list)):
            raise ValueError
        for entry in data["history"]:
            if (not isinstance(entry, dict) or entry["actor"] not in ("ai", "owner")
                    or not isinstance(entry["at"], str) or not isinstance(entry["action"], str)):
                raise ValueError
        last = data["history"][-1]
        if data["status"] == "ready" and (last["actor"] != "owner" or last["action"] not in ("answer", "correct")
                                          or last["text"] != data["clarification"] or last.get("change") != data.get("change")):
            raise ValueError
        if ("outcome" in data) != (data["status"] == "resolved"):
            raise ValueError
        if data["status"] == "resolved" and last["action"] != data["outcome"]["action"]:
            raise ValueError
        phrase(data["reason"])
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise storage.ConflictError("Проверьте журнал вопроса по карточкам.") from error
    return cast(CardQuestionState, data)


class CardQuestions:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()

    def _read(self, key: Any) -> tuple[CardQuestionState, bytes]:
        if not isinstance(key, str) or not _CARD_ID.fullmatch(key):
            raise ValueError("Укажите ID вопроса по карточкам.")
        path = state_store.state_path(self.root, KIND, key)
        raw = state_store.read_bytes(self.root, KIND, key)
        if raw is None:
            raise FileNotFoundError("Вопрос по карточкам не найден.")
        return parse_card_question(self.root, path, raw), raw

    def _item(self, row: CardQuestionState, raw: bytes, *, compact: bool = False) -> CardQuestionItem:
        item: CardQuestionItem = {
            "kind": KIND,
            "id": row["id"],
            "status": row["status"],
            "triageKind": "owner_question",
            "retryable": False,
            "reasonCode": None,
            "revision": hashlib.sha256(raw).hexdigest(),
            "sources": [],
        }
        try:
            pair = sources(self.root, row["sources"], dict(row.get("outcome") or {}))
            if row["status"] == "ready" and row.get("change") is not None:
                # A direction can withdraw permission without touching either card.
                approval(pair, row["change"])
        except (ValueError, OSError, KeyError, TypeError):
            stale_history: list[QuestionHistoryEvent] = [
                {"actor": event["actor"], "at": event["at"], "action": event["action"]}
                for event in row["history"]
            ]
            item["stale"] = True
            item["sources"] = []
            item["history"] = stale_history
            if row["status"] == "resolved":
                item["outcome"] = {"action": row["outcome"]["action"]}
            else:
                item["status"] = "stale"
            return item
        if "reason" in row:
            item["reason"] = row["reason"]
        if "reviewReason" in row:
            item["reviewReason"] = row["reviewReason"]
        if "clarification" in row:
            item["clarification"] = row["clarification"]
        if "change" in row:
            item["change"] = row["change"]
        if "outcome" in row:
            item["outcome"] = row["outcome"]
        item["sources"] = [
            cast(
                QuestionSourceRef,
                {k: v for k, v in s.items() if k not in ("origins", "reviewed") and (not compact or k != "ref")},
            )
            for s in pair
        ]
        if not compact:
            item["history"] = row["history"]
        return item

    def items(self, *, ready: bool = False, resolved: bool = False) -> list[dict[str, Any]]:
        items: list[CardQuestionItem] = []
        with storage.vault_lock(self.root, write=False):
            for _, path in state_store.iter_state_files(self.root, KIND):
                try:
                    row, raw = self._read(path.stem)
                except (ValueError, OSError):
                    if not ready and not resolved:
                        items.append({
                            "kind": KIND, "id": path.stem, "status": "damaged",
                            "triageKind": "owner_question", "retryable": False, "reasonCode": None,
                            "sources": [],
                        })
                    continue
                if (row["status"] == "resolved") != resolved or (ready and row["status"] != "ready"):
                    continue
                item = self._item(row, raw, compact=ready)
                if not ready or item["status"] == "ready":
                    items.append(item)
        return cast("list[dict[str, Any]]", items)

    def resolved_count(self) -> int:
        with storage.vault_lock(self.root, write=False):
            total = 0
            for _, path in state_store.iter_state_files(self.root, KIND):
                try:
                    total += self._read(path.stem)[0]["status"] == "resolved"
                except (ValueError, OSError):
                    continue
            return total

    def _save(self, row: CardQuestionState, before: bytes | None) -> CardQuestionItem:
        raw = _bytes(row)
        path = state_store.state_path(self.root, KIND, row["id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        storage.replace_bytes(path, before, raw)
        return self._item(row, raw)

    def ask(self, data: Mapping[str, Any]) -> dict[str, Any]:
        if set(data) != {"reason", "sources"}:
            raise ValueError("Укажите вопрос в reason и два основания в sources.")
        reason = phrase(data["reason"])
        with storage.write_lock(self.root):
            pair = sources(self.root, data["sources"])
            key = _key(pair)
            if state_store.has_state(self.root, KIND, key):
                return cast("dict[str, Any]", self._item(*self._read(key)))
            refs = [
                cast(
                    QuestionSourceRef,
                    {k: s[k] for k in ("id", "line", "revision", "quote", "path", "type", "origins", "reviewed", "field") if k in s},
                )
                for s in pair
            ]
            state: CardQuestionState = {
                "id": key,
                "status": "open",
                "reason": reason,
                "sources": refs,
                "history": [_event("ask", "ai")],
            }
            return cast("dict[str, Any]", self._save(state, None))

    def owner(self, request: Mapping[str, Any]) -> dict[str, Any]:
        action = request.get("action")
        if not isinstance(action, str):
            raise ValueError("Укажите действие.")
        allowed = {"id", "revision", "action"}
        if action == "answer":
            allowed.update(("clarification", "change"))
        if set(request) - allowed:
            raise ValueError("Проверьте поля ответа.")
        with storage.write_lock(self.root):
            row, raw = self._read(request.get("id"))
            current = self._item(row, raw)
            if current.get("revision") != request.get("revision") or row["status"] == "resolved":
                raise storage.ConflictError("Вопрос изменился. Обновите обзор.")
            if action == "close":
                row["status"] = "resolved"
                row["outcome"] = {"action": action}
                event = _event(action, "owner")
            elif action == "answer" and current["status"] in ("open", "ready"):
                text = phrase(request.get("clarification"))
                raw_change = request.get("change")
                validated_change: QuestionChange | None = None
                if raw_change is not None:
                    validated_change = cast(QuestionChange, approval([dict(s) for s in current["sources"]], raw_change))
                if row.get("clarification") == text and row.get("change") == validated_change:
                    return cast("dict[str, Any]", current)
                event = _event(
                    "correct" if row["status"] == "ready" else "answer",
                    "owner",
                    text=text,
                    change=validated_change,
                    include_change=True,
                )
                row["status"] = "ready"
                row["clarification"] = text
                row["change"] = validated_change
            elif (action, current["status"]) in (("defer", "open"), ("resume", "deferred")):
                row["status"] = "open" if action == "resume" else "deferred"
                event = _event(action, "owner")
            else:
                raise storage.ConflictError("Вопрос или его основания изменились. Обновите обзор.")
            row.pop("lastRequest", None)
            row["history"].append(event)
            return cast("dict[str, Any]", self._save(row, raw))

    def apply(self, request: Mapping[str, Any]) -> dict[str, Any]:
        with storage.write_lock(self.root):
            row, raw = self._read(request.get(KIND))
            current = self._item(row, raw)
            if row.get("lastRequest") == _digest(request):
                replayed: CardQuestionItem = {**current, "replayed": True}
                return cast("dict[str, Any]", replayed)
            if current["status"] != "ready" or request.get("revision") != current.get("revision"):
                raise storage.ConflictError("Сверьте актуальный ответ владельца и обе карточки.")
            row["lastRequest"] = _digest(request)
            action = request.get("action")
            supplied = {k: v for k, v in request.items() if k not in (KIND, "revision", "action")}
            if action in ("keep", "review"):
                if set(supplied) != {"text"} or (action == "keep" and row.get("change")):
                    raise ValueError("Укажите причину сверки или решение оставить карточки без изменений.")
                text = phrase(supplied["text"])
                if action == "review":
                    row["status"] = "open"
                    row["reviewReason"] = text
                    row.pop("clarification", None)
                    row.pop("change", None)
                else:
                    row["status"] = "resolved"
                    row["outcome"] = {"action": action, "text": text}
                row["history"].append(_event(action, "ai", text=text))
                return cast("dict[str, Any]", self._save(row, raw))
            src_pair = current["sources"]
            change = cast(QuestionChange, approval([dict(s) for s in src_pair], row.get("change")))
            target, other = src_pair if src_pair[0]["id"] == change["target"] else src_pair[::-1]
            expected: dict[str, Any] = {
                "target": target["id"],
                "source": other["id"],
                "value" if action == "forecast" else "text": change["value"],
            }
            if action != change["action"] or any(k not in expected or v != expected[k] for k, v in supplied.items()):
                raise storage.ConflictError("Правка расходится с решением владельца.")

            def receipt(revision: str, date_revision: str | None = None) -> tuple[Path, bytes | None, bytes]:
                # Revalidate both cards at publication, including visibility independent of their revisions.
                approval(sources(self.root, row["sources"], {}), change)
                result = str(action) if revision != target["revision"] else "keep"
                text_val = change["value"] if change["value"] is not None else "Прогноз снят"
                outcome: QuestionOutcome = {
                    "action": result,
                    "text": text_val,
                    "targetId": target["id"],
                    "revision": revision,
                }
                if date_revision:
                    outcome["dateRevision"] = date_revision
                row["status"] = "resolved"
                row["outcome"] = outcome
                row["history"].append(_event(result, "ai", text=text_val))
                return state_store.state_path(self.root, KIND, row["id"]), raw, _bytes(row)

            execute(self.root, row["id"], [dict(s) for s in row["sources"]], dict(change), receipt)
            if row["status"] != "resolved":
                # Ordinary operations skip publication for an already identical result.
                storage.replace_bytes(*receipt(target["revision"]))
            return cast("dict[str, Any]", self._item(*self._read(row["id"])))

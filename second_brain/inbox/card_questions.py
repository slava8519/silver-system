"""Review contradictions between cards in Inbox, without manufacturing an arrival."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any

from ..core import state_store, storage
from .question_sources import approval, execute, phrase, sources

KIND = "card_question"
_CARD_ID = re.compile("card-[a-f0-9]{64}")


def _digest(data: Any) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _key(pair: list[dict[str, Any]]) -> str:
    return "card-" + _digest(sorted((s["id"], s["revision"], s["line"]) for s in pair))


def _event(action: str, actor: str, **details: Any) -> dict[str, Any]:
    return dict(action=action, actor=actor, at=datetime.now(timezone.utc).isoformat(), **details)


def _bytes(row: dict[str, Any]) -> bytes:
    return state_store.serialize(KIND, row["id"], row)


def parse_card_question(root: Path, path: Path, raw: bytes) -> dict[str, Any]:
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
    return data


class CardQuestions:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()

    def _read(self, key: Any) -> tuple[dict[str, Any], bytes]:
        if not isinstance(key, str) or not _CARD_ID.fullmatch(key):
            raise ValueError("Укажите ID вопроса по карточкам.")
        path = state_store.state_path(self.root, KIND, key)
        raw = state_store.read_bytes(self.root, KIND, key)
        if raw is None:
            raise FileNotFoundError("Вопрос по карточкам не найден.")
        return parse_card_question(self.root, path, raw), raw

    def _item(self, row: dict[str, Any], raw: bytes, *, compact: bool = False) -> dict[str, Any]:
        item = dict(kind=KIND, id=row["id"], status=row["status"], revision=hashlib.sha256(raw).hexdigest())
        try:
            pair = sources(self.root, row["sources"], row.get("outcome", {}))
            if row["status"] == "ready" and row.get("change") is not None:
                # A direction can withdraw permission without touching either card.
                approval(pair, row["change"])
        except (ValueError, OSError, KeyError, TypeError):
            item.update(stale=True, sources=[], history=[
                {k: event[k] for k in ("actor", "at", "action")} for event in row["history"]])
            if row["status"] == "resolved":
                item.update(outcome={"action": row["outcome"]["action"]})
            else:
                item.update(status="stale")
            return item
        item.update({k: row[k] for k in ("reason", "reviewReason", "clarification", "change", "outcome") if k in row})
        item.update(sources=[{k: v for k, v in s.items() if k not in ("origins", "reviewed") and (not compact or k != "ref")} for s in pair])
        if not compact:
            item.update(history=row["history"])
        return item

    def items(self, *, ready: bool = False, resolved: bool = False) -> list[dict[str, Any]]:
        items = []
        with storage.vault_lock(self.root, write=False):
            for _, path in state_store.iter_state_files(self.root, KIND):
                try:
                    row, raw = self._read(path.stem)
                except (ValueError, OSError):
                    if not ready and not resolved:
                        items.append(dict(kind=KIND, id=path.stem, status="damaged", sources=[]))
                    continue
                if (row["status"] == "resolved") != resolved or (ready and row["status"] != "ready"):
                    continue
                item = self._item(row, raw, compact=ready)
                if not ready or item["status"] == "ready":
                    items.append(item)
        return items

    def resolved_count(self) -> int:
        with storage.vault_lock(self.root, write=False):
            total = 0
            for _, path in state_store.iter_state_files(self.root, KIND):
                try:
                    total += self._read(path.stem)[0]["status"] == "resolved"
                except (ValueError, OSError):
                    continue
            return total

    def _save(self, row: dict[str, Any], before: bytes | None) -> dict[str, Any]:
        raw = _bytes(row)
        path = state_store.state_path(self.root, KIND, row["id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        storage.replace_bytes(path, before, raw)
        return self._item(row, raw)

    def ask(self, data: dict[str, Any]) -> dict[str, Any]:
        if set(data) != {"reason", "sources"}:
            raise ValueError("Укажите вопрос в reason и два основания в sources.")
        reason = phrase(data["reason"])
        with storage.write_lock(self.root):
            pair = sources(self.root, data["sources"])
            key = _key(pair)
            if state_store.has_state(self.root, KIND, key):
                return self._item(*self._read(key))
            refs = [{k: s[k] for k in ("id", "line", "revision", "quote", "path", "type", "origins", "reviewed", "field") if k in s}
                    for s in pair]
            return self._save(dict(id=key, status="open", reason=reason, sources=refs,
                                   history=[_event("ask", "ai")]), None)

    def owner(self, request: dict[str, Any]) -> dict[str, Any]:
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
            if current["revision"] != request.get("revision") or row["status"] == "resolved":
                raise storage.ConflictError("Вопрос изменился. Обновите обзор.")
            if action == "close":
                row.update(status="resolved", outcome={"action": action})
                event = _event(action, "owner")
            elif action == "answer" and current["status"] in ("open", "ready"):
                text = phrase(request.get("clarification"))
                change = request.get("change")
                if change is not None:
                    change = approval(current["sources"], change)
                if row.get("clarification") == text and row.get("change") == change:
                    return current
                event = _event("correct" if row["status"] == "ready" else "answer", "owner", text=text, change=change)
                row.update(status="ready", clarification=text, change=change)
            elif (action, current["status"]) in (("defer", "open"), ("resume", "deferred")):
                row.update(status="open" if action == "resume" else "deferred")
                event = _event(action, "owner")
            else:
                raise storage.ConflictError("Вопрос или его основания изменились. Обновите обзор.")
            row.pop("lastRequest", None)
            row["history"].append(event)
            return self._save(row, raw)

    def apply(self, request: dict[str, Any]) -> dict[str, Any]:
        with storage.write_lock(self.root):
            row, raw = self._read(request.get(KIND))
            current = self._item(row, raw)
            if row.get("lastRequest") == _digest(request):
                return {**current, "replayed": True}
            if current["status"] != "ready" or request.get("revision") != current["revision"]:
                raise storage.ConflictError("Сверьте актуальный ответ владельца и обе карточки.")
            row["lastRequest"] = _digest(request)
            action = request.get("action")
            supplied = {k: v for k, v in request.items() if k not in (KIND, "revision", "action")}
            if action in ("keep", "review"):
                if set(supplied) != {"text"} or (action == "keep" and row.get("change")):
                    raise ValueError("Укажите причину сверки или решение оставить карточки без изменений.")
                text = phrase(supplied["text"])
                if action == "review":
                    row.update(status="open", reviewReason=text)
                    row.pop("clarification")
                    row.pop("change", None)
                else:
                    row.update(status="resolved", outcome=dict(action=action, text=text))
                row["history"].append(_event(action, "ai", text=text))
                return self._save(row, raw)
            pair = current["sources"]
            change = approval(pair, row.get("change"))
            target, other = pair if pair[0]["id"] == change["target"] else pair[::-1]
            expected = {"target": target["id"], "source": other["id"],
                        "value" if action == "forecast" else "text": change["value"]}
            if action != change["action"] or any(k not in expected or v != expected[k] for k, v in supplied.items()):
                raise storage.ConflictError("Правка расходится с решением владельца.")

            def receipt(revision: str, date_revision: str | None = None) -> tuple[Path, bytes | None, bytes]:
                # Revalidate both cards at publication, including visibility independent of their revisions.
                approval(sources(self.root, row["sources"], {}), change)
                result = action if revision != target["revision"] else "keep"
                text = change["value"] if change["value"] is not None else "Прогноз снят"
                row.update(status="resolved", outcome=dict(action=result, text=text,
                                                           targetId=target["id"], revision=revision))
                if date_revision:
                    row["outcome"]["dateRevision"] = date_revision
                row["history"].append(_event(result, "ai", text=text))
                return state_store.state_path(self.root, KIND, row["id"]), raw, _bytes(row)

            execute(self.root, row["id"], row["sources"], change, receipt)
            if row["status"] != "resolved":
                # Ordinary operations skip publication for an already identical result.
                storage.replace_bytes(*receipt(target["revision"]))
            return self._item(*self._read(row["id"]))

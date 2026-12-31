"""Private rehearsal and reversible publication of a reviewed group of corrections."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Iterator

from ..core import state_store, storage
from ..core.markers import format_marker, parse_markup
from ..core.originals import original_path
from ..core.receipts import BATCH_MARKER, load_receipt_state, receipt_bytes, receipt_path
from ..core.types import REASON_CODES, RETRYABLE_REASON_CODES, TERMINAL_TECH_REASON_CODES, TRIAGE_KINDS
from ..people.visibility_api import StagedSources, staged_visibility as staged_visibility
from ..project_records.api import load_entries_state, load_stream_card
from . import inbox_core, receipt_authors

Row = dict[str, Any]
Images = dict[str, bytes]
CARDS = ("Directions", "Projects", "Tasks", "Plans")
_STATE_KINDS = ("project", "direction", "task", "plan", "key_result", "objective", "gantt_group", "receipt")
STATES = (*(state_store.BUCKETS[k] for k in _STATE_KINDS), state_store.HISTORY_LINKS_SUBDIR)
STATE_DIRS = (*(state_store.state_bucket_rel_dir(k) for k in _STATE_KINDS), state_store.HISTORY_LINKS_REL_DIR)
LOG = state_store.HISTORY_CORRECTIONS_REL_DIR


def encode(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _writable(rel: Path) -> bool:
    if rel.is_absolute() or any(p.startswith(".") for p in rel.parts):
        return False
    if rel.suffix == ".md":
        return rel.parts[0] in CARDS or rel.parts[:2] == ("Sources", "Processed")
    return rel.suffix == ".json" and rel.parent.as_posix() in STATE_DIRS


def _paths(root: Path, *, include_inputs: bool) -> Iterator[tuple[str, Path]]:
    folders = [*CARDS, "Sources/Processed", *STATE_DIRS]
    if include_inputs:
        folders.extend(("Settings/Intake", "Notes", "Sources/Originals", "Sources/Extracted",
                        "Archive/ProjectHistory", "Archive/DirectionHistory",
                        f"{state_store.ARCHIVE_STATE_DIR}/{state_store.ARCHIVE_BUCKETS['history']}"))
    for folder in folders:
        directory = storage.inside_vault(root, folder)
        if not directory.is_dir():
            continue
        for path in directory.rglob("*"):
            rel = path.relative_to(root)
            if path.is_symlink():
                raise ValueError(f"Недоступна ссылка в области сверки: {rel}")
            if any(part.startswith(".") for part in rel.parts) or not path.is_file():
                continue
            if any(part.casefold() == "people" for part in rel.parts) or rel.as_posix().casefold().endswith("/settings/owner.md"):
                continue
            if folder == "Sources/Originals" and len(rel.parts) > 3:
                # An imported vault can contain private personal records.
                continue
            if _writable(rel) or (include_inputs and path.suffix.lower() in (".md", ".txt", ".json", ".csv")):
                yield rel.as_posix(), path


def _prepare(stage: Path) -> None:
    for folder in (*CARDS, "Inbox", "Sources/Originals", "Sources/Processed", "Notes", "Settings/Intake"):
        (stage / folder).mkdir(parents=True, exist_ok=True)


def snapshot(root: Path, stage: Path) -> tuple[Images, str]:
    """Full correction preview includes every eligible input in its fingerprint."""
    originals = {}
    manifest = {}
    _prepare(stage)
    for name, path in _paths(root, include_inputs=True):
        raw = path.read_bytes()
        dest = stage / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        manifest[name] = digest(raw)
        if _writable(Path(name)):
            originals[name] = raw
    return originals, digest(encode([str(root), manifest]))


_CARD_ID = re.compile(rb"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
_Versions = dict[str, tuple[int, ...]]


def _versions(root: Path) -> _Versions:
    versions: _Versions = {}
    for name, path in _paths(root, include_inputs=True):
        stat = path.lstat()
        versions[name] = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    return versions


def _unused_notes(root: Path, referenced: set[bytes]) -> set[str]:
    """Omit only unambiguous managed notes. Keep moved cards and every ID collision."""
    counts: Counter[str] = Counter()
    candidates = {}
    for path, header in storage.managed_headers(root):
        try:
            identifiers = [storage.parse_scalar(line[3:].decode()) for line in header.splitlines() if line.startswith(b"id:")]
            counts.update(identifiers)
            name = path.relative_to(root).as_posix()
            if name.startswith("Notes/") and len(identifiers) == 1:
                record, _ = storage.parse_record(path, header)
                identifier = record["id"].encode()
                if record["type"] == "note" and _CARD_ID.fullmatch(identifier) and identifier not in referenced:
                    candidates[name] = record["id"]
        except ValueError:
            continue
    return {name for name, key in candidates.items() if counts[key] == 1}


def intake_snapshot(root: Path, stage: Path) -> tuple[Images, _Versions]:
    """Stage intake under the lock, retaining all evidence named by the journal and prior state."""
    _prepare(stage)
    versions = _versions(root)
    originals: Images = {}
    referenced: set[bytes] = set()
    notes = []
    explicit_notes = False
    for name in versions:
        if name.startswith("Notes/"):
            notes.append(name)
            continue
        raw = (root / name).read_bytes()
        dest = stage / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        if _writable(Path(name)):
            originals[name] = raw
        # The begin record already contains every proposed source, including path-only
        # references. Keep the whole folder for those and legacy inline citations.
        if not name.startswith(("Sources/Originals/", "Sources/Extracted/")):
            explicit_notes |= b"notes/" in raw.lower()
            referenced.update(_CARD_ID.findall(raw))
    skip = _unused_notes(root, referenced) if notes and not explicit_notes else set()
    for name in notes:
        if name not in skip:
            dest = stage / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes((root / name).read_bytes())
    return originals, versions


def intake_rows(root: Path, stage: Path, original: Images, versions: _Versions) -> list[tuple[Any, ...]]:
    """Also guard unchanged sources, rules, directory membership and metadata-only writes."""
    updated = changes(stage, original)
    rows = [(storage.inside_vault(root, file), original.get(file), raw) for file, raw in updated.items()]
    pairs = paired_cards(original, updated)
    if _versions(root) != versions:
        raise storage.ConflictError("Записи изменились во время сверки. Проверьте версии и основания.")
    return paired_rows(root, rows, pairs)


def changes(stage: Path, originals: Images) -> Images:
    return {name: raw for name, path in _paths(stage, include_inputs=False)
            if (raw := path.read_bytes()) != originals.get(name)}


def log_path(root: Path, request: str, *, undo: bool = False) -> Path:
    if not isinstance(request, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", request):
        raise ValueError("Укажите request_id длиной до 128 символов.")
    suffix = ".undo" if undo else ""
    return storage.inside_vault(root, f"{LOG}/{digest(request.encode())}{suffix}.json")


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load(path: Path, request: str) -> tuple[Row, str]:
    if not path.is_file():
        raise FileNotFoundError("Квитанция поправки не найдена.")
    raw = path.read_bytes()
    doc = json.loads(raw)
    if not isinstance(doc, dict) or doc.get("requestId") != request or doc.get("schema") != 1:
        raise storage.ConflictError("Некорректная квитанция поправки.")
    return doc, digest(raw)


def receipt(root: Path, request: str, *, preview: str | None = None, payload: str | None = None) -> Row:
    doc, revision = _load(log_path(root, request), request)
    if payload is not None and (payload != doc["payload"] or preview != doc["preview"]):
        raise storage.ConflictError("Ключ запроса уже использован для другого предпросмотра.")
    result = {k: doc[k] for k in ("requestId", "preview", "at", "actor", "items", "files", "changed", "citations")}
    result.update(revision=revision, status="applied", previous=doc.get("previous", []))
    undo = log_path(root, request, undo=True)
    if undo.exists():
        marker, undo_rev = _load(undo, request)
        if marker.get("reverses") != revision:
            raise storage.ConflictError("Версия отменённой поправки не совпадает с квитанцией.")
        result.update(status="undone", undoRevision=undo_rev, undoneAt=marker["at"])
    return result


def _previous(root: Path, names: set[str]) -> list[str]:
    latest: dict[str, tuple[str, str]] = {}
    for path in storage.inside_vault(root, LOG).glob("*.json"):
        if path.name.endswith(".undo.json") or path.is_symlink():
            continue
        doc = json.loads(path.read_bytes())
        for name in names.intersection(doc["files"]):
            latest[name] = max(latest.get(name, ("", "")), (doc["at"], doc["requestId"]))
    return sorted({key for _, key in latest.values()})


def paired_cards(images: Images, changed: Images) -> dict[str, str]:
    """Pair generation changes and protect metadata-only edits against later Obsidian writes."""
    states = {}
    cards = {}
    for name, raw in {**images, **changed}.items():
        if name in changed and name.startswith(f"{state_store.STATE_DIR}/") and not name.startswith(f"{state_store.HISTORY_LINKS_REL_DIR}/"):
            data = json.loads(raw)
            states[name] = data.get("id")
        elif name.startswith("Sources/Processed/"):
            cards[Path(name).stem] = name
        elif name.endswith(".md") and raw.startswith(b"---"):
            for line in raw.splitlines()[1:]:
                if line in (b"---", b"..."):
                    break
                if line.startswith(b"id:"):
                    identifier = storage.parse_scalar(line[3:].decode())
                    if isinstance(identifier, str):
                        cards[identifier] = name
                    break
    return {name: cards[key] for name, key in states.items() if isinstance(key, str) and key in cards}


def paired_rows(root: Path, rows: list[tuple[Any, ...]], pairs: dict[str, str]) -> list[tuple[Any, ...]]:
    files = {path.relative_to(root).as_posix() for path, _, _ in rows}
    updates = []
    for row in rows:
        other = pairs.get(row[0].relative_to(root).as_posix())
        updates.append((*row, storage.inside_vault(root, other)) if other and other in files else row)
    return updates


@dataclass
class Patch:
    original: Images
    updated: Images
    items: list[Row]
    revision: str
    citations: Row
    visibility: StagedSources

    def publish(self, root: Path, request: str, payload: str) -> Row:
        rows: list[tuple[Any, ...]] = []
        undo: dict[str, Any] = {}
        for name, data in sorted(self.updated.items()):
            if not _writable(Path(name)):
                raise ValueError("Недопустимый адрес записи.")
            original = self.original.get(name)
            undo[name] = {"before": original.decode() if original is not None else None, "afterHash": digest(data)}
            rows.append((storage.inside_vault(root, name), original, data))
        pairs = paired_cards(self.original, self.updated)
        guards = {v: digest(self.original[v]) for v in pairs.values() if v not in self.updated}
        for name, expected in guards.items():
            if digest(storage.inside_vault(root, name).read_bytes()) != expected:
                raise storage.ConflictError("Карточка изменилась во время сверки.")
        doc = {"schema": 1, "requestId": request, "pairs": pairs, "guards": guards, "payload": payload, "at": _stamp(), "actor": "ai",
               "preview": self.revision, "files": sorted(undo), "changed": bool(undo), "items": self.items, "citations": self.citations,
               "previous": _previous(root, set(undo)), "images": undo}
        rows.append((log_path(root, request), None, encode(doc)))
        self.visibility.recheck()
        storage.publish_transaction(root, paired_rows(root, rows, pairs))
        return receipt(root, request)


def _undo_rows(root: Path, request: str, revision: str) -> tuple[Row, list[tuple[Any, ...]]]:
    doc, actual = _load(log_path(root, request), request)
    if actual != revision:
        raise storage.ConflictError("Проверьте версию квитанции поправки.")
    for name, expected in doc.get("guards", {}).items():
        if (not _writable(Path(name)) or not storage.inside_vault(root, name).is_file()
                or digest(storage.inside_vault(root, name).read_bytes()) != expected):
            raise storage.ConflictError(f"После поправки карточка изменилась. Отмена остановлена: {name}")
    rows = []
    for name, image in doc["images"].items():
        if not _writable(Path(name)):
            raise ValueError("Отмена указывает на недопустимый адрес.")
        target = storage.inside_vault(root, name)
        current = target.read_bytes() if target.is_file() else None
        if current is None or digest(current) != image["afterHash"]:
            raise storage.ConflictError(f"После поправки файл изменился. Отмена остановлена: {name}")
        rows.append((target, current, image["before"].encode() if image["before"] is not None else None))
    return doc, rows


def undo_images(root: Path, request: str, revision: str) -> dict[str, bytes | None]:
    _, rows = _undo_rows(root, request, revision)
    return {p.relative_to(root).as_posix(): previous for p, _, previous in rows}


def reverse(root: Path, request: str, revision: str) -> Row:
    path = log_path(root, request, undo=True)
    if path.exists():
        result = receipt(root, request)
        if result["revision"] != revision:
            raise storage.ConflictError("Проверьте версию квитанции поправки.")
        return result
    doc, rows = _undo_rows(root, request, revision)
    immutable_dirs = (state_store.state_bucket_rel_dir("receipt"), state_store.HISTORY_LINKS_REL_DIR)
    delete_reasons = {
        target: "undo_inbox_consume"
        for target, _, after in rows
        if after is None and target.relative_to(root).parent.as_posix() in immutable_dirs
    }
    marker = {"schema": 1, "requestId": request, "reverses": revision, "at": _stamp(), "actor": "ai"}
    rows.append((path, None, encode(marker)))
    storage.publish_transaction(
        root, paired_rows(root, rows, doc.get("pairs", {})), reasons=delete_reasons or None,
    )
    return receipt(root, request)


_TRIAGE_ACTION_KEYS = frozenset({
    "kind", "reason", "id", "triage_id", "source_id", "mode", "close",
    "reason_code", "triage_kind", "card_id", "entry_id", "event_id",
})
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_TRIAGE_ID_RE = re.compile(r"^[0-9a-f]{64}:[0-9a-f]{20}$")


def _validate_triage_action(action: Row) -> tuple[str, str | None, bool, str | None, str | None]:
    if action.keys() - _TRIAGE_ACTION_KEYS:
        raise ValueError("Указаны неподдерживаемые поля для восстановления triage.")
    raw_id, alias_id = action.get("id"), action.get("triage_id")
    if raw_id is not None and alias_id is not None and raw_id != alias_id:
        raise ValueError("Поля id и triage_id для восстановления triage должны совпадать.")
    triage_id = raw_id if raw_id is not None else alias_id
    source_id = action.get("source_id")
    if triage_id is not None and (not isinstance(triage_id, str) or not _TRIAGE_ID_RE.fullmatch(triage_id)):
        raise ValueError("Укажите корректный ID элемента triage.")
    if source_id is not None and (not isinstance(source_id, str) or not _HEX64.fullmatch(source_id)):
        raise ValueError("Укажите корректный ID источника.")
    if triage_id is None and source_id is None:
        raise ValueError("Укажите id или source_id для восстановления triage.")
    if triage_id is not None and source_id is not None and triage_id.split(":")[0] != source_id:
        raise ValueError("ID элемента triage не соответствует source_id.")
    mode = action.get("mode")
    if mode is not None and mode not in ("reclassify", "close"):
        raise ValueError("Для mode укажите reclassify или close.")
    close = action.get("close", False)
    if type(close) is not bool:
        raise ValueError("Для close укажите логическое значение.")
    if mode == "close":
        close = True
    elif mode == "reclassify" and close:
        raise ValueError("Нельзя одновременно указать mode='reclassify' и close=True.")
    reason_code = action.get("reason_code")
    if reason_code is not None and (not isinstance(reason_code, str) or reason_code not in REASON_CODES):
        raise ValueError("Укажите допустимый reason_code.")
    triage_kind = action.get("triage_kind")
    if triage_kind is not None and (not isinstance(triage_kind, str) or triage_kind not in TRIAGE_KINDS):
        raise ValueError("Укажите допустимый triage_kind.")
    for key in ("card_id", "entry_id", "event_id"):
        val = action.get(key)
        if val is not None and (not isinstance(val, str) or not val.strip() or val.splitlines() != [val]):
            raise ValueError(f"Укажите корректное строковое поле {key}.")
    digest_id = source_id or str(triage_id).split(":")[0]
    return digest_id, triage_id, close, reason_code, triage_kind


def _verify_close_eligible(
    root: Path, digest_id: str, jobs: dict[str, dict[str, Any]], orig_action: Row,
    step: Row, resolved_code: str, action: Row,
) -> None:
    if resolved_code in TERMINAL_TECH_REASON_CODES or bool(step.get("retryStopped")):
        return
    act_kind = orig_action.get("kind")
    line = orig_action.get("line")
    quote = orig_action.get("quote")
    for job in jobs.values():
        if not job.get("done"):
            continue
        for idx, done_step in job.get("steps", {}).items():
            if done_step.get("kind") == act_kind and idx < len(job.get("actions", [])):
                done_act = job["actions"][idx]
                if done_act.get("line") == line and done_act.get("quote") == quote:
                    if act_kind in inbox_core.PROJECT_ACTIONS and done_act.get("project") != orig_action.get("project"):
                        continue
                    if act_kind in inbox_core.DIRECTION_ACTIONS and done_act.get("direction") != orig_action.get("direction"):
                        continue
                    return
    if act_kind in (*inbox_core.PROJECT_ACTIONS, *inbox_core.DIRECTION_ACTIONS):
        target_id = action.get("card_id") or orig_action.get("project") or orig_action.get("direction")
        if not isinstance(target_id, str) or not target_id.strip():
            raise storage.ConflictError("Отсутствует адресат технического шага.")
        try:
            _, _, card, _ = load_stream_card(root, target_id)
        except FileNotFoundError:
            return
        if act_kind in ("project_event", "direction_event", "direction_desk"):
            entries = load_entries_state(root, card)
            field = "desk" if act_kind == "direction_desk" else "event"
            expected_text = orig_action.get("text") or quote
            entry_id = action.get("entry_id")
            if entry_id is not None:
                entry = entries.get(entry_id)
                if (entry and entry.get("field") == field
                        and any((r.get("id"), r.get("line"), r.get("quote")) == (digest_id, line, quote)
                                for r in entry.get("sources", ()))):
                    return
            elif any(
                e.get("field") == field and e.get("textSnapshot") == expected_text
                and any((r.get("id"), r.get("line"), r.get("quote")) == (digest_id, line, quote)
                        for r in e.get("sources", ()))
                for e in entries.values()
            ):
                return
    raise storage.ConflictError(
        "Технический шаг нельзя закрыть без подтверждения применённого результата или неустранимого сбоя."
    )


def _write_triage_updates(
    root: Path, digest_id: str, r_path: Path, raw: bytes, state_data: dict[str, Any] | None,
    step_updates: dict[tuple[str, int], Row], close_jobs: list[tuple[str, str, str, str]],
    audit_rows: list[Row],
) -> None:
    raw_lines = raw.decode("utf-8").splitlines(keepends=True)
    legacy_events: list[dict[str, Any]] = []
    legacy_step_lines: dict[tuple[str, int], tuple[int, int]] = {}
    for line_idx, line_str in enumerate(raw_lines):
        stripped = line_str.rstrip("\r\n")
        if stripped.startswith(BATCH_MARKER):
            ev = parse_markup(stripped, BATCH_MARKER)
            ev_pos = len(legacy_events)
            legacy_events.append(ev)
            if ev.get("op") == "step" and isinstance(ev.get("job"), str) and type(ev.get("index")) is int:
                legacy_step_lines[ev["job"], ev["index"]] = (line_idx, ev_pos)

    has_state_events = state_data is not None and isinstance(state_data.get("events"), list)
    state_events: list[dict[str, Any]] = list(state_data["events"]) if has_state_events else []  # type: ignore[index]
    mirrored = bool(
        legacy_events and state_events and len(state_events) >= len(legacy_events)
        and state_events[:len(legacy_events)] == legacy_events
    )

    md_changed = False
    state_events_changed = False
    for (job_name, step_idx), new_result in step_updates.items():
        if (job_name, step_idx) in legacy_step_lines:
            line_idx, ev_pos = legacy_step_lines[job_name, step_idx]
            old_line = raw_lines[line_idx]
            eol = old_line[len(old_line.rstrip("\r\n")):]
            updated_ev = {**legacy_events[ev_pos], "result": new_result}
            raw_lines[line_idx] = format_marker(BATCH_MARKER, updated_ev) + eol
            md_changed = True
            if mirrored:
                state_events[ev_pos] = updated_ev
                state_events_changed = True
        else:
            for ev in state_events:
                if ev.get("op") == "step" and ev.get("job") == job_name and ev.get("index") == step_idx:
                    ev["result"] = new_result
                    state_events_changed = True
                    break

    for q_id, job_path, src_path, resolved_code in close_jobs:
        state_events.extend([
            {"op": "begin", "job": q_id, "path": job_path, "source_path": src_path,
             "actions": [{"kind": "context", "line": 0, "quote": ""}], "recovery": True},
            {"op": "step", "job": q_id, "index": 0,
             "result": {"kind": "context", "line": 0, "quote": "",
                        "recoveredFromTriage": q_id, "reasonCode": resolved_code}},
            {"op": "end", "job": q_id},
        ])
        state_events_changed = True

    if md_changed:
        storage.replace_bytes(r_path, raw, "".join(raw_lines).encode("utf-8"))
    if audit_rows or state_events_changed:
        existing_rec = list((state_data or {}).get("triageRecoveries", []))
        if not isinstance(existing_rec, list):
            raise storage.ConflictError("Повреждён журнал восстановления triage.")
        updates: dict[str, Any] = {"triageRecoveries": [*existing_rec, *audit_rows]}
        if state_events_changed:
            updates["events"] = state_events
        state_store.write_domains(root, "receipt", digest_id, updates)
    inbox_core.read_journal(r_path.read_bytes(), digest_id, root=root)


def recover_triage(root: Path, action: Row) -> Row:
    """Preview/stage recovery for legacy open triage items without touching owner questions."""
    digest_id, triage_id, close, reason_code, triage_kind = _validate_triage_action(action)
    r_path = receipt_path(root, digest_id)
    raw = receipt_bytes(r_path, digest_id)
    if raw is None:
        raise storage.ConflictError("Квитанция разбора для восстановления triage не найдена.")
    try:
        orig = original_path(root, digest_id)
        if orig.is_symlink() or not orig.is_file() or inbox_core.file_digest(orig)[0] != digest_id:
            raise storage.ConflictError("Архивный оригинал отсутствует или повреждён.")
    except (FileNotFoundError, OSError, ValueError) as error:
        raise storage.ConflictError("Архивный оригинал отсутствует или повреждён.") from error

    state_data = load_receipt_state(root, digest_id)
    jobs, questions = inbox_core.read_journal(raw, digest_id, root=root)
    if state_data and "authorCorrections" in state_data:
        receipt_authors.clarification_authors(root, digest_id)

    step_index: dict[str, tuple[str, dict[str, Any], int, dict[str, Any]]] = {}
    for job_name, job in jobs.items():
        actions_list = job.get("actions")
        if not isinstance(actions_list, list):
            raise storage.ConflictError("Повреждён список действий журнала разбора.")
        for idx, step in job.get("steps", {}).items():
            if step.get("kind") != "triage":
                continue
            if not job.get("done"):
                raise storage.ConflictError("Незавершённый пакет разбора нельзя восстанавливать автоматически.")
            if type(idx) is not int or not 0 <= idx < len(actions_list) or not isinstance(actions_list[idx], dict):
                raise storage.ConflictError("В журнале отсутствует исходное действие для элемента triage.")
            if step.get("id") != inbox_core.question_id(digest_id, job_name, idx):
                raise storage.ConflictError("Идентификатор элемента triage не совпадает с журналом.")
            step_index[step["id"]] = (job_name, job, idx, step)

    if triage_id is not None:
        if triage_id not in step_index:
            raise storage.ConflictError("Указанный элемент triage не найден в журнале.")
        q_obj = questions.get(triage_id)
        if q_obj is None or q_obj.get("status") != "open" or triage_id in jobs:
            raise storage.ConflictError("Этот элемент triage уже закрыт или имеет ответ владельца.")
        targets = [step_index[triage_id]]
    else:
        open_qs = [q for q in questions.values() if q.get("status") == "open" and q["id"] not in jobs]
        if not open_qs:
            return {"sourceId": digest_id, "changed": False, "technicalCount": 0, "ownerQuestionCount": 0, "items": []}
        for q in open_qs:
            if q["id"] not in step_index:
                raise storage.ConflictError("Открытый элемент triage не связан с шагом журнала.")
        targets = [step_index[q["id"]] for q in open_qs]

    step_updates: dict[tuple[str, int], Row] = {}
    close_jobs: list[tuple[str, str, str, str]] = []
    audit_rows: list[Row] = []
    result_items: list[Row] = []
    tech_count = 0
    owner_count = 0
    stamp = _stamp()

    for job_name, job, idx, step in targets:
        orig_action = job["actions"][idx]
        q_id = step["id"]
        if orig_action.get("kind") == "triage":
            if (step.get("triageKind") == "technical" or step.get("reasonCode") is not None
                    or step.get("retryable") is True):
                raise storage.ConflictError("Несогласованное состояние явного вопроса владельца.")
            if triage_id is not None or close or triage_kind == "technical" or reason_code is not None:
                raise storage.ConflictError("Явный вопрос владельца нельзя закрыть или перевести в техническую ошибку.")
            owner_count += 1
            result_items.append({
                "id": q_id, "triageKind": "owner_question", "reasonCode": None,
                "retryable": False, "closed": False, "changed": False,
            })
            continue

        if triage_kind == "owner_question":
            raise storage.ConflictError("Технический сбой шага нельзя перевести в вопрос владельцу.")
        if "reasonCode" in step:
            stored_code = step["reasonCode"]
            if not isinstance(stored_code, str) or stored_code not in REASON_CODES:
                raise storage.ConflictError("Некорректный reasonCode у технического элемента triage.")
            if reason_code is not None and reason_code != stored_code:
                raise storage.ConflictError("Указанный reason_code противоречит сохранённому коду шага.")
            resolved_code = stored_code
        else:
            legacy_code = inbox_core.retry_code(orig_action, str(step.get("reason") or ""))
            if reason_code is not None:
                if legacy_code is not None and legacy_code != reason_code:
                    raise storage.ConflictError("Указанный reason_code противоречит исходной причине технического сбоя.")
                resolved_code = reason_code
            elif legacy_code is not None:
                resolved_code = legacy_code
            else:
                resolved_code = "storage_error" if step.get("line") == 0 else "invalid_value"
        retry_stopped = bool(step.get("retryStopped"))
        resolved_retryable = False if retry_stopped else (resolved_code in RETRYABLE_REASON_CODES)
        if close:
            _verify_close_eligible(root, digest_id, jobs, orig_action, step, resolved_code, action)

        needs_reclassify = (
            step.get("triageKind") != "technical"
            or step.get("reasonCode") != resolved_code
            or step.get("retryable") is not resolved_retryable
        )
        if needs_reclassify:
            fp = step.get("actionFingerprint") or inbox_core.action_fingerprint([orig_action])
            step_updates[job_name, idx] = {
                **step,
                "triageKind": "technical",
                "reasonCode": resolved_code,
                "retryable": resolved_retryable,
                "rootTriageId": step.get("rootTriageId") or q_id,
                "actionFingerprint": fp,
            }
        if close:
            close_jobs.append((q_id, job["path"], job["source_path"], resolved_code))
        item_changed = needs_reclassify or close
        if item_changed:
            audit_rows.append({
                "id": q_id, "mode": "close" if close else "reclassify",
                "triageKind": "technical", "reasonCode": resolved_code,
                "retryable": resolved_retryable, "closed": close,
                "reason": action["reason"], "actor": "ai", "updated": stamp,
            })
        tech_count += 1
        result_items.append({
            "id": q_id, "triageKind": "technical", "reasonCode": resolved_code,
            "retryable": resolved_retryable, "closed": close, "changed": item_changed,
        })

    if step_updates or close_jobs or audit_rows:
        _write_triage_updates(root, digest_id, r_path, raw, state_data, step_updates, close_jobs, audit_rows)

    changed = any(item["changed"] for item in result_items)
    summary: Row = {
        "sourceId": digest_id, "changed": changed,
        "technicalCount": tech_count, "ownerQuestionCount": owner_count, "items": result_items,
    }
    if triage_id is not None and len(result_items) == 1:
        only = result_items[0]
        summary.update(
            id=only["id"], triageKind=only["triageKind"], reasonCode=only["reasonCode"],
            retryable=only["retryable"], closed=only["closed"],
        )
    return summary

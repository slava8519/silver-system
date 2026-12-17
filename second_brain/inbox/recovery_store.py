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

from ..core import storage
from ..people.visibility_api import StagedSources, staged_visibility as staged_visibility

Row = dict[str, Any]
Images = dict[str, bytes]
CARDS = ("Directions", "Projects", "Tasks", "Plans")
STATES = ("projects", "directions", "tasks", "plans", "key_results", "objectives", "gantt_groups",
          "receipts", "history_links")
LOG = "Settings/State/history_corrections"


def encode(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _writable(rel: Path) -> bool:
    if rel.is_absolute() or any(p.startswith(".") for p in rel.parts):
        return False
    if rel.suffix == ".md":
        return rel.parts[0] in CARDS or rel.parts[:2] == ("Sources", "Processed")
    return (len(rel.parts) == 4 and rel.suffix == ".json" and rel.parts[:2] == ("Settings", "State")
            and rel.parts[2] in STATES)


def _paths(root: Path, *, include_inputs: bool) -> Iterator[tuple[str, Path]]:
    folders = [*CARDS, "Sources/Processed", *("Settings/State/" + s for s in STATES)]
    if include_inputs:
        folders.extend(("Settings/Intake", "Notes", "Sources/Originals", "Sources/Extracted",
                        "Archive/ProjectHistory", "Archive/DirectionHistory", "Archive/State/history"))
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
        if name in changed and name.startswith("Settings/State/") and not name.startswith("Settings/State/history_links/"):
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
    marker = {"schema": 1, "requestId": request, "reverses": revision, "at": _stamp(), "actor": "ai"}
    rows.append((path, None, encode(marker)))
    storage.publish_transaction(root, paired_rows(root, rows, doc.get("pairs", {})))
    return receipt(root, request)

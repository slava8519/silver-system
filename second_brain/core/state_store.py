"""Canonical JSON structured state store under Settings/State/.

Replaces hidden HTML-comment JSON payloads inside Markdown cards for all pure
machine-managed domains (plan hierarchy, scope exclusions, plan project choices,
OKR edge weights, OKR measurements, OKR criteria events, wording history, task
readiness readings, schedule/due/dependency histories, Gantt audit history,
project refresh markers, applied Inbox markers, and brief change history) while
keeping Markdown cards clean, Git-friendly, and cloud-sync safe.

One-way dependency: state_store -> storage (no circular imports).
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Iterator, Mapping, cast

from . import storage
from .types import Record, StateDocument


STATE_DIR = "Settings/State"
ARCHIVE_STATE_DIR = "Archive/State"
SCHEMA_VERSION = 1

BUCKETS = {
    "plan": "plans",
    "key_result": "key_results",
    "task": "tasks",
    "objective": "objectives",
    "gantt_group": "gantt_groups",
    "project": "projects",
    "direction": "directions",
    "report_issue": "reports",
    "person": "people",
    "team": "teams",
    "owner": "owner",
    "receipt": "receipts",
    "capture": "arrivals",
    "card_question": "questions",
    "preference": "preferences",
}
ARCHIVE_BUCKETS = {
    "task": "tasks",
    "history": "history",
}
REVISION_KINDS = frozenset((
    "plan", "key_result", "task", "objective", "gantt_group", "project", "direction", "person", "team", "owner", "report_issue",
    "preference",
))
BUCKET_TO_KIND = {bucket: kind for kind, bucket in BUCKETS.items()}

_SAFE_ID = re.compile(r"[A-Za-z0-9._-]{1,120}")
UNSET = object()


def _validate_kind(kind: str) -> str:
    if not isinstance(kind, str) or kind not in BUCKETS:
        raise ValueError(f"Неизвестный тип структурированного состояния: {kind!r}")
    return kind


def _validate_id(entity_id: str) -> str:
    if not isinstance(entity_id, str) or not entity_id.strip() or entity_id.splitlines() != [entity_id] or "\0" in entity_id:
        raise ValueError("Укажите корректный ID карточки для структурированного состояния.")
    return entity_id


def filename_for(entity_id: str) -> str:
    """Return a portable, collision-free JSON filename for an entity ID."""
    entity_id = _validate_id(entity_id)
    if _SAFE_ID.fullmatch(entity_id) and not entity_id.startswith(".") and entity_id not in (".", ".."):
        return f"{entity_id}.json"
    digest = hashlib.sha256(entity_id.encode("utf-8")).hexdigest()
    return f"id-{digest}.json"


def state_path(root: str | Path, kind: str, entity_id: str) -> Path:
    """Resolve the canonical JSON path for one entity inside Settings/State/."""
    kind = _validate_kind(kind)
    return storage.inside_vault(Path(root), f"{STATE_DIR}/{BUCKETS[kind]}/{filename_for(entity_id)}")


def relative_path(root: Path, kind: str, entity_id: str) -> str:
    return state_path(root, kind, entity_id).relative_to(Path(root)).as_posix()


def pending_version(root: Path, path: Path, current: bytes | None) -> bytes | None:
    if not (root / storage.PENDING_JOURNAL).exists():
        return current
    return storage.visible_version(path, current, storage.previous_versions(root))


def has_state(root: Path, kind: str, entity_id: str) -> bool:
    return read_bytes(root, kind, entity_id) is not None


@dataclass
class _Snapshot:
    raw: dict[tuple[Path, str, str], bytes | None] = field(default_factory=dict)
    parsed: dict[tuple[Path, str, str], StateDocument | None] = field(default_factory=dict)


_snapshot: ContextVar[_Snapshot | None] = ContextVar("state_read_snapshot", default=None)


@contextmanager
def read_snapshot() -> Iterator[None]:
    """Reuse JSON while deriving one read-only projection of an entity.

    Never enclose a write. Each projection starts fresh, including nested
    scopes. Reads outside the scope always observe the current files.
    """
    token = _snapshot.set(_Snapshot())
    try:
        yield
    finally:
        _snapshot.reset(token)


def read_bytes(root: str | Path, kind: str, entity_id: str) -> bytes | None:
    snapshot = _snapshot.get()
    if snapshot is None or not isinstance(entity_id, str):
        return _read_bytes(root, kind, entity_id)
    key = Path(root), kind, entity_id
    if key not in snapshot.raw:
        snapshot.raw[key] = _read_bytes(root, kind, entity_id)
    return snapshot.raw[key]


def _read_bytes(root: str | Path, kind: str, entity_id: str) -> bytes | None:
    if kind not in BUCKETS or not isinstance(entity_id, str) or not entity_id.strip():
        return None
    try:
        path = state_path(root, kind, entity_id)
    except ValueError as error:
        # A redirected path cannot be treated as an absent state file. That
        # would silently downgrade a composite revision to Markdown alone.
        raise storage.ConflictError("Проверьте путь к файлу структурированного состояния.") from error
    if not path.exists():
        return pending_version(Path(root), path, None)
    if path.is_symlink() or not path.is_file():
        raise storage.ConflictError(f"Проверьте файл структурированного состояния: {path.relative_to(Path(root)).as_posix()}")
    return pending_version(Path(root), path, path.read_bytes())


def parse_state(
    root: Path, path: Path, raw: bytes, *, expected_kind: str | None = None, expected_id: str | None = None,
) -> StateDocument:
    rel = path.relative_to(Path(root)).as_posix()
    try:
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("root must be object")
        if data.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("invalid schema_version")
        kind = data.get("kind")
        entity_id = data.get("id")
        if kind not in BUCKETS or not isinstance(entity_id, str) or not entity_id.strip():
            raise ValueError("invalid kind or id")
        if expected_kind is not None and kind != expected_kind:
            raise ValueError("kind mismatch")
        if expected_id is not None and entity_id != expected_id:
            raise ValueError("id mismatch")
        if path.name != filename_for(entity_id):
            raise ValueError("filename mismatch")
        if kind == "capture":
            for key in ("id", "intent", "revision"):
                if not isinstance(data.get(key), str) or not re.fullmatch(r"[a-f0-9]{64}", data[key]):
                    raise ValueError("invalid arrival receipt")
            saved = Path(data["path"])
            if not ((saved.parent == Path("Inbox") and saved.suffix == ".md")
                    or (saved.parent == Path("Sources/Originals") and saved.stem == data["revision"])):
                raise ValueError("invalid capture path")
    except (UnicodeDecodeError, ValueError, TypeError, KeyError) as error:
        raise storage.ConflictError(f"Проверьте файл структурированного состояния: {rel}") from error
    return cast(StateDocument, data)


def read_state(root: Path, kind: str, entity_id: str) -> StateDocument | None:
    """Read and validate one entity's canonical JSON state, or return None if absent."""
    kind = _validate_kind(kind)
    entity_id = _validate_id(entity_id)
    snapshot = _snapshot.get()
    key = Path(root), kind, entity_id
    if snapshot is not None and key in snapshot.parsed:
        return snapshot.parsed[key]
    path = state_path(root, kind, entity_id)
    raw = read_bytes(root, kind, entity_id)
    result = parse_state(root, path, raw, expected_kind=kind, expected_id=entity_id) if raw is not None else None
    if snapshot is not None:
        snapshot.parsed[key] = result
    return result


def get_domain(root: Path | None, kind: str, entity_id: str | None, domain: str) -> tuple[bool, object]:
    """Return (present, value) for one domain inside an entity's JSON state."""
    if root is None or not entity_id or kind not in BUCKETS:
        return False, None
    data = read_state(root, kind, entity_id)
    if data is None or domain not in data:
        return False, None
    return True, cast(Mapping[str, Any], data)[domain]


def serialize(kind: str, entity_id: str, payload: Mapping[str, Any]) -> bytes:
    kind = _validate_kind(kind)
    entity_id = _validate_id(entity_id)
    body: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "kind": kind, "id": entity_id}
    for key in sorted(k for k in payload if k not in ("schema_version", "kind", "id")):
        body[key] = payload[key]
    return (json.dumps(body, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def prepare_domains(root: Path, kind: str, entity_id: str, updates: Mapping[str, Any]) -> tuple[Path, bytes | None, bytes]:
    """Build updated JSON bytes in memory without writing to disk yet."""
    kind = _validate_kind(kind)
    entity_id = _validate_id(entity_id)
    path = state_path(root, kind, entity_id)
    before = None
    data: dict[str, Any] = {}
    if path.exists():
        if path.is_symlink() or not path.is_file():
            raise storage.ConflictError(f"Проверьте файл структурированного состояния: {path.relative_to(Path(root)).as_posix()}")
        before = path.read_bytes()
        data = dict(parse_state(root, path, before, expected_kind=kind, expected_id=entity_id))
    merged = dict(data)
    for key, value in updates.items():
        if key in ("schema_version", "kind", "id"):
            raise ValueError(f"Служебное поле {key} нельзя переопределять.")
        merged[key] = value
    after = serialize(kind, entity_id, merged)
    return path, before, after


def create_record(
    root: Path, fields: Mapping[str, Any], body: str, *, kinds: Mapping[str, str],
    state: Mapping[str, object] | None = None,
) -> Path:
    """Create a card and initial links under the caller's lock, without inheriting orphaned state."""
    kind, identifier = fields["type"], fields["id"]
    if has_state(root, kind, identifier):
        raise storage.ConflictError("Состояние карточки уже существует. Проверьте её ID.")
    if not state:
        return storage.publish_record(root, fields, body, kinds=kinds)
    path, data = storage.prepare_record_bytes(root, fields, body, kinds=kinds)
    target = state_path(root, kind, identifier)
    payload = serialize(kind, identifier, state)
    storage.publish_transaction(root, [(path, None, data), (target, None, payload, path)])
    return path


def write_domains(root: Path, kind: str, entity_id: str, updates: Mapping[str, Any]) -> tuple[Path, bytes]:
    """Atomically write one or more domain keys to Settings/State/<bucket>/<id>.json."""
    path, before, after = prepare_domains(root, kind, entity_id, updates)
    if before != after:
        path.parent.mkdir(parents=True, exist_ok=True)
        storage.replace_bytes(path, before, after)
    return path, after


def write_domain(root: Path, kind: str, entity_id: str, domain: str, value: Any) -> tuple[Path, bytes]:
    return write_domains(root, kind, entity_id, {domain: value})


def delete_state(root: Path, kind: str, entity_id: str) -> bool:
    if kind not in BUCKETS or not entity_id:
        return False
    path = state_path(root, kind, entity_id)
    if not path.exists():
        return False
    parse_state(root, path, path.read_bytes(), expected_kind=kind, expected_id=entity_id)
    path.unlink()
    return True


def archive_destination(root: Path, kind: str, entity_id: str) -> Path:
    """Reserve no files during preview. Publication creates the selected path exclusively."""
    base = f"{ARCHIVE_STATE_DIR}/{BUCKETS[_validate_kind(kind)]}"
    name = filename_for(entity_id)
    dst = storage.inside_vault(root, f"{base}/{name}")
    index = 2
    while dst.exists():
        dst = storage.inside_vault(root, f"{base}/{Path(name).stem}-{index}.json")
        index += 1
    return dst


def archive_state(root: Path, kind: str, entity_id: str) -> Path | None:
    """Move state alone when its card is managed by a separate workflow."""
    if kind not in BUCKETS or not entity_id:
        return None
    src = state_path(root, kind, entity_id)
    if not src.is_file() or src.is_symlink():
        return None
    raw = src.read_bytes()
    parse_state(root, src, raw, expected_kind=kind, expected_id=entity_id)
    dst = archive_destination(root, kind, entity_id)
    storage.publish_transaction(root, [(dst, None, raw), (src, raw, None)])
    return dst


def effective_revision(
    root: str | Path | None, kind: str, entity_id: str, md_revision: str, *, state_bytes: Any = UNSET,
) -> str:
    """Combine Markdown and structured JSON state into one optimistic-lock SHA-256."""
    if root is None or kind not in REVISION_KINDS or not isinstance(entity_id, str) or not entity_id.strip():
        return md_revision
    if state_bytes is UNSET:
        state_bytes = read_bytes(root, kind, entity_id)
    if state_bytes is None:
        return md_revision
    state_hash = hashlib.sha256(state_bytes).hexdigest()
    combined = b"sb-state-rev-v1\n" + md_revision.encode("ascii") + b"\n" + state_hash.encode("ascii")
    return hashlib.sha256(combined).hexdigest()


def apply_revision(root: str | Path | None, record: Record, *, state_bytes: Any = UNSET) -> Record:
    """Preserve raw md_revision and set composite revision when structured state exists."""
    md_rev = record.get("md_revision", record["revision"])
    record["md_revision"] = md_rev
    record["revision"] = effective_revision(root, record["type"], record["id"], md_rev, state_bytes=state_bytes)
    return record


def iter_state_files(root: Path, kind: str | None = None, *, include_captures: bool = True) -> Iterator[tuple[str, Path]]:
    """Scan ordinary state. Only an explicit preference scan may see the owner's settings.

    In particular, link rewrites on rename must never rewrite an approved
    snapshot or a receipt. The personalization domain checks its own pairs.
    """
    base = storage.inside_vault(Path(root), STATE_DIR)
    if not base.is_dir() or base.is_symlink():
        return
    if kind is not None:
        buckets = [(_validate_kind(kind), BUCKETS[kind])]
    else:
        buckets = [(k, bucket) for k, bucket in BUCKETS.items() if k != "preference"]
    for item_kind, bucket in buckets:
        if item_kind in ("capture", "card_question") and not include_captures:
            continue
        folder = base / bucket
        if not folder.is_dir() or folder.is_symlink():
            continue
        for entry in sorted(folder.iterdir()):
            if entry.name.startswith(".") or entry.is_symlink() or not entry.is_file():
                continue
            if entry.suffix.lower() != ".json":
                continue
            yield item_kind, entry


def archive_state_path(root: Path, bucket_kind: str, entity_id: str) -> Path:
    if bucket_kind not in ARCHIVE_BUCKETS:
        raise ValueError(f"Неизвестный архивный бакет состояния: {bucket_kind!r}")
    return storage.inside_vault(Path(root), f"{ARCHIVE_STATE_DIR}/{ARCHIVE_BUCKETS[bucket_kind]}/{filename_for(entity_id)}")


def read_archive_state(root: Path, bucket_kind: str, entity_id: str) -> StateDocument | None:
    if bucket_kind not in ARCHIVE_BUCKETS or not isinstance(entity_id, str) or not entity_id.strip():
        return None
    try:
        path = archive_state_path(root, bucket_kind, entity_id)
    except ValueError as error:
        raise storage.ConflictError("Проверьте путь к архивному файлу состояния.") from error
    raw = None
    if path.exists():
        if path.is_symlink() or not path.is_file():
            raise storage.ConflictError(f"Проверьте архивный файл состояния: {path.relative_to(Path(root)).as_posix()}")
        raw = path.read_bytes()
    raw = pending_version(Path(root), path, raw)
    if raw is None:
        return None
    rel = path.relative_to(Path(root)).as_posix()
    try:
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("invalid archive state")
        if data.get("kind") != bucket_kind or data.get("id") != entity_id:
            raise ValueError("archive state mismatch")
    except (UnicodeDecodeError, ValueError, TypeError) as error:
        raise storage.ConflictError(f"Проверьте архивный файл состояния: {rel}") from error
    return cast(StateDocument, data)


def prepare_archive_state(
    root: Path, bucket_kind: str, entity_id: str, updates: Mapping[str, Any],
) -> tuple[Path, bytes | None, bytes]:
    if bucket_kind not in ARCHIVE_BUCKETS:
        raise ValueError(f"Неизвестный архивный бакет состояния: {bucket_kind!r}")
    entity_id = _validate_id(entity_id)
    path = archive_state_path(root, bucket_kind, entity_id)
    before = None
    data: dict[str, Any] = {}
    if path.exists():
        if path.is_symlink() or not path.is_file():
            raise storage.ConflictError(f"Проверьте архивный файл состояния: {path.relative_to(Path(root)).as_posix()}")
        before = path.read_bytes()
        data = dict(read_archive_state(root, bucket_kind, entity_id) or {})
    merged: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "kind": bucket_kind, "id": entity_id}
    for k, v in data.items():
        if k not in ("schema_version", "kind", "id"):
            merged[k] = v
    for k, v in updates.items():
        if k in ("schema_version", "kind", "id"):
            raise ValueError(f"Служебное поле {k} нельзя переопределять.")
        merged[k] = v
    ordered: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "kind": bucket_kind, "id": entity_id}
    for k in sorted(k for k in merged if k not in ("schema_version", "kind", "id")):
        ordered[k] = merged[k]
    after = (json.dumps(ordered, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return path, before, after


def iter_archive_state_files(root: Path, bucket_kind: str | None = None) -> Iterator[tuple[str, Path]]:
    base = storage.inside_vault(Path(root), ARCHIVE_STATE_DIR)
    if not base.is_dir() or base.is_symlink():
        return
    items = [(bucket_kind, ARCHIVE_BUCKETS[bucket_kind])] if bucket_kind is not None else list(ARCHIVE_BUCKETS.items())
    for kind_key, folder_name in items:
        folder = base / folder_name
        if not folder.is_dir() or folder.is_symlink():
            continue
        for entry in sorted(folder.iterdir()):
            if entry.name.startswith(".") or entry.is_symlink() or not entry.is_file():
                continue
            if entry.suffix.lower() != ".json":
                continue
            yield kind_key, entry

"""Move reviewed Inbox files while keeping their immutable originals and receipts."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Mapping, Protocol, Union

from . import inbox_activity, inbox_core
from ..core import brief, storage
from . import receipts_api as check_sources


_INBOX_SETTINGS = "Settings/Inbox.md"


class _VaultService(Protocol):
    root: Path


_Vault = Union[_VaultService, Path, str]


def _vault_root(service: _Vault) -> Path:
    return Path(service) if isinstance(service, (str, Path)) else service.root


def archive_copy_enabled(root: Path) -> bool:
    """Return whether reviewed Inbox files should also keep a named copy in Archive/Inbox/."""
    settings = storage.inside_vault(Path(root), _INBOX_SETTINGS)
    if not settings.exists() or settings.is_symlink() or not settings.is_file():
        return True
    try:
        text = settings.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return True
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line in ("---", "..."):
            continue
        key, sep, val = line.partition(":")
        if sep and key.strip().casefold() == "archive_copy":
            cleaned = val.strip().strip("\"'").casefold()
            if cleaned in ("false", "no", "0", "off"):
                return False
            if cleaned in ("true", "yes", "1", "on"):
                return True
    return True


def completed_original(service: _Vault, digest: str, check: Mapping[str, Any] | None = None) -> Path | None:
    """A damaged, unfinished or deferred review must keep its incoming copy."""
    root = _vault_root(service)
    receipt = inbox_core.receipt_path(root, digest)
    raw = inbox_core.receipt_bytes(receipt, digest)
    if raw is None or inbox_core.manual_remainder(raw, root=root, digest=digest):
        return None
    jobs, questions = inbox_core.read_journal(raw, digest, root=root)
    if questions or any(not job["done"] for job in jobs.values()) or inbox_core.window_remaining(jobs):
        return None
    checked: Mapping[str, Any] = check if check is not None else check_sources.check_after_intake(root, digest)
    if checked["status"] != "ok":
        message = checked["issues"]["items"][0]["message"]
        raise storage.ConflictError(message)
    return inbox_core.original_path(root, digest)


def archive_target(root: Path, incoming: Path, digest: str) -> Path:
    """Resolve the destination path in Archive/Inbox/ without mutating the vault."""
    return _target(root, incoming, digest)


def _target(root: Path, incoming: Path, digest: str) -> Path:
    relative = incoming.relative_to(root / "Inbox")
    folder = Path("Archive/Inbox")
    generated = relative.parent == Path("Transcripts") and re.fullmatch(r"[0-9a-f]{64}\.md", relative.name)
    number = 0
    while True:
        number += 1
        if generated:
            # The transcript header links to ../../Sources/Originals from a depth of two.
            version = "" if number == 1 else f" ({number})"
            label = folder / f"Transcript {relative.stem}{version}.md"
        else:
            # Keep even maximum-length filenames intact in the versions directory.
            parent = folder if number == 1 else folder / "Versions" / str(number)
            label = parent / relative
        target = storage.inside_vault(root, label)
        if not target.exists() or (target.is_file() and inbox_core.file_digest(target)[0] == digest):
            return target


def _link_transcript(service: _Vault, incoming: Path, original: Path) -> None:
    """A generated receipt should still open its transcript after the Inbox copy moves."""
    root = _vault_root(service)
    if (incoming.parent != root / "Inbox/Transcripts" or incoming.suffix != ".md"
            or not re.fullmatch("[0-9a-f]{64}", incoming.stem)):
        return
    receipt = inbox_core.receipt_path(root, incoming.stem)
    previous = inbox_core.receipt_bytes(receipt, incoming.stem)
    if previous is None:
        return
    label = "Расшифровка для разбора"
    old = storage.markdown_link(label, incoming, receipt.parent).encode()
    new = storage.markdown_link(label, original, receipt.parent).encode()
    rows = previous.splitlines(keepends=True)
    updated = b"".join(row.replace(old, new, 1) if row.rstrip(b"\r\n") == old else row for row in rows)
    storage.replace_bytes(receipt, previous, updated)


def _move(
    service: _Vault, incoming: Path, digest: str, target: Path, original: Path,
    *, live_incoming: Path | None = None,
) -> None:
    root = _vault_root(service)
    # Refuse a changed input and never replace a same-named archived version.
    if inbox_core.file_digest(incoming)[0] != digest:
        raise storage.ConflictError("Входящий изменился перед переносом. Повторите просмотр.")
    inbox_activity.remember_inbox_date(root, incoming, digest, live_incoming=live_incoming)
    if archive_copy_enabled(root):
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            storage.link_exclusive(incoming, target)
        except FileExistsError:
            if inbox_core.file_digest(target)[0] != digest:
                raise storage.ConflictError("Архивный файл изменился. Повторите просмотр.")
    else:
        if not original.is_file() or inbox_core.file_digest(original)[0] != digest:
            raise storage.ConflictError("Не найден проверенный оригинал в Sources/Originals/ для удаления копии из Inbox.")
    _link_transcript(root, incoming, original)
    if inbox_core.file_digest(incoming)[0] != digest:
        raise storage.ConflictError("Входящий изменился во время переноса. Проверьте обе версии.")
    incoming.unlink()


def finish_review(
    service: _Vault, path: str, digest: str, *, live_incoming: Path | None = None,
) -> dict[str, Any]:
    root = _vault_root(service)
    with storage.write_lock(root):
        checked = check_sources.check_after_intake(root, digest)
        if checked["status"] != "ok":
            return {"check": checked}
        try:
            original = completed_original(root, digest, checked)
            if original:
                incoming = inbox_core.incoming_path(root, path, attachments=True, missing_ok=True)
                if incoming.exists() and inbox_core.file_digest(incoming)[0] == digest:
                    _move(root, incoming, digest, _target(root, incoming, digest), original, live_incoming=live_incoming)
        except (ValueError, OSError) as error:
            # The review is already committed. Keep its receipt available for a retry.
            return {"check": checked, "archiveIssue": {"path": path, "reason": str(error), "reasonCode": "archive_failed"}}
        return {"check": checked}


def archive_inbox(root: Path | str, *, apply: bool = False, limit: int = 10) -> dict[str, Any]:
    resolved = inbox_core.ensure_inbox_folders(root)
    files, errors = [], []
    moved = 0
    with storage.write_lock(resolved) if apply else storage.vault_lock(resolved, write=False):
        for path in inbox_core.list_inbox_files(resolved):
            relative = path.relative_to(resolved).as_posix()
            try:
                digest, _ = inbox_core.file_digest(path)
                original = completed_original(resolved, digest)
                if original is None:
                    continue
                keep_copy = archive_copy_enabled(resolved)
                target = _target(resolved, path, digest)
                if apply:
                    _move(resolved, path, digest, target, original)
                    moved += 1
                dest = target if keep_copy else original
                files.append({"path": relative, "archivePath": dest.relative_to(resolved).as_posix()})
            except (OSError, ValueError) as error:
                errors.append({"path": relative, "reason": str(error), "reasonCode": "archive_failed"})
    return {"archived": moved, "files": brief.page(files, limit, 0), "issues": brief.page(errors, limit, 0)}

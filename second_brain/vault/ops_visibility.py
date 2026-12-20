"""Visibility classification and redaction policy for the operation journal (Stage 1A.2)."""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
import re
from typing import Any, Mapping, Sequence
import unicodedata

from ..core import evidence, op_log, receipts, storage
from ..inbox import api as inbox_api
from ..people import api as people_api


SAFE_SUMMARY_VOCABULARY: dict[str, str] = {
    "close_with_cascade": "Каскадное закрытие объектов плана",
    "ops.undo": "Отмена завершённой операции журнала",
}

_PRIVATE_RECORD_KINDS = frozenset({"person", "owner", "preference"})
_PRIVATE_LINK_RE = re.compile(
    r"(?i)(?:^|[^a-z0-9_])(?:archive/)?people/|settings/owner\.md|settings/(?:preferences|glossary|workflows)/|settings/state/(?:people|owner|preferences)/"
)
_SOURCE_COMMENT_PREFIXES: dict[str, str] = {
    "<!-- okr-source: ": "single",
    "<!-- okr-criterion: ": "nested",
    "<!-- task-readiness: ": "nested",
    "<!-- brain-schedule: ": "list",
    "<!-- brain-project-entry: ": "list",
    "<!-- brain-gantt: ": "list",
}
_ORIGINAL_HEX_RE = re.compile(r"Sources/Originals/([0-9a-f]{64})\.(?:md|txt)\Z")


def _norm_rel(rel_path: str) -> str:
    return unicodedata.normalize("NFC", rel_path.replace("\\", "/")).lstrip("./")


def is_private_path(rel_path: str | None) -> bool:
    """Return True if the vault-relative path belongs to a personal/private area."""
    if not rel_path or not isinstance(rel_path, str):
        return False
    norm = _norm_rel(rel_path)
    cf = norm.casefold()
    if cf in ("settings/owner.md", "archive/settings/owner.md"):
        return True
    parts = PurePosixPath(cf).parts
    if not parts:
        return False
    if parts[0] == "people" or parts[:2] == ("archive", "people"):
        return True
    if parts[:3] in (
        ("settings", "state", "people"),
        ("settings", "state", "owner"),
        ("settings", "state", "preferences"),
        ("archive", "state", "people"),
        ("archive", "state", "owner"),
        ("archive", "state", "preferences"),
    ):
        return True
    return storage.is_personalization_path(norm)


def is_source_private(
    root: Path,
    ref: Mapping[str, Any],
    *,
    cache: dict[Path, Any] | None = None,
) -> bool:
    """Check whether a source citation references a personal path or private excerpt (fail-closed)."""
    src_path = ref.get("path")
    if not isinstance(src_path, str) or not src_path:
        return False
    if is_private_path(src_path):
        return True
    if not evidence.is_original_path(src_path):
        return False
    source_id = ref.get("id")
    if not isinstance(source_id, str) or not re.fullmatch(r"[0-9a-f]{64}", source_id):
        match = _ORIGINAL_HEX_RE.fullmatch(_norm_rel(src_path))
        source_id = match.group(1) if match else ""
    line = ref.get("line")
    quote = ref.get("quote")
    if not source_id or type(line) is not int:
        return True
    try:
        protected_receipt = inbox_api.private_source_lines(root, source_id, cache=cache)
        if line in protected_receipt:
            if not isinstance(quote, str) or not quote:
                return True
            people_api.require_shared_sources(root, [{"path": src_path, "id": source_id, "line": line, "quote": quote}])
            receipts.require_shared_original(root, source_id, line, quote, quote, cache=cache)
    except (OSError, ValueError, storage.ConflictError):
        return True
    return False


def _extract_sources_from_obj(obj: Any, out: list[Mapping[str, Any]]) -> None:
    if isinstance(obj, dict):
        for key in ("source",):
            val = obj.get(key)
            if isinstance(val, dict) and "path" in val:
                out.append(val)
        for key in ("sources", "beforeSources"):
            vals = obj.get(key)
            if isinstance(vals, list):
                for item in vals:
                    if isinstance(item, dict) and "path" in item:
                        out.append(item)
        for key, val in obj.items():
            if key not in ("source", "sources", "beforeSources"):
                _extract_sources_from_obj(val, out)
    elif isinstance(obj, list):
        for item in obj:
            _extract_sources_from_obj(item, out)


def _extract_sources_from_bytes(raw: bytes | None) -> list[Mapping[str, Any]]:
    if not raw:
        return []
    text = raw.decode("utf-8", errors="replace")
    refs: list[Mapping[str, Any]] = []
    stripped = text.lstrip()
    if stripped.startswith("{"):
        try:
            _extract_sources_from_obj(json.loads(text), refs)
        except ValueError:
            pass
    for line in text.splitlines():
        if not line.endswith(" -->"):
            continue
        for prefix, mode in _SOURCE_COMMENT_PREFIXES.items():
            idx = line.rfind(prefix)
            if idx < 0:
                continue
            try:
                payload = json.loads(line[idx + len(prefix):-4])
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            if mode == "single" and "path" in payload:
                refs.append(payload)
            elif mode == "nested" and isinstance(payload.get("source"), dict):
                refs.append(payload["source"])
            elif mode == "list":
                for item in payload.get("sources") or ():
                    if isinstance(item, dict) and "path" in item:
                        refs.append(item)
    return refs


def _bytes_contain_private_data(
    root: Path,
    raw: bytes | None,
    *,
    cache: dict[Path, Any] | None = None,
) -> bool:
    if not raw:
        return False
    text = raw.decode("utf-8", errors="replace")
    if _PRIVATE_LINK_RE.search(text):
        return True
    for ref in _extract_sources_from_bytes(raw):
        if is_source_private(root, ref, cache=cache):
            return True
    return False


def safe_summary(command: str, target_kind: str, entry_count: int) -> dict[str, Any]:
    """Return a fixed-vocabulary non-sensitive operation summary."""
    return {
        "action": command,
        "label": SAFE_SUMMARY_VOCABULARY.get(command, "Операция журнала"),
        "targetKind": target_kind,
        "entryCount": entry_count,
        "redacted": True,
    }


def redact_conflicts(
    conflicts: Sequence[Mapping[str, Any]],
    *,
    private: bool,
    include_personal: bool,
) -> list[dict[str, Any]]:
    """Filter private conflict details when personal mode is disabled."""
    if not private or include_personal:
        return [dict(item) for item in conflicts]
    return [
        {
            "code": str(item.get("code", "conflict")),
            "message": "Обнаружен конфликт в личной области. Проверьте операцию в авторизованной панели владельца.",
            "redacted": True,
        }
        for item in conflicts
    ]


def redact_error(message: str, *, private: bool, include_personal: bool) -> str:
    """Redact private error strings when personal mode is disabled."""
    if not private or include_personal:
        return message
    return "Операция относится к личной области. Подробности доступны только в авторизованной панели владельца."


class VaultVisibilityPolicy(op_log.VisibilityPolicy):
    """Domain visibility policy combining people, owner profile, and inbox receipt visibility."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()

    def _entry_is_private(
        self,
        entry: Mapping[str, Any],
        *,
        cache: dict[Path, Any] | None = None,
    ) -> bool:
        if entry.get("private"):
            return True
        rel_path = entry.get("rel_path") or entry.get("relPath")
        paired_path = entry.get("paired_path") or entry.get("pairedPath")
        record_kind = entry.get("record_kind") or entry.get("recordKind")
        if is_private_path(rel_path) or is_private_path(paired_path):
            return True
        if record_kind in _PRIVATE_RECORD_KINDS:
            return True
        for key in ("before_bytes", "after_bytes"):
            if _bytes_contain_private_data(self.root, entry.get(key), cache=cache):
                return True
        for ref in entry.get("sources") or ():
            if isinstance(ref, Mapping) and is_source_private(self.root, ref, cache=cache):
                return True
        return False

    def _guard_is_private(
        self,
        guard: Mapping[str, Any],
        *,
        cache: dict[Path, Any] | None = None,
    ) -> bool:
        if is_private_path(guard.get("relPath") or guard.get("rel_path")):
            return True
        if (guard.get("targetKind") or guard.get("target_kind")) in _PRIVATE_RECORD_KINDS:
            return True
        expected = guard.get("expected")
        if isinstance(expected, Mapping):
            refs: list[Mapping[str, Any]] = []
            if (guard.get("guardType") or guard.get("guard_type")) == "source_revision" and "path" in expected:
                refs.append(expected)
            _extract_sources_from_obj(expected, refs)
            for ref in refs:
                if is_source_private(self.root, ref, cache=cache):
                    return True
        return False

    def classify_operation(
        self,
        *,
        command: str,
        target_kind: str,
        target_id: str,
        entries: Sequence[Mapping[str, Any]],
    ) -> bool:
        """Return True if any affected path, card kind, content link, or citation is personal/private."""
        del command, target_id
        if target_kind in _PRIVATE_RECORD_KINDS:
            return True
        cache: dict[Path, Any] = {}
        return any(self._entry_is_private(entry, cache=cache) for entry in entries)

    def is_operation_private(self, op: Mapping[str, Any]) -> bool:
        """Evaluate the most restrictive combination of historical and current visibility."""
        if op.get("private") or op.get("targetKind") in _PRIVATE_RECORD_KINDS:
            return True
        cache: dict[Path, Any] = {}
        summary = op.get("summary")
        if isinstance(summary, Mapping):
            refs: list[Mapping[str, Any]] = []
            _extract_sources_from_obj(summary, refs)
            if any(is_source_private(self.root, ref, cache=cache) for ref in refs):
                return True
        for entry in op.get("entries") or ():
            if isinstance(entry, Mapping) and self._entry_is_private(entry, cache=cache):
                return True
        for guard in op.get("guards") or ():
            if isinstance(guard, Mapping) and self._guard_is_private(guard, cache=cache):
                return True
        return False

    def redact_operation(self, op: Mapping[str, Any], *, include_personal: bool) -> dict[str, Any]:
        """Redact private paths, names, digests, guards, and raw summary fields when personal is False."""
        copy = dict(op)
        effective_private = self.is_operation_private(copy)
        copy["private"] = effective_private
        summary = copy.get("summary")
        clean_summary = dict(summary) if isinstance(summary, Mapping) else {}
        clean_summary.pop("requestFingerprint", None)

        if not effective_private or include_personal:
            copy["summary"] = clean_summary
            copy["redacted"] = False
            copy["diffSuppressed"] = False
            return copy

        entries = copy.get("entries")
        entry_count = len(entries) if isinstance(entries, Sequence) else int(clean_summary.get("entryCount") or 0)
        copy["targetId"] = "[скрыто]"
        copy["summary"] = safe_summary(str(copy.get("command", "")), str(copy.get("targetKind", "")), entry_count)
        copy["redacted"] = True
        copy["diffSuppressed"] = True

        if isinstance(entries, Sequence):
            redacted_entries: list[dict[str, Any]] = []
            for entry in entries:
                item = dict(entry)
                item["relPath"] = "[скрытый путь]"
                if item.get("pairedPath") is not None:
                    item["pairedPath"] = "[скрытый путь]"
                if item.get("recordId") is not None:
                    item["recordId"] = "[скрыто]"
                item["beforeSha"] = None
                item["afterSha"] = None
                item["private"] = True
                item["redacted"] = True
                redacted_entries.append(item)
            copy["entries"] = redacted_entries

        guards = copy.get("guards")
        if isinstance(guards, Sequence):
            copy["guards"] = [
                {"guardType": str(g.get("guardType", "")), "redacted": True}
                for g in guards
                if isinstance(g, Mapping)
            ]

        note = copy.get("resolutionNote")
        if isinstance(note, Mapping):
            copy["resolutionNote"] = {
                **({"resolvedAt": note["resolvedAt"]} if "resolvedAt" in note else {}),
                "redacted": True,
            }
        return copy

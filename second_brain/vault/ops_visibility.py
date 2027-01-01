"""Visibility classification and redaction policy for the operation journal (Stage 1A.2)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
from typing import Any, Mapping, Sequence
import unicodedata

from ..core import draft_store, evidence, op_log, primitives, receipts, storage
from ..inbox import api as inbox_api
from ..people import api as people_api


SAFE_SUMMARY_VOCABULARY: dict[str, str] = {
    "close_with_cascade": "Каскадное закрытие объектов плана",
    "draft.commit": "Применение подтверждённого черновика",
    "ops.undo": "Отмена завершённой операции журнала",
    "okr.create": "Создание ключевого результата OKR",
    "okr.delete": "Удаление или архивирование карточки OKR",
    "okr.rename": "Переименование цели, КР или инициативы",
    "okr.move": "Перенос ключевого результата между целями",
    "okr.order": "Изменение порядка целей и КР в плане",
    "okr.weights": "Пакетное обновление весов OKR",
    "okr.criterion_rename": "Переименование критерия ключевого результата",
    "okr.criterion_delete": "Удаление критерия ключевого результата",
    "plan.scope": "Изменение участия строки в расчёте плана",
    "plan.activate": "Утверждение черновика плана",
    "plan.rename": "Переименование или смена периода плана",
    "plan.delete": "Удаление или архивирование плана",
    "plan.carryover": "Перенос целей и незавершённых задач в следующий план",
    "gantt.outcome": "Изменение режима оценки и сроков цели или КР",
    "task.readiness": "Запись готовности задачи",
    "plan.close": "Закрытие цикла плана",
    "glossary.auto_archive": "Авто-архивация устаревших предложений словаря",
    "glossary.bulk_archive": "Массовое архивирование записей словаря",
    "glossary.bulk_defer": "Перенос предложений словаря в бэклог",
    "glossary.reject_proposed": "Отклонение предложений словаря агентом",
    "context.interactive_apply": "Прямое применение ситуативного навыка из чата",
    "context.bulk_forget": "Массовое удаление предложений ситуативных навыков",
}

_PRIVATE_RECORD_KINDS = frozenset({
    "person", "owner", "preference", "glossary_term",
    "context_skill", "context_binding", "context_proposal", "context_version",
    "context_batch", "skill_migration",
})
PRIVATE_LINK_RE = re.compile(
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


def norm_rel(rel_path: str) -> str:
    """Normalize a vault-relative path to NFC POSIX form without leading './'."""
    return unicodedata.normalize("NFC", rel_path.replace("\\", "/")).lstrip("./")


def is_private_path(rel_path: str | None) -> bool:
    """Return True if the vault-relative path belongs to a personal/private area."""
    if not rel_path or not isinstance(rel_path, str):
        return False
    norm = norm_rel(rel_path)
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
    if not isinstance(source_id, str) or not primitives.is_hex64(source_id):
        source_id = evidence.match_original_digest(norm_rel(src_path)) or ""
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


def is_original_source_private(
    root: Path,
    source_id: str,
    *,
    cache: dict[Path, Any] | None = None,
) -> bool:
    """Check whether a whole original (by 64-hex SHA) has any private fact or receipt line (fail-closed on corrupt state)."""
    if not isinstance(source_id, str) or not primitives.is_hex64(source_id):
        return True
    try:
        if people_api.private_fact_lines(root, source_id, cache=cache):
            return True
    except (OSError, ValueError, storage.ConflictError):
        return True
    try:
        if inbox_api.private_source_lines(root, source_id, cache=cache):
            return True
    except FileNotFoundError:
        processed_p = root / "Sources" / "Processed" / f"{source_id}.md"
        receipt_p = root / "Settings" / "State" / "receipts" / f"{source_id}.json"
        if os.path.lexists(processed_p) or os.path.lexists(receipt_p):
            return True
    except (OSError, ValueError, storage.ConflictError):
        return True
    return False


def _whole_file_original_guard_private(
    root: Path,
    path_str: str,
    *,
    cache: dict[Path, Any] | None = None,
) -> bool:
    if is_private_path(path_str):
        return True
    if not evidence.is_original_path(path_str):
        return False
    digest = evidence.match_original_digest(norm_rel(path_str))
    if not digest:
        return True
    return is_original_source_private(root, digest, cache=cache)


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


def extract_comment_sources(line: str) -> list[Mapping[str, Any]]:
    """Extract structured source citation dicts embedded in HTML source comments on one line."""
    if not line.endswith(" -->"):
        return []
    refs: list[Mapping[str, Any]] = []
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
        if mode == "single":
            refs.append(payload)
        elif mode == "nested" and isinstance(payload.get("source"), dict):
            refs.append(payload["source"])
        elif mode == "list":
            for item in payload.get("sources") or ():
                if isinstance(item, dict):
                    refs.append(item)
    return refs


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
        for ref in extract_comment_sources(line):
            if "path" in ref:
                refs.append(ref)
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
    if PRIVATE_LINK_RE.search(text):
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


def redact_review_items(items: Sequence[Mapping[str, Any]], *, private: bool, personal: bool) -> list[dict[str, Any]]:
    """Redact review items when draft is private and personal mode is disabled."""
    if not private or personal:
        return [dict(r) for r in items]
    return [{
        "itemId": r.get("itemId"), "draftId": r.get("draftId"), "generation": r.get("generation"),
        "itemKind": r.get("itemKind"), "status": r.get("status"), "title": "[скрыто]",
        "details": {"redacted": True},
        "resolution": {"redacted": True} if r.get("resolution") is not None else None,
        "updatedAt": r.get("updatedAt"), "redacted": True,
    } for r in items]


def redact_validation(val: Mapping[str, Any] | None, *, private: bool, personal: bool) -> dict[str, Any] | None:
    """Redact validation conflicts and warnings when draft is private and personal mode is disabled."""
    if val is None or not private or personal:
        return dict(val) if val is not None else None
    return {
        **val,
        "conflicts": redact_conflicts(val.get("conflicts") or (), private=True, include_personal=False),
        "warnings": [{**dict(w), "title": "[скрыто]", "redacted": True} for w in (val.get("warnings") or ())],
        "redacted": True,
    }


def redact_decisions(decisions: Sequence[Mapping[str, Any]], *, private: bool, personal: bool) -> list[dict[str, Any]]:
    """Redact decision reasons when draft is private and personal mode is disabled."""
    if not private or personal:
        return [dict(d) for d in decisions]
    return [{**dict(d), "reason": "[скрыто]" if d.get("reason") else d.get("reason"), "redacted": True} for d in decisions]


def redact_draft_summary(draft: Mapping[str, Any], *, personal: bool, live_private: bool | None = None) -> dict[str, Any]:
    """Redact top-level draft summary fields when private and personal mode is disabled."""
    copy = dict(draft)
    eff_private = bool(copy.get("private")) if live_private is None else bool(live_private)
    copy["private"] = eff_private
    if eff_private and not personal:
        copy.update({"intent": "[скрыто]", "targetKey": "[скрыто]", "scope": {}, "redacted": True})
    else:
        copy["redacted"] = False
    copy["ownerReviewRequired"] = copy.get("approvalMode") == "owner_review" or (eff_private and not personal)
    return copy


def read_draft_blob_safe(
    root: Path, draft: Mapping[str, Any], rel: str, sha: str | None, state_home: Path | str | None,
) -> bytes | None:
    """Read a draft blob by SHA, falling back to Sources/Originals for purged inbox_batch originals."""
    if not sha:
        return None
    try:
        return draft_store.read_blob(root, sha, state_home=state_home, allow_binding_mismatch=bool(draft.get("bindingMismatch")))
    except op_log.OpLogIntegrityError:
        if draft.get("kind") == "inbox_batch" and rel.startswith(("Sources/Originals/", "Inbox/", "Archive/Inbox/")):
            for ext in (".md", ".txt"):
                cand = root / "Sources" / "Originals" / f"{sha}{ext}"
                if cand.is_file() and not cand.is_symlink() and hashlib.sha256(raw := cand.read_bytes()).hexdigest() == sha:
                    return raw
            if draft.get("status") == "committed":
                return None
        raise


def evaluate_draft_live_private(
    root: Path, draft: Mapping[str, Any], *, gen_data: Mapping[str, Any] | None = None,
    policy_entries: Sequence[Mapping[str, Any]] | None = None, state_home: Path | str | None = None,
    cache: dict[Path, Any] | None = None,
) -> bool:
    """Combine historical draft privacy with live vault visibility (People/, receipts, staged entries/guards)."""
    if draft.get("private"):
        return True
    vis_cache = cache if cache is not None else {}
    target_key = draft.get("targetKey")
    if isinstance(target_key, str) and primitives.is_hex64(target_key):
        if is_original_source_private(root, target_key, cache=vis_cache):
            return True
    scope = draft.get("scope")
    if isinstance(scope, Mapping):
        for path_key in ("relPath", "path"):
            if is_private_path(scope.get(path_key)):
                return True
        for id_key in ("revision", "sourceId"):
            val = scope.get(id_key)
            if isinstance(val, str) and primitives.is_hex64(val):
                if is_original_source_private(root, val, cache=vis_cache):
                    return True
    active_gen = gen_data
    if active_gen is None and int(draft.get("generation") or 0) > 0:
        loaded = draft_store.get_draft(
            root, str(draft["draftId"]), generation=int(draft["generation"]),
            state_home=state_home, allow_binding_mismatch=bool(draft.get("bindingMismatch")),
        )
        active_gen = loaded.get("generationData") if loaded else None
    if active_gen is not None:
        if policy_entries is None:
            entries_to_check: list[dict[str, Any]] = []
            for item in active_gen.get("manifest") or ():
                rel = str(item["rel_path"])
                a_bytes = None
                if item.get("after_sha"):
                    try:
                        a_bytes = read_draft_blob_safe(root, draft, rel, str(item["after_sha"]), state_home)
                    except op_log.OpLogError:
                        return True
                entries_to_check.append({
                    "rel_path": rel, "record_kind": item.get("record_kind"), "record_id": item.get("record_id"),
                    "action": item.get("action"), "after_bytes": a_bytes, "paired_path": item.get("paired_path"),
                    "private": bool(item.get("private")),
                })
        else:
            entries_to_check = [dict(e) for e in policy_entries]
        if VaultVisibilityPolicy(root).is_operation_private({
            "private": False, "targetKind": draft.get("kind"),
            "entries": entries_to_check, "guards": active_gen.get("guards") or (),
        }):
            return True
    return False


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
            gtype = guard.get("guardType") or guard.get("guard_type")
            refs: list[Mapping[str, Any]] = []
            if gtype in ("source_revision", "original_verified") and "path" in expected:
                if "line" not in expected and "sha256" in expected and evidence.is_original_path(str(expected["path"])):
                    if _whole_file_original_guard_private(self.root, str(expected["path"]), cache=cache):
                        return True
                else:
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

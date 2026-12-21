"""Fail-closed egress policy evaluation, pre-send re-verification, and minimal audit (Stage 1A.5)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
from typing import Any, Mapping, Sequence
import unicodedata

from ..core import schedule_store, storage
from ..inbox import api as inbox_api
from ..personalization import api as personalization_api
from . import ops_visibility

_LOCAL_ONLY_TAG_RE = re.compile(
    r"(?:^|[\s,(])(?:#local[-_]only|#private|#personal)(?=$|[\s,.;:!?)\]])",
    re.IGNORECASE | re.MULTILINE,
)
_PRIVATE_COMMENT_RE = re.compile(
    r"<!--\s*(?:local[-_ ]?only|private|personal|egress\s*:\s*(?:local[-_ ]?only|deny|false)|"
    r"[^>]*(?:\"|')visibility(?:\"|')\s*:\s*(?:\"|')(?:personal|private|local_only)(?:\"|'))\b",
    re.IGNORECASE,
)
_PRIVATE_REF_RE = re.compile(
    r"(?i)(?:^|[^a-z0-9_])(?:archive/)?people/|settings/owner\.md|settings/(?:preferences|glossary|workflows)/|settings/state/(?:people|owner|preferences)/"
)
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_ORIGINAL_PATH_RE = re.compile(r"^Sources/Originals/([0-9a-f]{64})\.(?:md|txt)$")
_FRONTMATTER_BOOL_TRUE = frozenset({"true", "yes", "1"})
_RESTRICTED_VALUES = frozenset({"local_only", "local-only", "private", "personal", "confidential", "deny", "false", "none"})
_DEFAULT_TAGGED_PREFIXES = ("Directions/", "Projects/")


def _norm_rel(rel_path: str) -> str:
    return unicodedata.normalize("NFC", rel_path.replace("\\", "/")).lstrip("./")


def _extract_frontmatter_scalars(raw: bytes) -> dict[str, str]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return {}
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    end_idx = next((i for i, ln in enumerate(lines[1:], 1) if ln.strip() in ("---", "...")), None)
    if end_idx is None:
        return {}
    scalars: dict[str, str] = {}
    for ln in lines[1:end_idx]:
        key, sep, val = ln.partition(":")
        if not sep:
            continue
        k = key.strip(" \"'").casefold()
        if not k or k in scalars:
            continue
        v = val.strip()
        if v.startswith(("[", "{")):
            scalars[k] = v
        else:
            try:
                scalars[k] = storage.parse_scalar(v)
            except ValueError:
                scalars[k] = v.strip(" \"'")
    return scalars


def _has_private_frontmatter(scalars: Mapping[str, str]) -> str | None:
    if scalars.get("local_only", "").strip().casefold() in _FRONTMATTER_BOOL_TRUE:
        return "local_only_marker"
    if scalars.get("personal", "").strip().casefold() in _FRONTMATTER_BOOL_TRUE:
        return "personal_marker"
    if scalars.get("private", "").strip().casefold() in _FRONTMATTER_BOOL_TRUE:
        return "private_marker"
    for field in ("egress", "egress_mode", "visibility", "sensitivity"):
        val = scalars.get(field, "").strip().casefold()
        if val in _RESTRICTED_VALUES:
            return f"{field}_{val}"
    return None


def _matches_tagged_source(rel_path: str, scalars: Mapping[str, str], tagged_sources: Sequence[str]) -> bool:
    if not tagged_sources:
        return False
    norm = _norm_rel(rel_path)
    direction_val = scalars.get("direction", "").strip()
    raw_tags = scalars.get("tags", "")
    tag_set: set[str] = set()
    if raw_tags.startswith("["):
        try:
            loaded = json.loads(raw_tags)
            if isinstance(loaded, list):
                tag_set = {str(t).strip().casefold() for t in loaded if isinstance(t, str)}
        except ValueError:
            pass
    elif raw_tags:
        tag_set = {t.strip().lstrip("#").casefold() for t in raw_tags.split(",") if t.strip()}

    for entry in tagged_sources:
        clean = _norm_rel(entry)
        if clean.startswith("direction:"):
            target_dir = clean[len("direction:"):].strip()
            if direction_val and direction_val == target_dir:
                return True
        elif clean.startswith("tag:"):
            target_tag = clean[len("tag:"):].strip().casefold()
            if target_tag and target_tag in tag_set:
                return True
        else:
            prefix = clean.rstrip("/")
            if norm == prefix or norm.startswith(prefix + "/"):
                return True
    return False


def _inspect_source_entry(
    root: Path,
    source: str | Mapping[str, Any],
    *,
    job: str,
    policy: Mapping[str, Any],
    cache: dict[Path, Any],
) -> tuple[bool, str, dict[str, Any]]:
    """Inspect a single source fail-closed before any external context formation."""
    raw_path = source if isinstance(source, str) else (source.get("relPath") or source.get("path") or "")
    if not isinstance(raw_path, str) or not raw_path.strip() or "\0" in raw_path:
        return False, "unknown_visibility", {"path": "[invalid]", "reason": "unknown_visibility"}
    rel = _norm_rel(raw_path.strip())
    if ops_visibility.is_private_path(rel):
        return False, "private_path", {"path": "[redacted_private]", "reason": "private_path"}

    try:
        disk_path = storage.inside_vault(root, rel)
    except ValueError:
        return False, "unknown_visibility", {"path": rel, "reason": "unknown_visibility"}

    raw_bytes: bytes | None = None
    if isinstance(source, Mapping):
        if isinstance(source.get("rawBytes"), (bytes, bytearray)):
            raw_bytes = bytes(source["rawBytes"])
        elif isinstance(source.get("content"), str):
            raw_bytes = source["content"].encode("utf-8")

    if raw_bytes is None:
        if os.path.islink(disk_path):
            return False, "unknown_visibility", {"path": rel, "reason": "unknown_visibility"}
        if not disk_path.exists():
            return False, "missing_source", {"path": rel, "reason": "missing_source"}
        if not disk_path.is_file():
            return False, "unknown_visibility", {"path": rel, "reason": "unknown_visibility"}
        try:
            raw_bytes = disk_path.read_bytes()
        except OSError:
            return False, "unknown_visibility", {"path": rel, "reason": "unknown_visibility"}

    if isinstance(source, Mapping) and "line" in source:
        if ops_visibility.is_source_private(root, source, cache=cache):
            return False, "private_citation", {"path": rel, "reason": "private_citation"}

    orig_match = _ORIGINAL_PATH_RE.fullmatch(rel)
    digest = orig_match.group(1) if orig_match else hashlib.sha256(raw_bytes).hexdigest()
    try:
        if inbox_api.private_source_lines(root, digest, cache=cache):
            return False, "mixed_private_content", {"path": rel, "reason": "mixed_private_content"}
    except (OSError, ValueError):
        # Missing receipt is normal for unreviewed Inbox/*.md; only unreadable existing receipt fails closed.
        receipt_p = root / "Sources" / "Processed" / f"{digest}.md"
        if os.path.lexists(receipt_p):
            return False, "unknown_visibility", {"path": rel, "reason": "unknown_visibility"}

    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False, "unsupported_material", {"path": rel, "reason": "unsupported_material"}
    if "\0" in text:
        return False, "unsupported_material", {"path": rel, "reason": "unsupported_material"}

    scalars = _extract_frontmatter_scalars(raw_bytes)
    fm_reason = _has_private_frontmatter(scalars)
    if fm_reason is not None:
        return False, fm_reason, {"path": rel, "reason": fm_reason}
    if _LOCAL_ONLY_TAG_RE.search(text) or _PRIVATE_COMMENT_RE.search(text) or _PRIVATE_REF_RE.search(text):
        return False, "mixed_private_content", {"path": rel, "reason": "mixed_private_content"}

    vis_policy = ops_visibility.VaultVisibilityPolicy(root)
    if vis_policy.classify_operation(
        command=job,
        target_kind="egress_check",
        target_id=digest,
        entries=[{"rel_path": rel, "action": "update", "after_bytes": raw_bytes}],
    ):
        return False, "mixed_private_content", {"path": rel, "reason": "mixed_private_content"}

    if job == "nightly-inbox":
        tagged = _matches_tagged_source(rel, scalars, policy.get("tagged_sources") or ())
        if not tagged and not bool(policy.get("allow_general_inbox", False)):
            return False, "not_in_tagged_sources", {"path": rel, "reason": "not_in_tagged_sources"}

    # Check if explicit kind/path is unknown outside standard managed/inbox text areas when tagged check applies
    parts = PurePosixPath(rel).parts
    if not parts or parts[0].startswith("."):
        return False, "unknown_visibility", {"path": rel, "reason": "unknown_visibility"}

    return True, "approved", {"path": rel, "sourceId": digest, "byteLen": len(raw_bytes)}


def evaluate_egress(
    vault_root: Path | str,
    *,
    job: str,
    sources: Sequence[str | Mapping[str, Any]] = (),
    recipient: str | None = None,
    require_external: bool = False,
    require_all_sources: bool = False,
    derived_outputs: Sequence[str | Mapping[str, Any]] = (),
    policy: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate fail-closed egress policy BEFORE forming any external context."""
    root = Path(vault_root).expanduser().resolve()
    policy_valid = True
    if policy is None:
        try:
            loaded = personalization_api.read_schedule_policy(root, strict=True)
        except (OSError, ValueError):
            policy_valid = False
            loaded = personalization_api.read_schedule_policy(root, strict=False)
    else:
        loaded = dict(policy)
        policy_valid = bool(loaded.get("valid", True))

    egress_mode = str(loaded.get("egress_mode") or "local_only")
    policy_version = int(loaded.get("policy_version") or 1)
    policy_revision = loaded.get("revision")
    raw_jobs = loaded.get("jobs")
    jobs_cfg: Mapping[str, Any] = raw_jobs if isinstance(raw_jobs, Mapping) else {}
    raw_job = jobs_cfg.get(job)
    job_cfg: Mapping[str, Any] = raw_job if isinstance(raw_job, Mapping) else {}
    recipients = [str(r) for r in (loaded.get("opt_in_recipients") or ())]
    eff_recipient = recipient if recipient is not None else job_cfg.get("recipient")
    if eff_recipient is None and len(recipients) == 1:
        eff_recipient = recipients[0]

    base_meta: dict[str, Any] = {
        "job": job,
        "egressMode": egress_mode,
        "effectiveMode": "opt_in" if (policy_valid and egress_mode == "opt_in") else "local_only",
        "policyVersion": policy_version,
        "policyRevision": policy_revision,
        "recipient": eff_recipient,
        "recipientCategory": "approved_opt_in" if (policy_valid and egress_mode == "opt_in" and eff_recipient in recipients) else "none",
        "personal": False,
        "approvedSources": [],
        "excludedSources": [],
        "excludedCount": 0,
        "incompleteCoverage": False,
        "coverageWarning": None,
    }

    if not policy_valid:
        return {
            **base_meta,
            "allowed": False,
            "reason": "policy_invalid",
            "diagnosticReason": "refused_egress",
        }
    if egress_mode != "opt_in":
        return {
            **base_meta,
            "allowed": False,
            "reason": "local_only_policy",
            "diagnosticReason": "refused_egress" if require_external else None,
        }
    if job_cfg.get("enabled") is False:
        return {
            **base_meta,
            "allowed": False,
            "reason": "job_disabled",
            "diagnosticReason": "refused_egress" if require_external else None,
        }
    if job_cfg.get("allow_external") is not True:
        return {
            **base_meta,
            "allowed": False,
            "reason": "job_external_not_approved",
            "diagnosticReason": "refused_egress" if require_external else None,
        }
    if not isinstance(eff_recipient, str) or not eff_recipient.strip() or eff_recipient not in recipients:
        return {
            **base_meta,
            "allowed": False,
            "reason": "recipient_not_approved",
            "diagnosticReason": "refused_egress",
        }

    all_inputs = [*sources, *derived_outputs]
    cache: dict[Path, Any] = {}
    approved: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for item in all_inputs:
        ok, reason, info = _inspect_source_entry(root, item, job=job, policy=loaded, cache=cache)
        if ok:
            approved.append(info)
        else:
            excluded.append(info)

    incomplete = len(excluded) > 0
    if all_inputs and (not approved or (require_all_sources and incomplete)):
        return {
            **base_meta,
            "allowed": False,
            "approvedSources": approved if not require_all_sources else [],
            "excludedSources": excluded,
            "excludedCount": len(excluded),
            "incompleteCoverage": incomplete,
            "coverageWarning": "Часть материалов исключена политикой приватности и остаётся локально." if incomplete else None,
            "reason": excluded[0]["reason"] if excluded else "refused_egress",
            "diagnosticReason": "refused_egress",
        }

    return {
        **base_meta,
        "allowed": True,
        "approvedSources": approved,
        "excludedSources": excluded,
        "excludedCount": len(excluded),
        "incompleteCoverage": incomplete,
        "coverageWarning": (
            "Исключены закрытые или неразмеченные источники; охват контекста неполный."
            if incomplete
            else None
        ),
        "reason": "approved",
        "diagnosticReason": None,
    }


def reverify_egress_before_send(
    vault_root: Path | str,
    initial_decision: Mapping[str, Any],
    *,
    job: str,
    sources: Sequence[str | Mapping[str, Any]] = (),
    recipient: str | None = None,
    require_all_sources: bool = False,
) -> dict[str, Any]:
    """Re-read live Settings/Schedule.md and halt immediately if policy was revoked or narrowed."""
    fresh = evaluate_egress(
        vault_root,
        job=job,
        sources=sources,
        recipient=recipient or initial_decision.get("recipient"),
        require_external=True,
        require_all_sources=require_all_sources,
        policy=None,
    )
    initial_paths = {s.get("path") for s in (initial_decision.get("approvedSources") or ()) if isinstance(s, Mapping)}
    fresh_paths = {s.get("path") for s in (fresh.get("approvedSources") or ()) if isinstance(s, Mapping)}
    revoked = (
        not fresh["allowed"]
        or fresh["egressMode"] != "opt_in"
        or fresh.get("recipient") != initial_decision.get("recipient")
        or not initial_paths.issubset(fresh_paths)
    )
    if revoked:
        return {
            **fresh,
            "allowed": False,
            "halted": True,
            "revoked": True,
            "diagnosticReason": "refused_egress",
            "reason": fresh.get("reason") or "policy_revoked",
        }
    return {**fresh, "halted": False, "revoked": False}


def sanitize_inbox_context(
    vault_root: Path | str,
    source_rel: str,
    raw_bytes: bytes,
    *,
    incomplete_coverage: bool = False,
) -> dict[str, Any]:
    """Form minimal personal=False sanitized context payload for an approved Inbox/*.md source."""
    del vault_root
    text = raw_bytes.decode("utf-8-sig")
    lines = [{"n": idx, "text": line} for idx, line in enumerate(text.splitlines(), 1) if line.strip()]
    digest = hashlib.sha256(raw_bytes).hexdigest()
    return {
        "personal": False,
        "sourcePath": _norm_rel(source_rel),
        "sourceId": digest,
        "incompleteCoverage": bool(incomplete_coverage),
        "lineCount": len(lines),
        "lines": lines,
    }


def record_egress_context(
    vault_root: Path | str,
    decision: Mapping[str, Any],
    *,
    target: str,
    byte_volume: int,
    state_home: Path | str | None = None,
) -> dict[str, Any] | None:
    """Record minimal egress_audit row ONLY when external context is actually emitted (>0 bytes, opt_in)."""
    if not decision.get("allowed") or decision.get("egressMode") != "opt_in" or byte_volume <= 0:
        return None
    return schedule_store.record_egress_audit(
        vault_root,
        policy_version=int(decision.get("policyVersion") or 1),
        target=target,
        recipient_category=str(decision.get("recipientCategory") or "approved_opt_in"),
        byte_volume=int(byte_volume),
        state_home=state_home,
    )

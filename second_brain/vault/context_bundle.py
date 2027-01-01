"""Read-only, privacy-filtered, byte-budgeted context bundle / handoff builder."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from ..core import environment_notes, storage, text_utils
from ..people import api as people_api
from ..personalization import api as personalization_api
from ..planning import api as planning_api
from ..projects import api as projects_api
from ..reports import api as reports_api
from ..search import api as search_api
from . import context_skills, context_targets, ops_visibility

DEFAULT_MAX_BYTES = 8500
MIN_MAX_BYTES = 2000
MAX_MAX_BYTES = 40000
GLOSSARY_SCOPE_LIMIT = 50
_ALLOWED_KEYS = frozenset({
    "target", "operation", "purpose", "audience",
    "withoutPersonalization", "without_personalization",
    "includeGlossary", "include_glossary",
    "skipSkillIds", "skip_skill_ids",
    "votes", "selectionRevision", "selection_revision",
    "maxBytes", "max_bytes", "maxChars", "max_chars",
})
_FORBIDDEN_PREFIXES = (
    "Settings/", "Inbox/", "Sources/Originals/",
    "Sources/Arrivals/", "Sources/Processed/", "Archive/Inbox/",
)


def _is_allowed_context_path(rel_path: str) -> bool:
    if not rel_path or "\\" in rel_path or rel_path.startswith("/") or ".." in rel_path.split("/"):
        return False
    if ops_visibility.is_private_path(rel_path) or any(rel_path.startswith(prefix) for prefix in _FORBIDDEN_PREFIXES):
        return False
    parts = rel_path.split("/")
    return len(parts) >= 2 and parts[0] in search_api.READ_MD_FOLDERS and rel_path.lower().endswith(".md")


def _parse_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, Mapping) or (set(payload.keys()) - _ALLOWED_KEYS):
        raise ValueError("invalid_fields")
    if "target" not in payload or "operation" not in payload:
        raise ValueError("invalid_fields")
    target = personalization_api.validate_target_shape(payload["target"])
    operation = payload["operation"]
    if not isinstance(operation, str) or operation not in personalization_api.CONTEXT_OPERATIONS:
        raise ValueError("invalid_fields")
    purpose = payload.get("purpose", "owner")
    if not isinstance(purpose, str) or purpose not in personalization_api.PURPOSE_VALUES:
        raise ValueError("invalid_fields")
    audience = payload.get("audience", "owner")
    if not isinstance(audience, str) or audience not in personalization_api.AUDIENCE_VALUES:
        raise ValueError("invalid_fields")
    without_p = personalization_api.pick_alias_key(payload, "withoutPersonalization", "without_personalization", default=False, ignore_none=True)
    include_glossary = personalization_api.pick_alias_key(payload, "includeGlossary", "include_glossary", default=False, ignore_none=True)
    if type(without_p) is not bool or type(include_glossary) is not bool:
        raise ValueError("invalid_fields")
    raw_skips = personalization_api.pick_alias_key(payload, "skipSkillIds", "skip_skill_ids", default=None, ignore_none=True)
    skip_ids: list[str] = []
    if raw_skips is not None:
        if isinstance(raw_skips, (str, bytes, bytearray)) or not isinstance(raw_skips, Sequence):
            raise ValueError("invalid_fields")
        skip_ids = [personalization_api.validate_uuidv4(item) for item in raw_skips]
        if len(set(skip_ids)) != len(skip_ids):
            raise ValueError("invalid_fields")
    has_votes = "votes" in payload and payload["votes"] is not None
    sel_rev = personalization_api.pick_alias_key(payload, "selectionRevision", "selection_revision", default=None, ignore_none=True)
    if has_votes != (sel_rev is not None):
        raise ValueError("invalid_fields")
    votes: dict[str, str] | None = None
    if has_votes:
        raw_votes = payload["votes"]
        if not isinstance(raw_votes, Mapping) or not all(isinstance(k, str) for k in raw_votes):
            raise ValueError("invalid_fields")
        sel_rev = personalization_api.validate_hex64(sel_rev)
        votes = dict(raw_votes)
    max_bytes = personalization_api.pick_alias_key(
        payload, "maxBytes", "max_bytes", default=DEFAULT_MAX_BYTES,
        extra_keys=("maxChars", "max_chars"), ignore_none=True,
    )
    if type(max_bytes) is not int or not (MIN_MAX_BYTES <= max_bytes <= MAX_MAX_BYTES):
        raise ValueError("invalid_fields")
    return {
        "target": target,
        "operation": operation,
        "purpose": purpose,
        "audience": audience,
        "withoutPersonalization": without_p,
        "includeGlossary": include_glossary,
        "skipSkillIds": sorted(skip_ids),
        "votes": votes,
        "selectionRevision": sel_rev,
        "maxBytes": max_bytes,
    }


def _excerpt_from_record(vault_root: Path, rec: Mapping[str, Any], kind: str) -> dict[str, Any] | None:
    raw_path = rec.get("_path")
    if not isinstance(raw_path, str):
        return None
    rel_path = Path(raw_path).resolve().relative_to(vault_root).as_posix()
    if not _is_allowed_context_path(rel_path):
        return None
    body = str(rec.get("body") or "")
    lines = body.splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return None
    start = int(rec.get("body_start", 1))
    end = start + len(lines) - 1
    return {"path": rel_path, "start": start, "end": end, "text": "\n".join(lines), "kind": kind}


def _read_lines_excerpt(vault_root: Path, rel_path: str, start: int, end: int, kind: str) -> dict[str, Any] | None:
    if not _is_allowed_context_path(rel_path) or end < start or start < 1:
        return None
    bounded_end = min(end, start + search_api.MAX_READ_LINES - 1)
    res = search_api.read_lines(vault_root, rel_path, start, bounded_end, numbered=False)
    text = str(res.get("text") or "")
    if not text.strip():
        return None
    return {"path": res["path"], "start": int(res["start"]), "end": int(res["end"]), "text": text, "kind": kind}


def _compact_task_ref(
    kind: str,
    identifier: str | None,
    title: str,
    revision: str | None,
    rec: Mapping[str, Any] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    ref: dict[str, Any] = {"kind": kind, "id": identifier, "title": title, "revision": revision}
    if rec is not None:
        for field in ("status", "due", "direction"):
            val = rec.get(field)
            if val is not None:
                ref[field] = val
    if extra:
        ref.update(extra)
    return ref


def _extract_target_and_context(
    vault_root: Path,
    session: context_targets.TargetResolverSession,
    norm_target: Mapping[str, Any],
    target_rev: str | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    kind = str(norm_target["kind"])
    identifier = norm_target.get("id")
    if kind == "vault":
        return _compact_task_ref("vault", None, vault_root.name, None), []
    if kind in ("person", "team"):
        assert isinstance(identifier, str)
        title = people_api.resolve_context_target_title(session.people_index(), kind, identifier) or identifier
        return _compact_task_ref(kind, identifier, title, target_rev), []
    assert isinstance(identifier, str)
    if kind == "report_template":
        version = int(norm_target["version"])
        tpl = reports_api.get_template(vault_root, identifier, version=version)
        task_ref = _compact_task_ref(kind, identifier, str(tpl["title"]), target_rev, extra={"version": version})
        # Report templates live under Settings/Templates/Reports, excluded from verifiedContext excerpts.
        return task_ref, []

    card_kind = "note" if kind == "source" else kind
    raw_rec = session.read_managed_card(card_kind, identifier)
    rec: Mapping[str, Any]
    if kind in ("project", "direction"):
        rec = projects_api.redact_card(vault_root, raw_rec)
    elif kind == "task":
        rec = planning_api.redact_task(vault_root, raw_rec)
    else:
        rec = raw_rec
    extra_ref = {"sourceKey": norm_target["sourceKey"]} if kind == "source" else None
    task_ref = _compact_task_ref(kind, identifier, str(rec.get("title") or identifier), target_rev, rec=rec, extra=extra_ref)
    excerpts = []
    rel_path = Path(str(rec["_path"])).resolve().relative_to(vault_root).as_posix()
    body_start = int(rec.get("body_start", 1))
    body_text = str(rec.get("body") or "")
    body_lines = body_text.splitlines()
    if kind == "source":
        source_key = str(norm_target["sourceKey"])
        decl_texts = set(environment_notes.declared_source_lines(body_text, body_start=body_start).get(source_key, ()))
        parsed_env = environment_notes.parse_note("environment", body_text, body_start=body_start)
        line_nums = [
            body_start + idx for idx, line_txt in enumerate(body_lines) if line_txt.strip() in decl_texts
        ] + [int(row["line"]) for row in parsed_env.sources.contexts if row.get("source") == source_key]
        if line_nums:
            item = _read_lines_excerpt(vault_root, rel_path, min(line_nums), max(line_nums), "source")
            if item is not None:
                excerpts.append(item)
    elif kind in ("note", "report_issue", "weekly_review") and body_lines:
        item = _read_lines_excerpt(vault_root, rel_path, body_start, body_start + len(body_lines) - 1, kind)
        if item is not None:
            excerpts.append(item)
    else:
        item = _excerpt_from_record(vault_root, rec, kind)
        if item is not None:
            excerpts.append(item)
    proj_id = rec.get("project")
    if kind == "task" and isinstance(proj_id, str) and proj_id:
        parent_proj = projects_api.redact_card(vault_root, session.read_managed_card("project", proj_id))
        p_item = _excerpt_from_record(vault_root, parent_proj, "project")
        if p_item is not None:
            excerpts.append(p_item)
    dir_id = rec.get("direction")
    if kind == "project" and isinstance(dir_id, str) and dir_id:
        parent_dir = projects_api.redact_card(vault_root, session.read_managed_card("direction", dir_id))
        d_item = _excerpt_from_record(vault_root, parent_dir, "direction")
        if d_item is not None:
            excerpts.append(d_item)
    return task_ref, excerpts


def _select_skills(
    vault_root: Path,
    session: context_targets.TargetResolverSession,
    parsed: Mapping[str, Any],
    target_resolution: Mapping[str, Any],
    now: str | None,
) -> tuple[str, str | None, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    gate_status, book = context_skills.load_fast_context_book_if_enabled(
        vault_root,
        session,
        audience=parsed["audience"],
        without_personalization=parsed["withoutPersonalization"],
        now=now,
    )
    if gate_status is not None or book is None:
        return gate_status or "disabled", parsed["selectionRevision"], [], [], []
    base_query: dict[str, Any] = {
        "target": parsed["target"],
        "operation": parsed["operation"],
        "audience": parsed["audience"],
        "purpose": parsed["purpose"],
        "withoutPersonalization": parsed["withoutPersonalization"],
    }
    if parsed["skipSkillIds"]:
        base_query["skipSkillIds"] = parsed["skipSkillIds"]

    if parsed["votes"] is not None:
        res = personalization_api.context_resolve(
            book, {**base_query, "revision": parsed["selectionRevision"], "votes": parsed["votes"]},
            target_resolution, include_bodies=True,
        )
        status = str(res["status"])
        sel_rev = res.get("revision") if status == "stale_revision" else (res.get("revision") or parsed["selectionRevision"])
        selected = list(res.get("selected", ()))
        if status == "ok" and selected:
            skill_ids = [str(r["skillId"]) for r in selected if isinstance(r, Mapping) and isinstance(r.get("skillId"), str)]
            if skill_ids:
                personalization_api.record_context_skill_triggers(vault_root, skill_ids, now=book.now)
        return status, sel_rev, [], selected, list(res.get("omitted", ()))

    all_candidates: list[dict[str, Any]] = []
    offset = 0
    cand_rev: str | None = None
    status = "none"
    while len(all_candidates) < personalization_api.MAX_CANDIDATES:
        q = {**base_query, "offset": offset}
        if cand_rev is not None:
            q["revision"] = cand_rev
        page = personalization_api.context_candidates(book, q, target_resolution)
        status = str(page["status"])
        if "revision" in page:
            cand_rev = page["revision"]
        if status != "ok":
            all_candidates = []
            break
        all_candidates.extend(page.get("candidates", ()))
        next_offset = page.get("nextOffset")
        if next_offset is None:
            break
        offset = int(next_offset)
    all_candidates = all_candidates[: personalization_api.MAX_CANDIDATES]
    if status == "ok" and all_candidates and cand_rev is not None and all(c.get("match") != "when" for c in all_candidates):
        resolved = personalization_api.context_resolve(
            book, {**base_query, "revision": cand_rev, "votes": {}}, target_resolution, include_bodies=True,
        )
        if resolved.get("status") == "ok":
            selected = list(resolved.get("selected", ()))
            if selected:
                skill_ids = [str(r["skillId"]) for r in selected if isinstance(r, Mapping) and isinstance(r.get("skillId"), str)]
                if skill_ids:
                    personalization_api.record_context_skill_triggers(vault_root, skill_ids, now=book.now)
            return "ok", cand_rev, all_candidates, selected, list(resolved.get("omitted", ()))
        return str(resolved.get("status", status)), cand_rev, all_candidates, [], list(resolved.get("omitted", ()))
    return status, cand_rev, all_candidates, [], []


def _collect_glossary(
    vault_root: Path,
    parsed: Mapping[str, Any],
    chain: Sequence[Mapping[str, Any]],
    now: str | None,
) -> list[dict[str, Any]]:
    if parsed["audience"] != "owner" or parsed["withoutPersonalization"]:
        return []
    resolver = personalization_api.make_vault_scope_resolver(vault_root)
    book = personalization_api.load_glossary(vault_root, now=now, scope_resolver=resolver, require_scopes=False, use_lock=False)
    if book.fatal or not book.initialized or not book.control["enabled"]:
        return []
    scopes: list[tuple[str, str | None]] = []
    for step in chain:
        if step.get("kind") in ("project", "direction") and isinstance(step.get("id"), str):
            scopes.append((str(step["kind"]), str(step["id"])))
    scopes.append(("vault", None))
    seen_ids: set[str] = set()
    entries: list[dict[str, Any]] = []
    for scope, scope_id in scopes:
        spec = personalization_api.parse_glossary_query(
            scope=scope, scope_id=scope_id, status="active", limit=GLOSSARY_SCOPE_LIMIT,
        )
        rows, _, _ = personalization_api.filter_glossary_rows(book, spec, status_key="status")
        for row in rows:
            rid = str(row["id"])
            if rid in seen_ids or row.get("brokenScope"):
                continue
            seen_ids.add(rid)
            entries.append({
                "id": rid,
                "term": row["term"],
                "aliases": list(row.get("aliases", ())),
                "definition": row.get("definition", ""),
                "outputForm": row.get("outputForm"),
                "scope": row["scope"],
                "scopeId": row.get("scopeId"),
                "dataOnly": True,
            })
    return entries


def _trim_to_budget(bundle: dict[str, Any], max_bytes: int) -> dict[str, Any]:
    if text_utils.json_utf8_bytes(bundle) <= max_bytes:
        return bundle
    bundle["budgetTruncated"] = True
    excerpts: list[dict[str, Any]] = bundle["verifiedContext"]
    while excerpts and text_utils.json_utf8_bytes(bundle) > max_bytes:
        last = excerpts[-1]
        lines = str(last["text"]).splitlines()
        if len(lines) > 1:
            lo, hi, best = 1, len(lines) - 1, 0
            orig_text, orig_end = last["text"], last["end"]
            while lo <= hi:
                mid = (lo + hi) // 2
                last["text"] = "\n".join(lines[:mid])
                last["end"] = int(last["start"]) + mid - 1
                if text_utils.json_utf8_bytes(bundle) <= max_bytes:
                    best = mid
                    lo = mid + 1
                else:
                    hi = mid - 1
            if best > 0:
                last["text"] = "\n".join(lines[:best])
                last["end"] = int(last["start"]) + best - 1
                return bundle
            last["text"], last["end"] = orig_text, orig_end
        excerpts.pop()
    if "glossary" in bundle:
        glossary_list: list[dict[str, Any]] = bundle["glossary"]
        while glossary_list and text_utils.json_utf8_bytes(bundle) > max_bytes:
            glossary_list.pop()
    if text_utils.json_utf8_bytes(bundle) > max_bytes:
        raise ValueError("max_bytes is too small for context bundle core metadata.")
    return bundle


def build_context_bundle(
    root: str | Path,
    payload: Mapping[str, Any],
    *,
    now: str | None = None,
) -> dict[str, Any]:
    """Assemble a read-only, privacy-filtered, byte-budgeted context bundle for a vault target."""
    parsed = _parse_payload(payload)
    vault_root = Path(root).expanduser().resolve()
    with storage.vault_lock(vault_root, write=False):
        session = context_targets.TargetResolverSession(vault_root)
        target_resolution = session.resolve(parsed["target"])
        chain = list(target_resolution["chain"])
        target_rev = target_resolution["revisions"][0]["revision"]
        task_ref, excerpts = _extract_target_and_context(vault_root, session, parsed["target"], target_rev)
        skills_status, sel_rev, candidates, selected, omitted = _select_skills(
            vault_root, session, parsed, target_resolution, now,
        )
        bundle: dict[str, Any] = {
            "handoffVersion": "1",
            "privacyFiltered": True,
            "target": parsed["target"],
            "taskRef": task_ref,
            "revision": target_rev,
            "chain": chain,
            "skillsStatus": skills_status,
            "selectionRevision": sel_rev,
            "candidates": candidates,
            "selected": selected,
            "omitted": omitted,
            "verifiedContext": excerpts,
            "maxBytes": parsed["maxBytes"],
            "budgetTruncated": False,
        }
        if parsed["includeGlossary"]:
            bundle["glossary"] = _collect_glossary(vault_root, parsed, chain, now)
        return _trim_to_budget(bundle, parsed["maxBytes"])

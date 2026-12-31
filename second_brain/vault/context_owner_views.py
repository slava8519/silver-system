"""Target title lookups and TOCTOU target verification digests for context owner views."""

from __future__ import annotations

import hashlib
from io import BytesIO
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..core import storage
from ..people import api as people_api
from ..personalization import api as personalization_api
from ..reports import api as reports_api
from . import context_targets

_NON_VAULT_CARD_KINDS = frozenset({
    "direction", "project", "task", "note", "source", "plan",
    "objective", "key_result", "gantt_group", "weekly_review", "report_issue", "report_series",
})


def _sha256_json(payload: object) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def snapshot_card(
    book: personalization_api.ContextBook, rec_id: str, *, kind: str = "context_binding", version: int | None = None,
) -> dict[str, Any] | None:
    """Read verified approved snapshot before falling back to inspected card fields."""
    item = book.items.get(rec_id)
    if item is None or item["kind"] != kind:
        return None
    if version is None:
        if kind in ("context_skill", "context_binding"):
            snap = personalization_api.approved_snapshot_card(book, item)
            if snap is not None:
                return snap
        if rec_id in book.cards:
            return book.cards[rec_id]
        insp = book.inspected.get(rec_id)
        return dict(insp["fields"]) if insp and isinstance(insp.get("fields"), dict) else None
    if kind in ("context_skill", "context_binding"):
        entry = next((v for v in item["versions"] if v["version"] == version), None)
        if entry is not None and not entry.get("unavailable"):
            vp = book.root / "Settings" / "Workflows" / "Context" / "Versions" / rec_id / f"{version}.md"
            raw = book.changes.get(vp, book.raw.get(vp))
            if isinstance(raw, bytes) and personalization_api.context_digest(raw) == entry["digest"]:
                try:
                    return personalization_api.parse_context_card(raw, expected_kind=kind, expected_id=rec_id, expected_version=version)
                except ValueError:
                    pass
    return None


def target_key(target: Mapping[str, Any]) -> str | None:
    """Compute canonical targetTitles dictionary key matching frontend targetKey()."""
    kind = target.get("kind")
    if not isinstance(kind, str) or kind == "vault":
        return None
    identifier = target.get("id")
    if not isinstance(identifier, str) or not identifier:
        return None
    if kind == "source":
        source_key = target.get("sourceKey")
        return f"source:{identifier}:{source_key}" if isinstance(source_key, str) and source_key else None
    if kind == "report_template":
        version = target.get("version")
        return f"report_template:{identifier}:{version}" if type(version) is int and version >= 1 else None
    return f"{kind}:{identifier}"


def _resolve_report_template_title(
    session: context_targets.TargetResolverSession, identifier: str, version: int,
) -> str | None:
    idx = session.index()
    if identifier in idx.non_template:
        return None
    expected_path = reports_api.template_path(session.root, identifier, version)
    entries = idx.templates.get(identifier, ())
    if any(claimed_ver == version and path != expected_path for path, claimed_ver in entries):
        return None
    if any(path == expected_path and claimed_ver == version for path, claimed_ver in entries):
        pending = session.pending()
        header = (
            storage.read_header_from(BytesIO(storage.read_version(expected_path, pending)))
            if expected_path in pending
            else storage.read_header(expected_path)
        )
        rec, _ = storage.parse_record(expected_path, header, kinds=("report_template",), optional_scalars=reports_api.TEMPLATE_FIELDS)
        if rec["id"] == identifier and str(rec.get("version", "")) == str(version):
            title = rec.get("title")
            return str(title) if isinstance(title, str) and title.strip() else None
        return None
    if version == 1 and identifier in reports_api.BUILTIN_TEMPLATES and expected_path not in session.pending() and not expected_path.is_file():
        templates = reports_api.BUILTIN_TEMPLATES_EN if storage.vault_language(session.root) == "en" else reports_api.BUILTIN_TEMPLATES
        return str(templates[identifier]["title"])
    return None


def _resolve_single_target_title(session: context_targets.TargetResolverSession, target: Mapping[str, Any]) -> str | None:
    kind, identifier = target.get("kind"), target.get("id")
    if not isinstance(kind, str) or kind == "vault" or not isinstance(identifier, str) or not identifier.strip():
        return None
    try:
        if kind in ("person", "team"):
            idx = session.index()
            if identifier in idx.non_template or identifier in idx.templates:
                return None
            return people_api.resolve_context_target_title(session.people_index(), kind, identifier)
        if kind == "report_template":
            version = target.get("version")
            return _resolve_report_template_title(session, identifier, version) if type(version) is int and version >= 1 else None
        if kind in _NON_VAULT_CARD_KINDS:
            rec = session.read_managed_card("note" if kind == "source" else kind, identifier)
            title = rec.get("title")
            return title if isinstance(title, str) and title.strip() else None
    except (context_targets.ContextScopeError, ValueError, OSError, KeyError, storage.UnmanagedMarkdown, storage.UnsupportedSchema):
        return None
    return None


def resolve_target_titles(session: context_targets.TargetResolverSession, targets: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Safely resolve human-readable titles for targets across all 16 kinds without raising."""
    titles: dict[str, str] = {}
    seen: set[str] = set()
    for target in targets:
        if not isinstance(target, Mapping):
            continue
        key = target_key(target)
        if key is None or key in seen:
            continue
        seen.add(key)
        title = _resolve_single_target_title(session, target)
        if isinstance(title, str) and title.strip():
            titles[key] = title
    return titles


def _collect_mapping_targets(obj: object, out: list[Mapping[str, Any]]) -> None:
    if isinstance(obj, Mapping):
        for key in ("target", "scope"):
            val = obj.get(key)
            if isinstance(val, Mapping):
                out.append(val)


def _collect_rows_targets(rows: object, out: list[Mapping[str, Any]]) -> None:
    if isinstance(rows, Sequence) and not isinstance(rows, (str, bytes)):
        for row in rows:
            _collect_mapping_targets(row, out)


def view_target_titles(session: context_targets.TargetResolverSession, view_data: Mapping[str, Any]) -> dict[str, str]:
    """Collect and resolve targetTitles for context_owner_view output."""
    targets: list[Mapping[str, Any]] = [s for s in (view_data.get("chain") or ()) if isinstance(s, Mapping)]
    _collect_rows_targets(view_data.get("items"), targets)
    return resolve_target_titles(session, targets)


def detail_target_titles(session: context_targets.TargetResolverSession, detail_data: Mapping[str, Any]) -> dict[str, str]:
    """Collect and resolve targetTitles for context_owner_detail output."""
    targets: list[Mapping[str, Any]] = []
    fields = detail_data.get("fields")
    if isinstance(fields, Mapping):
        _collect_mapping_targets(fields, targets)
        if isinstance(fields.get("change"), Mapping):
            _collect_mapping_targets(fields["change"].get("binding"), targets)
    return resolve_target_titles(session, targets)


def preview_target_titles(
    session: context_targets.TargetResolverSession, payload: Mapping[str, Any], preview_data: Mapping[str, Any],
) -> dict[str, str]:
    """Collect and resolve targetTitles for context_owner_preview output."""
    targets: list[Mapping[str, Any]] = []
    _collect_mapping_targets(payload, targets)
    _collect_mapping_targets(payload.get("binding"), targets)
    if isinstance(payload.get("change"), Mapping):
        _collect_mapping_targets(payload["change"].get("binding"), targets)
    if isinstance(payload.get("items"), Sequence) and not isinstance(payload.get("items"), (str, bytes)):
        for entry in payload["items"]:
            if isinstance(entry, Mapping):
                _collect_mapping_targets(entry.get("binding"), targets)
    before = preview_data.get("before")
    if isinstance(before, Mapping):
        _collect_mapping_targets(before.get("record"), targets)
        _collect_rows_targets(before.get("bindings"), targets)
        _collect_rows_targets(before.get("broaderRules"), targets)
        fp = before.get("forgetPlan")
        if isinstance(fp, Mapping):
            if isinstance(fp.get("summaries"), Mapping):
                _collect_rows_targets(list(fp["summaries"].values()), targets)
            _collect_rows_targets(fp.get("anonymizedSnapshots"), targets)
    cmp_block = preview_data.get("comparison")
    if isinstance(cmp_block, Mapping):
        _collect_mapping_targets(cmp_block.get("beforeBinding"), targets)
        _collect_mapping_targets(cmp_block.get("afterBinding"), targets)
    if isinstance(preview_data.get("after"), Mapping):
        _collect_rows_targets(preview_data["after"].get("records"), targets)
    _collect_rows_targets(preview_data.get("affected"), targets)
    _collect_mapping_targets(preview_data.get("firstApprovalExample"), targets)
    return resolve_target_titles(session, targets)


def proposals_target_titles(session: context_targets.TargetResolverSession, proposals_data: Mapping[str, Any]) -> dict[str, str]:
    """Collect and resolve targetTitles for context_owner_proposals output."""
    targets: list[Mapping[str, Any]] = []
    _collect_rows_targets(proposals_data.get("items"), targets)
    return resolve_target_titles(session, targets)


def resolve_target(session: context_targets.TargetResolverSession, target: object) -> dict[str, Any]:
    """Resolve target chain via session, normalizing ContextScopeError message to code."""
    try:
        return session.resolve(target)
    except context_targets.ContextScopeError as exc:
        raise context_targets.ContextScopeError(exc.code, code=exc.code) from exc


def target_verification_digest(session: context_targets.TargetResolverSession, target: object, *, allow_broken: bool = False) -> str:
    """Compute TOCTOU-safe verification digest including structural scopeFingerprint and chain revisions."""
    try:
        res = resolve_target(session, target)
    except context_targets.ContextScopeError:
        if allow_broken:
            return "broken"
        raise
    return _sha256_json(["context-target-verify-v1", res["scopeFingerprint"], res["revisions"]])


def skill_targets_verification_digest(
    session: context_targets.TargetResolverSession, book: personalization_api.ContextBook, skill_id: str,
) -> str:
    """Compute TOCTOU-safe verification digest across all non-revoked bindings referencing skill_id."""
    entries: list[list[str]] = []
    for bid in sorted(book.items):
        b_item = book.items[bid]
        if b_item["kind"] != "context_binding" or b_item["status"] == "revoked":
            continue
        b_card = snapshot_card(book, bid)
        if b_card is None or b_card.get("skillId") != skill_id or "target" not in b_card:
            continue
        entries.append([bid, target_verification_digest(session, b_card["target"], allow_broken=True)])
    return _sha256_json(["context-skill-targets-v1", entries])


def _record_target_fp(
    session: context_targets.TargetResolverSession, book: personalization_api.ContextBook, rec_id: object,
    *, allow_broken: bool = False, version: int | None = None, skill_allowed: bool = True,
) -> str | None:
    if not isinstance(rec_id, str) or rec_id not in book.items:
        return None
    kind = book.items[rec_id]["kind"]
    if kind == "context_skill":
        return skill_targets_verification_digest(session, book, rec_id) if skill_allowed else None
    if kind == "context_binding":
        card = snapshot_card(book, rec_id, version=version)
        if card is not None and "target" in card:
            return target_verification_digest(session, card["target"], allow_broken=allow_broken)
    return None


def resolve_action_scopes(
    session: context_targets.TargetResolverSession, book: personalization_api.ContextBook, payload: Mapping[str, Any], *, need_target_fp: bool,
) -> tuple[str | None, str | None]:
    """Return (scope_fingerprint_for_action, verified_target_fp_for_token_or_apply)."""
    action = payload["action"]
    if action in ("save_binding", "save_pair"):
        raw_change = payload.get("change")
        change: Mapping[str, Any] = raw_change if isinstance(raw_change, Mapping) else payload
        raw_binding = change.get("binding")
        bd: Mapping[str, Any] = raw_binding if isinstance(raw_binding, Mapping) else (change if action == "save_binding" else {})
        if "target" not in bd:
            raise ValueError("invalid_fields")
        return str(resolve_target(session, bd["target"])["scopeFingerprint"]), target_verification_digest(session, bd["target"])
    if action == "save_skill" and need_target_fp:
        raw_change = payload.get("change")
        sk = (raw_change if isinstance(raw_change, Mapping) else payload).get("skill")
        if isinstance(sk, Mapping) and isinstance(sk.get("id"), str):
            return None, skill_targets_verification_digest(session, book, sk["id"])
        return None, None
    if action == "restore" and need_target_fp:
        ver = payload.get("version")
        return None, _record_target_fp(session, book, payload.get("id"), allow_broken=True, version=(ver if type(ver) is int and ver >= 1 else None))
    if action == "reconcile":
        mode, rec_id = payload.get("mode"), payload.get("id")
        if mode == "confirm_scope" and isinstance(rec_id, str) and (book.items.get(rec_id) or {}).get("kind") == "context_binding":
            card = snapshot_card(book, rec_id)
            if card is not None and "target" in card:
                return str(resolve_target(session, card["target"])["scopeFingerprint"]), target_verification_digest(session, card["target"])
        elif need_target_fp and mode in ("accept_edit", "return_approved"):
            return None, _record_target_fp(session, book, rec_id, allow_broken=True)
        return None, None
    if action == "accept":
        pid, edited = payload.get("id"), payload.get("change")
        p_item = book.items.get(pid) if isinstance(pid, str) else None
        if p_item and p_item["kind"] == "context_proposal" and book.status(p_item) == "proposed":
            p_card = book.cards.get(str(pid))
            raw_ed = edited if edited is not None else (p_card.get("change") if p_card else None)
            if isinstance(raw_ed, Mapping):
                sub = raw_ed.get("action")
                if sub in ("save_binding", "save_pair"):
                    bd_raw = raw_ed.get("binding")
                    if not isinstance(bd_raw, Mapping) or "target" not in bd_raw:
                        raise ValueError("invalid_fields")
                    return str(resolve_target(session, bd_raw["target"])["scopeFingerprint"]), target_verification_digest(session, bd_raw["target"])
                if sub == "save_skill" and need_target_fp and isinstance(raw_ed.get("skill"), Mapping) and isinstance(raw_ed["skill"].get("id"), str):
                    return None, skill_targets_verification_digest(session, book, raw_ed["skill"]["id"])
        return None, None
    if action == "save_pack":
        items = payload.get("items")
        if (
            not isinstance(items, Sequence)
            or isinstance(items, (str, bytes))
            or not (1 <= len(items) <= personalization_api.MAX_PACK_ITEMS)
        ):
            raise ValueError("invalid_fields")
        fps: list[str] = []
        first_scope_fp: str | None = None
        for entry in items:
            if not isinstance(entry, Mapping):
                raise ValueError("invalid_fields")
            raw_bd = entry.get("binding")
            if not isinstance(raw_bd, Mapping) or "target" not in raw_bd:
                raise ValueError("invalid_fields")
            res = resolve_target(session, raw_bd["target"])
            if first_scope_fp is None:
                first_scope_fp = str(res["scopeFingerprint"])
            fps.append(target_verification_digest(session, raw_bd["target"]))
        verified_fp = fps[0] if len(set(fps)) == 1 else _sha256_json(["context-pack-targets-v1", fps])
        return first_scope_fp, verified_fp
    if need_target_fp and action in ("fork", "pause", "resume", "revoke"):
        return None, _record_target_fp(session, book, payload.get("id"), allow_broken=(action == "revoke"), skill_allowed=(action != "fork"))
    return None, None


def _pack_target_from_args(
    *,
    target_kind: str,
    target_id: str | None = None,
    source_key: str | None = None,
    template_version: int | None = None,
) -> dict[str, Any]:
    raw: dict[str, Any] = {"kind": target_kind}
    if target_id is not None:
        raw["id"] = target_id.strip() if isinstance(target_id, str) else target_id
    if source_key is not None:
        raw["sourceKey"] = source_key.strip() if isinstance(source_key, str) else source_key
    if template_version is not None:
        raw["version"] = template_version
    return personalization_api.validate_target_shape(raw)


def _pack_target_titles(directions: Sequence[Mapping[str, Any]], projects: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    titles: dict[str, str] = {}
    for kind, rows in (("direction", directions), ("project", projects)):
        for row in rows:
            key = target_key({"kind": kind, "id": row.get("id")})
            title = row.get("title")
            if key is not None and isinstance(title, str):
                titles[key] = title
    return titles


def _prepare_pack_request(
    vault_root: Path,
    selected: Sequence[Mapping[str, Any]],
    *,
    target_kind: str,
    target_id: str | None,
    source_key: str | None,
    template_version: int | None,
    coverage: str,
    now: str | None,
) -> tuple[
    dict[str, Any] | None,
    dict[str, Any] | None,
    list[dict[str, Any]] | None,
    context_targets.TargetResolverSession | None,
    personalization_api.ContextBook | None,
]:
    try:
        target = _pack_target_from_args(
            target_kind=target_kind, target_id=target_id, source_key=source_key, template_version=template_version,
        )
        changes = personalization_api.build_starter_pack_changes(selected, target=target, coverage=coverage)
    except ValueError as exc:
        if str(exc) == "invalid_scope":
            return {"status": "invalid_scope"}, None, None, None, None
        raise
    ctrl = personalization_api.read_context_control_status(vault_root, use_lock=False)
    if ctrl.get("status") in ("damaged", "incompatible"):
        raise ValueError(str(ctrl["status"]))
    if not ctrl.get("enabled", False) or not ctrl.get("proposals", False):
        return {"status": "disabled"}, None, None, None, None
    session = context_targets.TargetResolverSession(vault_root)
    try:
        resolve_target(session, target)
    except context_targets.ContextScopeError:
        return {"status": "invalid_scope"}, None, None, None, None
    book = personalization_api.load_context_book(
        vault_root, now=now, scope_checker=session.scope_checker(), require_scopes=True, use_lock=False,
    )
    return None, target, changes, session, book


def context_starter_packs(root: str | Path, *, language: str | None = None) -> dict[str, Any]:
    """Return starter packs catalog with current vault targets and context control state."""
    vault_root = Path(root).expanduser().resolve()
    with storage.vault_lock(vault_root, write=False):
        lang = language if language is not None else storage.vault_language(vault_root)
        if lang not in personalization_api.STARTER_PACK_LANGUAGES:
            raise ValueError("invalid_fields")
        ctrl = personalization_api.read_context_control_status(vault_root, use_lock=False)
        status = ctrl.get("status")
        if status in ("damaged", "incompatible"):
            raise ValueError(str(status))
        session = context_targets.TargetResolverSession(vault_root)
        book = personalization_api.load_context_book(
            vault_root, scope_checker=session.scope_checker(), require_scopes=False, use_lock=False,
        )
        if book.fatal:
            raise ValueError("damaged")
        directions, projects = personalization_api.list_vault_scopes(vault_root)
        catalog = personalization_api.starter_packs_catalog(language=lang)
        return {
            **catalog,
            "enabled": bool(book.control["enabled"]),
            "proposals": bool(book.control["proposals"]),
            "revision": book.revision(),
            "maxOpenProposals": personalization_api.MAX_OPEN_PROPOSALS,
            "directions": directions,
            "projects": projects,
            "targetTitles": _pack_target_titles(directions, projects),
        }


def context_packs_preview(
    root: str | Path,
    *,
    target_kind: str,
    target_id: str | None = None,
    source_key: str | None = None,
    template_version: int | None = None,
    coverage: str = "subtree",
    pack_id: str | None = None,
    skill_ids: Sequence[str] | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """Preview starter pack bindings and proposal queue capacity without writing files."""
    selected = personalization_api.get_starter_pack_skills(pack_id=pack_id, skill_ids=skill_ids)
    vault_root = Path(root).expanduser().resolve()
    with storage.vault_lock(vault_root, write=False):
        early, target, changes, session, book = _prepare_pack_request(
            vault_root,
            selected,
            target_kind=target_kind,
            target_id=target_id,
            source_key=source_key,
            template_version=template_version,
            coverage=coverage,
            now=now,
        )
        if early is not None:
            return early
        assert target is not None and changes is not None and session is not None and book is not None
        plan = personalization_api.plan_pack_proposals(book, changes, scope_resolver=session.scope_checker())
        if plan.get("status") != "preview":
            return plan
        bindings: list[dict[str, Any]] = []
        skills_out: list[dict[str, Any]] = []
        for sk, p_row in zip(selected, plan["items"]):
            bd = p_row["change"]["binding"]
            already = bool(p_row["alreadyProposed"])
            skills_out.append({
                "id": sk["id"],
                "packId": sk["packId"],
                "title": sk["title"],
                "group": sk["group"],
                "operations": sk["operations"],
                "condition": sk["condition"],
                "bodyBytes": sk["bodyBytes"],
                "alreadyProposed": already,
            })
            bindings.append({"skillId": sk["id"], "title": sk["title"], **bd, "alreadyProposed": already})
        return {
            "status": "preview",
            "target": target,
            "coverage": coverage,
            "skills": skills_out,
            "bindings": bindings,
            "needed": plan["needed"],
            "requestedCount": len(selected),
            "openProposals": plan["openProposals"],
            "maxOpenProposals": plan["maxOpenProposals"],
            "fitsQueue": plan["fitsQueue"],
            "webUiHint": personalization_api.CONTEXT_WEB_SECTION_HASH,
        }


def context_packs_propose(
    root: str | Path,
    *,
    target_kind: str,
    target_id: str | None = None,
    source_key: str | None = None,
    template_version: int | None = None,
    coverage: str = "subtree",
    pack_id: str | None = None,
    skill_ids: Sequence[str] | None = None,
    channel: str = "cli",
    now: str | None = None,
) -> dict[str, Any]:
    """Atomically propose starter pack skills into Proposals/ (fails with queue_full before writing any file)."""
    selected = personalization_api.get_starter_pack_skills(pack_id=pack_id, skill_ids=skill_ids)
    vault_root = Path(root).expanduser().resolve()
    with storage.write_lock(vault_root):
        early, target, changes, session, book = _prepare_pack_request(
            vault_root,
            selected,
            target_kind=target_kind,
            target_id=target_id,
            source_key=source_key,
            template_version=template_version,
            coverage=coverage,
            now=now,
        )
        if early is not None:
            return early
        assert target is not None and changes is not None and session is not None and book is not None
        res = personalization_api.propose_pack_changes(
            book, changes, scope_resolver=session.scope_checker(), channel=channel,
        )
        if res.get("status") != "proposed":
            return res
        book.publish()
        proposed_rows = [
            {
                "skillId": sk["id"],
                "title": sk["title"],
                "proposalId": prop["proposalId"],
                "requestId": prop["requestId"],
                "revision": prop["revision"],
            }
            for sk, prop in zip(selected, res["items"])
        ]
        return {
            "status": "proposed",
            "target": target,
            "coverage": coverage,
            "proposed": proposed_rows,
            "createdCount": res["createdCount"],
            "openProposals": res["openProposals"],
            "maxOpenProposals": res["maxOpenProposals"],
            "webUiHint": personalization_api.CONTEXT_WEB_SECTION_HASH,
        }

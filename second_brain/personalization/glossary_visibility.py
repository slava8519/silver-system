"""Visibility, settings, stale TTL, active-collision, filtering, and sorting helpers for Glossary v2."""
from __future__ import annotations

from datetime import timedelta
from typing import Any, Callable, Dict, Mapping, Optional, Sequence, Tuple

from .glossary_cards import norm_term
from .glossary_model import (
    DEFAULT_ALLOW_AGENT_REJECT_PROPOSED,
    DEFAULT_AUTO_ARCHIVE_EXPIRED,
    DEFAULT_INBOX_MIN_SOURCES,
    DEFAULT_PROPOSED_TTL_DAYS,
    GLOSSARY_ORIGINS,
    GLOSSARY_VISIBILITIES,
    parse_strict_utc,
)

ScopeResolver = Callable[[Mapping[str, Any]], Mapping[str, Any]]
ActiveCollisionIndex = Dict[Tuple[str, Optional[str]], Dict[str, Dict[str, Any]]]


def glossary_settings(control: Mapping[str, Any]) -> dict[str, Any]:
    """Read effective glossary settings with backward-compatible defaults."""
    return {
        "inboxMinSources": int(control.get("inboxMinSources", DEFAULT_INBOX_MIN_SOURCES)),
        "proposedTtlDays": int(control.get("proposedTtlDays", DEFAULT_PROPOSED_TTL_DAYS)),
        "autoArchiveExpired": bool(control.get("autoArchiveExpired", DEFAULT_AUTO_ARCHIVE_EXPIRED)),
        "allowAgentRejectProposed": bool(
            control.get("allowAgentRejectProposed", DEFAULT_ALLOW_AGENT_REJECT_PROPOSED)
        ),
    }


def unique_source_count(sources: Any) -> int:
    """Count unique non-empty trimmed source strings."""
    if not isinstance(sources, (list, tuple)):
        return 0
    return len({s.strip() for s in sources if isinstance(s, str) and s.strip()})


def effective_origin(item: Mapping[str, Any], card: Mapping[str, Any]) -> str:
    """Resolve effective origin, treating legacy Q-TRM-* and migrated proposed entries as legacy_migration."""
    raw_origin = str(item.get("origin") or "agent_proposal")
    if item.get("status") == "proposed" and raw_origin == "owner_entry":
        if str(card.get("question") or "").startswith("Q-TRM-"):
            return "legacy_migration"
        events = item.get("events")
        if isinstance(events, (list, tuple)) and any(
            isinstance(ev, Mapping) and ev.get("via") == "migration" for ev in events
        ):
            return "legacy_migration"
    return raw_origin


def effective_last_seen_at(item: Mapping[str, Any]) -> str:
    """Return lastSeenAt with backward-compatible fallback updatedAt -> createdAt."""
    for key in ("lastSeenAt", "updatedAt", "createdAt"):
        val = item.get(key)
        if isinstance(val, str) and val:
            return val
    return ""


def compute_visibility(
    item: Mapping[str, Any],
    card: Mapping[str, Any],
    settings: Mapping[str, Any],
) -> str | None:
    """Compute effective visibility ('inbox' | 'backlog') for a proposed item."""
    if item.get("status") != "proposed":
        vis = item.get("visibility")
        return str(vis) if vis in GLOSSARY_VISIBILITIES else None
    if item.get("visibilityManual") is True and item.get("visibility") == "backlog":
        return "backlog"
    eff_orig = effective_origin(item, card)
    if eff_orig == "owner_direct" or (item.get("origin") == "owner_entry" and eff_orig != "legacy_migration"):
        return "inbox"
    min_src = int(settings.get("inboxMinSources", DEFAULT_INBOX_MIN_SOURCES))
    return "inbox" if unique_source_count(card.get("sources")) >= min_src else "backlog"


def compute_stale(
    status: str,
    last_seen_at: str,
    now_str: str,
    settings: Mapping[str, Any],
) -> bool:
    """Return True if a proposed item exceeds proposedTtlDays relative to now_str."""
    ttl_days = int(settings.get("proposedTtlDays", DEFAULT_PROPOSED_TTL_DAYS))
    if status != "proposed" or ttl_days <= 0 or not last_seen_at or not now_str:
        return False
    try:
        now_dt = parse_strict_utc(now_str)
        last_dt = parse_strict_utc(last_seen_at)
    except ValueError:
        return False
    return (now_dt - last_dt) > timedelta(days=ttl_days)


def is_older_than_days(last_seen_at: str, now_str: str, days: int) -> bool:
    """Return True if now_str - last_seen_at > timedelta(days=days)."""
    if not last_seen_at or not now_str:
        return False
    try:
        now_dt = parse_strict_utc(now_str)
        last_dt = parse_strict_utc(last_seen_at)
    except ValueError:
        return False
    return (now_dt - last_dt) > timedelta(days=days)


def build_active_collision_index(
    items: Mapping[str, Mapping[str, Any]],
    cards: Mapping[str, Mapping[str, Any]],
    review_ids: set[str] | frozenset[str],
) -> ActiveCollisionIndex:
    """Build (scope, scopeId) -> norm_key -> active term info lookup table."""
    index: ActiveCollisionIndex = {}
    for rid in sorted(items):
        if rid in review_ids:
            continue
        item = items[rid]
        if item.get("status") != "active":
            continue
        card = cards.get(rid)
        if card is None:
            continue
        sk = (str(card["scope"]), card.get("scopeId"))
        bucket = index.setdefault(sk, {})
        t_norm = norm_term(str(card["term"]))
        if t_norm:
            bucket[t_norm] = {
                "id": rid,
                "term": str(card["term"]),
                "matchKind": "term",
                "scope": str(card["scope"]),
                "scopeId": card.get("scopeId"),
            }
        for alias in card.get("aliases") or ():
            a_norm = norm_term(str(alias))
            if a_norm and a_norm not in bucket:
                bucket[a_norm] = {
                    "id": rid,
                    "term": str(card["term"]),
                    "matchKind": "alias",
                    "scope": str(card["scope"]),
                    "scopeId": card.get("scopeId"),
                }
    return index


def resolve_parent_direction(
    scope_resolver: ScopeResolver | None,
    project_id: str,
    cache: dict[str, str | None],
) -> str | None:
    """Lazily resolve a project's parent directionId using scope_resolver."""
    if project_id in cache:
        return cache[project_id]
    dir_id: str | None = None
    if scope_resolver is not None:
        try:
            raw = scope_resolver({"mode": "scope", "scope": "project", "scopeId": project_id}).get("directionId")
            dir_id = str(raw) if isinstance(raw, str) and raw else None
        except ValueError:
            dir_id = None
    cache[project_id] = dir_id
    return dir_id


def find_active_collision(
    active_index: ActiveCollisionIndex,
    scope: str,
    scope_id: str | None,
    term: str,
    aliases: Sequence[str],
    *,
    scope_resolver: ScopeResolver | None = None,
    dir_cache: dict[str, str | None] | None = None,
    exclude_id: str | None = None,
) -> dict[str, Any] | None:
    """Return active term/alias collision in the same or parent scope (project -> direction -> vault)."""
    chain: list[tuple[str, str | None]] = []
    if scope == "project" and isinstance(scope_id, str) and scope_id:
        chain.append(("project", scope_id))
        cache = dir_cache if dir_cache is not None else {}
        parent_dir = resolve_parent_direction(scope_resolver, scope_id, cache)
        if parent_dir is not None:
            chain.append(("direction", parent_dir))
        chain.append(("vault", None))
    elif scope == "direction" and isinstance(scope_id, str) and scope_id:
        chain.append(("direction", scope_id))
        chain.append(("vault", None))
    else:
        chain.append(("vault", None))

    keys: list[str] = []
    if t_norm := norm_term(term):
        keys.append(t_norm)
    for alias in aliases:
        if (a_norm := norm_term(str(alias))) and a_norm not in keys:
            keys.append(a_norm)

    for sk in chain:
        bucket = active_index.get(sk)
        if not bucket:
            continue
        for key in keys:
            hit = bucket.get(key)
            if hit is not None and hit["id"] != exclude_id:
                return dict(hit)
    return None


def enrich_item_metadata(
    item: Mapping[str, Any],
    card: Mapping[str, Any],
    *,
    now_str: str,
    settings: Mapping[str, Any],
    active_index: ActiveCollisionIndex,
    scope_resolver: ScopeResolver | None = None,
    dir_cache: dict[str, str | None] | None = None,
    exclude_id: str | None = None,
) -> dict[str, Any]:
    """Compute Stage 1-2 derived fields for a glossary item or queue proposal view."""
    eff_orig = effective_origin(item, card)
    src_count = unique_source_count(card.get("sources"))
    last_seen = effective_last_seen_at(item)
    vis = compute_visibility(item, card, settings)
    st = str(item.get("status") or "proposed")
    stale = compute_stale(st, last_seen, now_str, settings)
    collision = (
        find_active_collision(
            active_index,
            str(card.get("scope") or "vault"),
            card.get("scopeId"),
            str(card.get("term") or ""),
            list(card.get("aliases") or ()),
            scope_resolver=scope_resolver,
            dir_cache=dir_cache,
            exclude_id=exclude_id,
        )
        if st == "proposed"
        else None
    )
    return {
        "visibility": vis,
        "sourceCount": src_count,
        "lastSeenAt": last_seen,
        "stale": stale,
        "activeCollision": collision,
        "effectiveOrigin": eff_orig,
        "archiveReason": item.get("archiveReason"),
        "mergedIntoId": item.get("mergedIntoId"),
    }


def compute_proposal_counts(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Aggregate proposal filter counts across all proposed items."""
    inbox = backlog = stale = collisions = legacy = 0
    for row in rows:
        if row.get("visibility") == "inbox":
            inbox += 1
        elif row.get("visibility") == "backlog":
            backlog += 1
        if row.get("stale"):
            stale += 1
        if row.get("activeCollision") is not None:
            collisions += 1
        if row.get("effectiveOrigin") == "legacy_migration":
            legacy += 1
    return {
        "inbox": inbox,
        "backlog": backlog,
        "stale": stale,
        "collisions": collisions,
        "legacyMigration": legacy,
        "all": len(rows),
    }


def sort_proposed_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sort proposed rows: activeCollision first, sourceCount desc, lastSeenAt desc, (norm_term, id) asc."""
    rows.sort(key=lambda r: (norm_term(str(r.get("term") or "")), str(r.get("id") or "")))
    rows.sort(key=lambda r: str(r.get("lastSeenAt") or ""), reverse=True)
    rows.sort(
        key=lambda r: (
            0 if r.get("activeCollision") is not None else 1,
            -int(r.get("sourceCount", 0)),
        )
    )
    return rows


def matches_extended_filters(
    row: Mapping[str, Any],
    *,
    now_str: str,
    visibility: str = "all",
    min_sources: int | None = None,
    max_sources: int | None = None,
    older_than_days: int | None = None,
    stale_only: bool = False,
    has_active_collision: bool = False,
    origin: str | None = None,
) -> bool:
    """Evaluate extended Stage 1-2 filter predicates against an enriched item view."""
    if visibility != "all" and row.get("visibility") != visibility:
        return False
    src_count = int(row.get("sourceCount", 0))
    if min_sources is not None and src_count < min_sources:
        return False
    if max_sources is not None and src_count > max_sources:
        return False
    if older_than_days is not None and not is_older_than_days(str(row.get("lastSeenAt") or ""), now_str, older_than_days):
        return False
    if stale_only and not row.get("stale"):
        return False
    if has_active_collision and row.get("activeCollision") is None:
        return False
    if origin is not None and origin != "all" and row.get("effectiveOrigin") != origin:
        return False
    return True


def validate_filter_origin(raw: Any) -> str | None:
    """Validate optional origin filter ('all' or one of GLOSSARY_ORIGINS)."""
    if raw is None:
        return None
    if not isinstance(raw, str) or raw not in (*GLOSSARY_ORIGINS, "all"):
        raise ValueError("invalid_fields")
    return raw


def validate_filter_visibility(raw: Any) -> str:
    """Validate optional visibility filter ('inbox' | 'backlog' | 'all'), defaulting to 'all'."""
    if raw is None:
        return "all"
    if not isinstance(raw, str) or raw not in (*GLOSSARY_VISIBILITIES, "all"):
        raise ValueError("invalid_fields")
    return raw

"""Local owner controls for schedule policy, situational context skills, and glossary."""

from __future__ import annotations

from collections.abc import Mapping
import hmac
from pathlib import Path
import secrets
from threading import Lock
from time import monotonic
from typing import Any

from . import context_skills_web, glossary_web
from .context_skills_web import (
    SHARED_ERROR_STATUS as SHARED_ERROR_STATUS,
    format_error_payload as format_error_payload,
    parse_apply_envelope as parse_apply_envelope,
    parse_preview_envelope as parse_preview_envelope,
    token_digest as token_digest,
)


class PendingTokenStore:
    """Thread-safe domain-isolated store for short-lived one-time preview tokens."""

    def __init__(self, *, ttl_seconds: float = 300.0, max_entries: int = 128) -> None:
        self._lock = Lock()
        self._ttl = ttl_seconds
        self._max_entries = max_entries
        self._buckets: dict[str, dict[str, tuple[float, bytes, Any]]] = {}

    def issue(self, domain: str, digest: bytes, meta: Any = None) -> str:
        """Issue a fresh one-time token bound to domain and digest with TTL and bounded LRU/FIFO cap."""
        token = secrets.token_urlsafe(32)
        with self._lock:
            now = monotonic()
            bucket = {k: v for k, v in self._buckets.get(domain, {}).items() if v[0] > now}
            if len(bucket) >= self._max_entries:
                del bucket[next(iter(bucket))]
            bucket[token] = (now + self._ttl, digest, meta)
            self._buckets[domain] = bucket
        return token

    def consume(self, domain: str, token: str, digest: bytes) -> Any:
        """Verify domain, TTL, and constant-time HMAC digest, consuming the token once on success."""
        with self._lock:
            bucket = self._buckets.get(domain)
            if not bucket or token not in bucket:
                raise ValueError("review_required")
            expires, expected_digest, meta = bucket[token]
            if expires <= monotonic():
                bucket.pop(token, None)
                raise ValueError("review_required")
            if not hmac.compare_digest(expected_digest, digest):
                raise ValueError("review_required")
            bucket.pop(token, None)
        return meta

    def clear(self, domain: str | None = None) -> None:
        """Clear pending tokens for one domain or all domains."""
        with self._lock:
            if domain is None:
                self._buckets.clear()
            elif domain in self._buckets:
                self._buckets[domain].clear()


class OwnerPanel:
    """Keep short-lived one-time preview token stores in memory per server instance."""

    def __init__(self) -> None:
        self.pending = PendingTokenStore()

    def issue_context_token(
        self,
        digest: bytes,
        reserved_ids: Mapping[str, str],
        target_fp: str | None,
    ) -> str:
        return self.pending.issue("context", digest, (dict(reserved_ids), target_fp))

    def consume_context_token(self, token: str, digest: bytes) -> tuple[dict[str, str], str | None]:
        reserved_ids, target_fp = self.pending.consume("context", token, digest)
        return dict(reserved_ids), target_fp

    def clear_context_tokens(self) -> None:
        self.pending.clear("context")

    def issue_glossary_token(self, digest: bytes) -> str:
        return self.pending.issue("glossary", digest)

    def consume_glossary_token(self, token: str, digest: bytes) -> None:
        self.pending.consume("glossary", token, digest)

    def clear_glossary_tokens(self) -> None:
        self.pending.clear("glossary")

    def request(
        self, root: Path, endpoint: str, data: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        if endpoint.startswith("context/"):
            return context_skills_web.handle_context_request(self, root, endpoint.removeprefix("context/"), data)
        if endpoint.startswith("glossary/"):
            return glossary_web.handle_glossary_request(self, root, endpoint.removeprefix("glossary/"), data)
        if endpoint != "schedule":
            return 400, {"error": "invalid_fields"}
        try:
            return 200, self._schedule_endpoint(root, data)
        except ValueError as exc:
            code = str(exc)
            if code not in {
                "invalid_fields", "stale_revision", "conflict", "damaged",
                "invalid_schema_version", "invalid_type", "invalid_policy_version", "invalid_egress_mode",
                "invalid_allow_general_inbox", "invalid_timezone", "invalid_zone", "invalid_tagged_sources",
                "invalid_recipients", "invalid_jobs", "invalid_schedule_policy",
            }:
                code = "invalid_fields"
            return (409 if code in {"stale_revision", "conflict"} else 400), {"error": code}

    def _schedule_endpoint(self, root: Path, data: dict[str, Any]) -> dict[str, Any]:
        from ...personalization import api

        if not data or data == {"action": "read"}:
            return api.read_schedule_policy(root, strict=False)
        payload = dict(data)
        action = payload.pop("action", None)
        if action not in (None, "write"):
            raise ValueError("invalid_fields")
        expected_rev = payload.pop("expectedRevision", None) if "expectedRevision" in payload else None
        if expected_rev is not None and not isinstance(expected_rev, str):
            raise ValueError("invalid_fields")
        if "policy" in payload:
            if set(payload) != {"policy"} or not isinstance(payload["policy"], dict):
                raise ValueError("invalid_fields")
            policy_data = payload["policy"]
        else:
            policy_data = payload
        if not policy_data:
            raise ValueError("invalid_fields")
        current = api.read_schedule_policy(root, strict=False)
        if current.get("exists") and expected_rev is None:
            raise ValueError("stale_revision")
        return api.write_schedule_policy(root, policy_data, expected_revision=expected_rev)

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


class OwnerPanel:
    """Keep short-lived one-time preview token stores in memory per server instance."""

    def __init__(self) -> None:
        self.lock = Lock()
        self.glossary_pending: dict[str, tuple[float, bytes]] = {}
        self.context_pending: dict[str, tuple[float, bytes, dict[str, str], str | None]] = {}

    def issue_context_token(
        self,
        digest: bytes,
        reserved_ids: Mapping[str, str],
        target_fp: str | None,
    ) -> str:
        token = secrets.token_urlsafe(32)
        with self.lock:
            now = monotonic()
            self.context_pending = {k: v for k, v in self.context_pending.items() if v[0] > now}
            if len(self.context_pending) >= 128:
                del self.context_pending[next(iter(self.context_pending))]
            self.context_pending[token] = (now + 300, digest, dict(reserved_ids), target_fp)
        return token

    def consume_context_token(self, token: str, digest: bytes) -> tuple[dict[str, str], str | None]:
        with self.lock:
            entry = self.context_pending.get(token)
            if not entry:
                raise ValueError("review_required")
            if entry[0] <= monotonic():
                self.context_pending.pop(token, None)
                raise ValueError("review_required")
            if not hmac.compare_digest(entry[1], digest):
                raise ValueError("review_required")
            self.context_pending.pop(token, None)
        return dict(entry[2]), entry[3]

    def clear_context_tokens(self) -> None:
        with self.lock:
            self.context_pending.clear()

    def issue_glossary_token(self, digest: bytes) -> str:
        token = secrets.token_urlsafe(32)
        with self.lock:
            now = monotonic()
            self.glossary_pending = {k: v for k, v in self.glossary_pending.items() if v[0] > now}
            if len(self.glossary_pending) >= 128:
                del self.glossary_pending[next(iter(self.glossary_pending))]
            self.glossary_pending[token] = (now + 300, digest)
        return token

    def consume_glossary_token(self, token: str, digest: bytes) -> None:
        with self.lock:
            entry = self.glossary_pending.get(token)
            if not entry:
                raise ValueError("review_required")
            if entry[0] <= monotonic():
                self.glossary_pending.pop(token, None)
                raise ValueError("review_required")
            if not hmac.compare_digest(entry[1], digest):
                raise ValueError("review_required")
            self.glossary_pending.pop(token, None)

    def clear_glossary_tokens(self) -> None:
        with self.lock:
            self.glossary_pending.clear()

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

"""Local owner controls. A preview is scoped to one server, vault, revision and action."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import hmac
import json
from pathlib import Path
import secrets
from threading import Lock
from time import monotonic
from typing import Any


class OwnerPanel:
    """Keep only short-lived fingerprints of outstanding reviews in memory."""

    def __init__(self) -> None:
        self.lock = Lock()
        self.pending: dict[str, tuple[float, bytes]] = {}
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

    def _issue(self, digest: bytes) -> str:
        token = secrets.token_urlsafe(32)
        with self.lock:
            now = monotonic()
            self.pending = {key: pair for key, pair in self.pending.items() if pair[0] > now}
            if len(self.pending) >= 128:
                del self.pending[next(iter(self.pending))]
            self.pending[token] = (now + 300, digest)
        return token

    def _consume(self, token: str, digest: bytes) -> None:
        with self.lock:
            review = self.pending.pop(token, None)
        if not review or review[0] <= monotonic() or not hmac.compare_digest(review[1], digest):
            raise ValueError("review_required")

    def request(
        self, root: Path, endpoint: str, data: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        if endpoint.startswith("context/"):
            from . import context_skills_web

            return context_skills_web.handle_context_request(self, root, endpoint.removeprefix("context/"), data)
        try:
            return 200, self._dispatch(root, endpoint, data)
        except ValueError as exc:
            code = str(exc)
            if code not in {
                "invalid_fields", "invalid_scope", "invalid_value", "invalid_date", "invalid_transition",
                "stale_revision", "conflict", "damaged", "disabled", "duplicate", "queue_full",
                "invalid_steps", "alias_exists", "missing", "review_required",
                "invalid_schema_version", "invalid_type", "invalid_policy_version", "invalid_egress_mode",
                "invalid_allow_general_inbox", "invalid_timezone", "invalid_tagged_sources",
                "invalid_recipients", "invalid_jobs", "invalid_schedule_policy",
            }:
                code = "invalid_fields"
            return (409 if code in {"stale_revision", "review_required", "conflict"} else 400), {"error": code}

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

    def _dispatch(self, root: Path, endpoint: str, data: dict[str, Any]) -> dict[str, Any]:
        from ...personalization import api

        if endpoint == "schedule":
            return self._schedule_endpoint(root, data)
        if endpoint in {"view", "proposals"} and not data:
            view = api.owner_view(root)
            if endpoint == "proposals":
                return {
                    "revision": view["revision"], "enabled": view["enabled"], "vault": view["vault"],
                    "directions": view["directions"], "projects": view["projects"],
                    "items": [item for item in view["items"] if item["status"] == "proposed"],
                }
            return view
        if endpoint == "resolve" and data.get("action") == "resolve":
            return api.read(root, data)
        fields = {"payload", "revision"}
        if endpoint == "apply":
            fields.add("token")
        payload, revision = data.get("payload"), data.get("revision")
        if (endpoint not in {"preview", "apply"} or set(data) != fields
                or not isinstance(payload, dict) or not isinstance(revision, str)):
            raise ValueError("invalid_fields")
        stat = root.stat()
        body = json.dumps([str(root), stat.st_dev, stat.st_ino, payload, revision], sort_keys=True, allow_nan=False)
        digest = hashlib.sha256(body.encode()).digest()
        if endpoint == "preview":
            preview = api.owner_preview(root, payload)
            if preview["revision"] != revision:
                raise ValueError("stale_revision")
            return {**preview, "token": self._issue(digest)}
        token = data["token"]
        if not isinstance(token, str):
            raise ValueError("review_required")
        self._consume(token, digest)
        result = api.owner_apply(root, payload, revision)
        if payload["action"] == "forget":
            # Other open reviews are already stale. Drop their fingerprints now.
            with self.lock:
                self.pending.clear()
        return result

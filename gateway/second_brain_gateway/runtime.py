"""Only the gateway controls routing. Never expose raw upstream exceptions or transport metadata."""
from __future__ import annotations

import asyncio
import json
import os
from collections import OrderedDict
from pathlib import Path
from time import monotonic
from typing import Any

from second_brain.gateway import api

from . import wire
from .bundle import Bundle, Json
from .daily import Daily
from .policy import Rule, compact, digest


def _json_text(value: str) -> str:
    return value.lstrip().removeprefix("\ufeff").lstrip()


def _redact(value: Any, keys: set[str], depth: int = 0) -> Any:
    if depth > 32:
        raise ValueError("redaction")
    if isinstance(value, str):
        # Some backends serialize an embedded JSON document more than once.
        text = _json_text(value)
        if not text.startswith(("{", "[", '"')):
            return value
        try:
            nested = json.loads(text)
        except ValueError:
            raise ValueError("redaction") from None
        return compact(_redact(nested, keys, depth + 1))
    if isinstance(value, dict):
        return {key: _redact(child, keys, depth + 1) for key, child in value.items() if key.casefold() not in keys}
    if isinstance(value, list):
        return [_redact(child, keys, depth + 1) for child in value]
    return value


def clean(reply: Json, rule: Rule) -> Json:
    if reply.get("isError"):
        raise ValueError("upstream")
    if len(compact(reply).encode()) > rule.maxBytes:
        raise ValueError("response_size")
    keys = {key.casefold() for key in rule.redact}
    # With a redaction policy, only structured fields can be inspected reliably.
    # Discard the upstream text twin, including any unstructured diagnostics.
    data = reply.get("structuredContent")
    if isinstance(data, dict):
        if keys:
            data = _redact(data, keys)
        result = {"structuredContent": data, "content": [{"type": "text", "text": compact(data)}]}
    else:
        content = []
        for item in reply["content"]:
            if item["type"] != "text":
                raise ValueError("redaction")
            body = item["text"]
            if keys:
                try:
                    parsed = json.loads(_json_text(body))
                    if not isinstance(parsed, (dict, list)):
                        raise ValueError("redaction")
                    body = compact(_redact(parsed, keys))
                except (ValueError, TypeError):
                    raise ValueError("redaction") from None
            content.append({"type": "text", "text": body})
        result = {"content": content}
    if len(compact(result).encode()) > rule.maxBytes:
        raise ValueError("response_size")
    return result


def refusal(reason: str) -> Json:
    hints = {
        "window": "Narrow the time range. Do not split the original search into a batch.",
        "query": "Choose one approved query template.",
        "rows": "Request fewer rows.",
        "scope": "Use the permitted object and identifiers only.",
        "arguments": "Check the required and permitted fields.",
        "schema": "Check the tool contract with the owner.",
    }
    hint = hints.get(reason, "Stop this lookup and report the gap. Do not retry automatically.")
    return {"isError": True, "content": [{"type": "text", "text": "gateway/" + reason + ". " + hint}]}


class Runtime:
    def __init__(self, home: Path, bundle: Bundle, environment: str) -> None:
        self.home = home
        self.bundle = bundle
        self.environment = environment
        self.tools = bundle.exposed(environment)
        self.remaining = bundle.external.sessionUnits if bundle.external else None
        self.daily: Daily | None = None
        self.cache: OrderedDict[str, tuple[float, Json]] = OrderedDict()

    async def serve(self) -> None:
        if self.bundle.local is None:
            await wire.serve(self.tools, self.invoke)
            return
        auto_open = self.environment == "daily" and os.environ.get("SECOND_BRAIN_GATEWAY_NO_BROWSER") != "1"
        async with Daily(self.home, self.bundle, self.environment, open_confirmations=auto_open).open() as session:
            self.daily = session
            await wire.serve(self.tools, self.invoke, daily=None if session.channel.restricted else session.channel,
                             check_access=session.check_extension, begin_access=session.begin_extension)

    async def invoke(self, name: str, args: Json) -> Json:
        route = self.bundle.routes[self.environment].get(name)
        if route is None:
            return refusal("scope")
        if route.rule is None:
            if self.daily is None:
                return refusal("scope")
            return await self.daily.invoke(name, args)
        if self.bundle.local is not None:
            if self.daily is None:
                return refusal("stale_profile")
            try:
                self.daily.channel.check()
            except ValueError:
                return self.daily.stale_profile()
        source, tool = route.source, route.tool
        revision = self.bundle.revision
        rule = route.rule
        try:
            self.bundle.check(self.environment, name, args)
        except ValueError as exc:
            reason = str(exc) if str(exc) in {"scope", "arguments", "rows", "query", "window", "schema"} else "policy"
            api.reject(self.home, revision, source, tool, reason)
            return refusal(reason)
        if self.remaining is not None and self.remaining < rule.cost:
            api.reject(self.home, revision, source, tool, "session_budget")
            return refusal("session_budget")
        # Never share cached projections between aliases with different masking rules.
        cache_key = digest([name, args])
        target = route.target
        fingerprint = digest([source, target, args])
        # Recognise still-active leases from the previous release, including aliases
        # only available in other environments. Never publish their names or arguments.
        legacy = tuple(
            cache_key if alias == tool else digest([source + "__" + alias, args])
            for alias, operation in self.bundle.profile.sources[source].tools.items()
            if (operation.target or alias) == target
        )
        try:
            lease = api.reserve(self.home, revision, source, tool, fingerprint, legacy_fingerprints=legacy,
                                local_session=self.daily.session if self.daily else None)
        except ValueError as exc:
            code = str(exc)
            if code == "stale_profile" and self.daily is not None:
                return self.daily.stale_profile()
            return refusal(code if code in {"paused", "concurrency", "cooldown", "budget", "rate", "duplicate",
                                            "retry_limit", "stale_profile"} else "unavailable")
        # No await between the session check, the shared reservation and this debit.
        if self.remaining is not None:
            self.remaining -= rule.cost
        result = None
        outcome, reason = "error", "upstream"
        try:
            # Even a session-local hit is checked against pause, revocation and shared quotas.
            cached = self.cache.get(cache_key)
            if cached and cached[0] > monotonic():
                self.cache.move_to_end(cache_key)
                result = {**cached[1], "_meta": {"second-brain/cacheAgeSeconds":
                          round(rule.cacheSeconds - (cached[0] - monotonic()), 3)}}
                outcome, reason = "ok", "cached"
            else:
                server = self.bundle.profile.sources[source].server
                async with asyncio.timeout(rule.timeout):
                    reply = await wire.call(server, self.bundle.catalog[name], args)
                result = clean(reply, rule)
                if rule.cacheSeconds:
                    self.cache[cache_key] = (monotonic() + rule.cacheSeconds, result)
                    self.cache.move_to_end(cache_key)
                    if len(self.cache) > 16:
                        self.cache.popitem(last=False)
                outcome, reason = "ok", ""
        except asyncio.CancelledError:
            reason = "cancelled"
            raise
        except TimeoutError:
            outcome, reason = "timeout", "timeout"
        except ValueError as exc:
            if str(exc) in {"schema", "response_size", "redaction"}:
                reason = str(exc)
        except (KeyError, TypeError, RecursionError, OverflowError):
            reason = "upstream"
        finally:
            try:
                api.finish(self.home, lease, outcome, reason)
            except Exception:
                # The durable lease stays held. Preserve cancellation or the
                # sanitized result, without putting this warning in the cache.
                self.cache.pop(cache_key, None)
                if outcome == "ok" and result is not None:
                    warning = {"type": "text", "text": "gateway/accounting_failed. Check Connections. Do not retry."}
                    result = {**result, "content": [*result["content"], warning]}
                    if len(compact(result).encode()) > rule.maxBytes:
                        result = refusal("accounting_failed")
        return result if outcome == "ok" and result is not None else refusal(reason)

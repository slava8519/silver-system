"""Only the gateway controls routing. Never expose raw upstream exceptions or transport metadata."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import json
from pathlib import Path
from time import monotonic
from typing import Any

from second_brain.gateway import api

from . import wire
from .bundle import Bundle, Json
from .policy import Rule, compact, digest
from .policy_v2 import RuleV2
from .redaction import (
    DecodeBudget,
    clean_json_v2,
    clean_text_v1,
    json_text_strip,
    strict_json_loads,
    validate_raw_tree,
)


def _redact_v1(value: Any, keys: set[str], depth: int = 0) -> Any:
    if depth > 32:
        raise ValueError("redaction")
    if isinstance(value, str):
        # Some backends serialize an embedded JSON document more than once.
        text = json_text_strip(value)
        if not text.startswith(("{", "[", '"')):
            return value
        try:
            nested = json.loads(text)
        except ValueError:
            raise ValueError("redaction") from None
        return compact(_redact_v1(nested, keys, depth + 1))
    if isinstance(value, dict):
        return {key: _redact_v1(child, keys, depth + 1) for key, child in value.items() if key.casefold() not in keys}
    if isinstance(value, list):
        return [_redact_v1(child, keys, depth + 1) for child in value]
    return value


def _validate_content_blocks(reply: Json) -> None:
    if "content" not in reply:
        return
    blocks = reply["content"]
    if not isinstance(blocks, list):
        raise ValueError("redaction")
    for item in blocks:
        if not isinstance(item, dict) or item.get("type") != "text" or not isinstance(item.get("text"), str):
            raise ValueError("redaction")


def _clean_v1(reply: Json, rule: Rule) -> Json:
    keys = {key.casefold() for key in rule.redact}
    # With a redaction policy, only structured fields can be inspected reliably.
    # Discard the upstream text twin, including any unstructured diagnostics.
    data = reply.get("structuredContent")
    if isinstance(data, dict):
        if keys:
            data = _redact_v1(data, keys)
        return {"structuredContent": data, "content": [{"type": "text", "text": compact(data)}]}
    if "content" not in reply:
        raise ValueError("redaction")
    content = []
    for item in reply["content"]:
        body = item["text"]
        if keys:
            try:
                parsed = json.loads(json_text_strip(body))
                if not isinstance(parsed, (dict, list)):
                    raise ValueError("redaction")
                body = compact(_redact_v1(parsed, keys))
            except (ValueError, TypeError):
                raise ValueError("redaction") from None
        content.append({"type": "text", "text": body})
    return {"content": content}


def _clean_v2(reply: Json, rule: RuleV2, initial_bytes: int) -> Json:
    budget = DecodeBudget(remaining=rule.redactText.maxDecodedBytes or 4 * rule.maxBytes)
    budget.consume(initial_bytes, error="redaction")
    if rule.responseFormat == "json":
        if "structuredContent" in reply:
            sc = reply["structuredContent"]
            if not isinstance(sc, dict):
                raise ValueError("redaction")
            cleaned, counts = clean_json_v2(sc, rule, budget)
            result: Json = {"structuredContent": cleaned, "content": [{"type": "text", "text": compact(cleaned)}]}
        else:
            raw_content = reply.get("content")
            if not isinstance(raw_content, list) or len(raw_content) != 1:
                raise ValueError("redaction")
            body = raw_content[0]["text"]
            stripped = json_text_strip(body)
            if not stripped.startswith(("{", "[")):
                raise ValueError("redaction")
            budget.consume(len(body.encode("utf-8")), error="redaction")
            parsed = strict_json_loads(stripped)
            if not isinstance(parsed, (dict, list)):
                raise ValueError("redaction")
            cleaned, counts = clean_json_v2(parsed, rule, budget)
            result = {"content": [{"type": "text", "text": compact(cleaned)}]}
    else:
        if "structuredContent" in reply:
            raise ValueError("redaction")
        raw_content = reply.get("content")
        if not isinstance(raw_content, list) or not raw_content:
            raise ValueError("redaction")
        joined = "".join(item["text"] for item in raw_content)
        cleaned_text, counts = clean_text_v1(joined, rule.redactText)
        result = {"content": [{"type": "text", "text": cleaned_text}]}

    nonzero = {key: val for key, val in counts.items() if val > 0}
    if nonzero:
        result["_meta"] = {"second-brain/redactions": nonzero}
    return result


def clean(reply: Json, rule: Rule | RuleV2) -> Json:
    if not isinstance(reply, dict):
        raise ValueError("redaction")
    if reply.get("isError"):
        raise ValueError("upstream")
    validate_raw_tree(reply)
    try:
        raw_bytes = compact(reply).encode("utf-8")
    except (UnicodeEncodeError, ValueError, TypeError, OverflowError):
        raise ValueError("redaction") from None
    if len(raw_bytes) > rule.maxBytes:
        raise ValueError("response_size")
    _validate_content_blocks(reply)

    result = _clean_v2(reply, rule, len(raw_bytes)) if isinstance(rule, RuleV2) else _clean_v1(reply, rule)

    try:
        out_bytes = compact(result).encode("utf-8")
    except (UnicodeEncodeError, ValueError, TypeError, OverflowError):
        raise ValueError("redaction") from None
    if len(out_bytes) > rule.maxBytes:
        raise ValueError("response_size")
    return result


def refusal(reason: str, detail: str | None = None) -> Json:
    hints = {
        "window": "Narrow the time range. Do not split the original search into a batch.",
        "query": "Choose one approved query template.",
        "rows": "Request fewer rows.",
        "scope": "Use the permitted object and identifiers only.",
        "arguments": "Check the required and permitted fields.",
        "schema": "Check the tool contract with the owner.",
    }
    hint = hints.get(reason, "Stop this lookup and report the gap. Do not retry automatically.")
    code = f"{reason}.{detail}" if reason == "query" and detail else reason
    return {"isError": True, "content": [{"type": "text", "text": "gateway/" + code + ". " + hint}]}


class Runtime:
    def __init__(self, home: Path, bundle: Bundle, environment: str) -> None:
        self.home = home
        self.bundle = bundle
        self.environment = environment
        self.tools = bundle.exposed(environment)
        self.remaining = bundle.profile.sessionUnits
        self.cache: OrderedDict[str, tuple[float, Json]] = OrderedDict()

    async def serve(self) -> None:
        await wire.serve(self.tools, self.invoke)

    async def invoke(self, name: str, args: Json) -> Json:
        route = self.bundle.routes[self.environment].get(name)
        if route is None:
            return refusal("scope")
        source, tool = route.source, route.tool
        revision = self.bundle.revision
        rule = route.rule
        try:
            prepared = self.bundle.prepare_call(self.environment, name, args)
        except ValueError as exc:
            reason = str(exc) if str(exc) in {"scope", "arguments", "rows", "query", "window", "schema"} else "policy"
            detail = getattr(exc, "detail", None)
            api.reject(self.home, revision, source, tool, reason)
            return refusal(reason, detail if reason == "query" else None)
        if self.remaining is not None and self.remaining < rule.cost:
            api.reject(self.home, revision, source, tool, "session_budget")
            return refusal("session_budget")
        # Never share cached projections between aliases with different masking rules.
        cache_key = prepared.cache_key
        fingerprint = prepared.fingerprint
        legacy = prepared.legacy_fingerprints
        try:
            lease = api.reserve(self.home, revision, source, tool, fingerprint, legacy_fingerprints=legacy)
        except ValueError as exc:
            code = str(exc)
            return refusal(code if code in {"paused", "concurrency", "cooldown", "budget", "rate", "duplicate",
                                            "retry_limit", "stale_profile"} else "unavailable")
        # No await between the shared reservation and this debit.
        if self.remaining is not None:
            self.remaining -= rule.cost
        result = None
        outcome, reason = "error", "upstream"
        try:
            # Even a session-local hit is checked against pause, revocation and shared quotas.
            cached = self.cache.get(cache_key)
            if cached and cached[0] > monotonic():
                self.cache.move_to_end(cache_key)
                meta = {
                    **cached[1].get("_meta", {}),
                    "second-brain/cacheAgeSeconds": round(rule.cacheSeconds - (cached[0] - monotonic()), 3),
                }
                result = {**cached[1], "_meta": meta}
                if len(compact(result).encode()) > rule.maxBytes:
                    result = None
                    outcome, reason = "error", "response_size"
                else:
                    outcome, reason = "ok", "cached"
            else:
                server = self.bundle.profile.sources[source].server
                async with asyncio.timeout(rule.timeout):
                    reply = await wire.call(server, self.bundle.catalog[name], prepared.upstream_args)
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
                    if isinstance(rule, RuleV2):
                        meta = {
                            **result.get("_meta", {}),
                            "second-brain/warning": "gateway/accounting_failed. Check Connections. Do not retry.",
                        }
                        result = {**result, "_meta": meta}
                    else:
                        warning = {"type": "text", "text": "gateway/accounting_failed. Check Connections. Do not retry."}
                        result = {**result, "content": [*result["content"], warning]}
                    if len(compact(result).encode()) > rule.maxBytes:
                        result = refusal("accounting_failed")
        return result if outcome == "ok" and result is not None else refusal(reason)

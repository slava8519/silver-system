"""One fixed launch mode. A durable send marker separates refusals from lost receipts."""
from __future__ import annotations

import asyncio
import re
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from pathlib import Path
from time import monotonic

from second_brain.gateway import api

from .bundle import Bundle, Json
from .diagnostics import InputError, input_advice
from .installation import Installation
from .local import LocalSession
from .policy import compact, digest

_FAILURES = {
    "confirmation_queue_full", "queue_full", "queue_timeout", "timeout", "upstream", "response_size", "schema", "stale_profile",
    "preview_required", "paused", "duplicate", "retry_limit", "scope", "arguments", "concurrency", "revision_required",
}


def failure(
    code: str, *, operation: str = "", intent: str = "", problem: InputError | None = None,
    session_issue: str | None = None, browser: str = "disabled", review_url: str = "",
) -> Json:
    reason, action = code, "check_connections"
    if problem is not None:
        reason = problem.reason
        action, advice = input_advice(problem)
    elif code == "stale_profile":
        if session_issue in ("profile_changed", "session_ended"):
            reason, action = session_issue, "restart_session"
            cause = ("This chat uses an older profile for the same vault." if reason == "profile_changed"
                     else "This session expired or was revoked.")
            advice = (f"{cause} Open a new chat in the same project and mode or reconnect MCP. "
                      "Verify access with a read-only call. Do not retry automatically or reconfigure Gateway. "
                      "If a fresh session also fails, check the client revision and vault binding.")
        else:
            advice = ("Check the vault binding, client revision and active profile before suggesting changes. "
                      "Do not retry automatically.")
    elif code == "confirmation_queue_full":
        code, action = "queue_full", "review_confirmations"
        advice = ("Request not sent. Review pending approvals in Connections or wait for them to expire. "
                  "Authorized reads remain available. Do not retry automatically.")
    elif code in ("queue_full", "queue_timeout", "concurrency"):
        reason, action = ("transport_queue_full" if code == "queue_full" else code), "wait_for_capacity"
        advice = ("Request not sent. The execution queue is busy. Wait for in-flight work to finish. "
                  "Do not retry automatically.")
    elif code == "duplicate":
        action = "reconcile"
        advice = ("Request not sent. An identical write is in flight or awaiting review. "
                  "Check the result by independent read only and review Connections. Do not retry.")
    elif code == "confirmation_required":
        action = "review_change"
        launch = {
            "opened": f"Owner review sent to the system browser. Share this navigation link with the owner: {review_url}",
            "pending": "This request is already pending. No new tab was opened.",
            "disabled": "Automatic browser launch is disabled.",
            "failed": "Could not confirm browser launch. Do not retry the write.",
        }[browser]
        advice = (f"{launch} Give the owner the request ID and exact JSON line below. "
                  "Wait for owner approval before resending the same call in this session. "
                  "Request " + operation + "\n" + intent)
    elif code == "unknown":
        action = "reconcile"
        advice = ("Operation " + operation + ". Do not retry. Check the actual result by independent read only. "
                  "Report this operation number, the verified object ID and full revision (or which are unknown). "
                  "The request key is separate. Accounting still needs review in Connections.")
    elif code == "read_only":
        action = "reconcile"
        advice = "Read-only after accounting failure. Request not sent. Reconcile in Connections. Do not retry."
    elif code in {"revision_required", "preview_required"}:
        action = "preview"
        advice = "Preview the change and provide the current target revision."
    elif code == "arguments":
        action = "check_schema"
        advice = "Check the declared parameters and request size. Request not sent. Do not retry automatically."
    else:
        advice = "Not applied by this request. Stop and check Connections. Do not retry automatically."
    detail = {"code": code, "reason": reason, "action": action}
    if code == "unknown":
        detail["operation"] = operation
    if problem and problem.field:
        detail["field"] = problem.field
    labels = " ".join(f"{key}={value}" for key, value in detail.items() if key not in ("code", "operation"))
    if code == "confirmation_required":
        labels += f" browser={browser}"
        detail.update(confirmationId=operation, browser=browser)
        if review_url:
            detail["reviewUrl"] = review_url
    message = f"gateway/{code}. {labels}. {advice}"
    return {"isError": True, "content": [{"type": "text", "text": message}],
            "_meta": {"second-brain/gateway": detail}}


def _fingerprints(name: str, args: Json) -> tuple[str, Iterable[str]]:
    """Changing the reply format cannot bypass a pending capture, even for an old journal entry."""
    if name != "inbox_manage" or args.get("action") != "capture_text":
        return digest([name, args]), ()
    original = {k: v for k, v in args.items() if k != "compact"}
    variants = [dict(original, compact=True), dict(original, compact=False)]
    if args.get("request_id"):
        key = digest([name, "capture_text", args["request_id"]])
        variants.append(original)
    else:
        key = digest([name, original])
    # Compute old whole-request digests only when the ledger has an outstanding write.
    return key, (digest([name, variant]) for variant in variants)


def _accounting_warning(reply: Json, operation: str, effect: str) -> None:
    """Keep the original receipt and any prior unknown outcome intact."""
    meta = reply.setdefault("_meta", {})
    detail = meta.setdefault("second-brain/gateway", {
        "code": "accounting_failed", "reason": "accounting_failed",
        "action": "reconcile" if effect == "write" else "check_connections",
    })
    detail.update(accounting="failed", operation=operation)
    advice = ("Keep this receipt. Check by independent read only if available. "
              "Report the operation number, object ID, revision and any unverified fields. "
              "Accounting still needs review in Connections. Do not retry." if effect == "write" else
              "Check Connections before continuing. Do not retry automatically.")
    reply["content"].append({"type": "text", "text": f"gateway/accounting_failed. Operation {operation}. {advice}"})


class Daily:
    def __init__(self, home: Path, bundle: Bundle, mode: str, *, open_confirmations: bool = False) -> None:
        self.home = home
        self.bundle = bundle
        self.mode = mode
        self.open_confirmations = open_confirmations and mode == "daily"
        self.session = ""
        self.previews: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self.root = api.local_root(home, bundle.revision)
        self.bundle.verify_root(self.root)
        self.channel: LocalSession
        self._channels = AsyncExitStack()
        self._read_only = False
        self._disabled = False
        if not bundle.local:
            raise ValueError("scope")
        self.installation = Installation(bundle.local["build"], home / (bundle.revision + ".json"))
        self.last_heartbeat = monotonic()

    def verify(self) -> None:
        if self._disabled:
            raise ValueError("stale_profile")
        now = monotonic()
        self.installation.check(full=False)
        if now - self.last_heartbeat >= 15:
            api.local_heartbeat(self.home, self.session)
            self.last_heartbeat = now

    async def _connect(self) -> None:
        local = self.bundle.local
        if local is None:
            raise ValueError("scope")
        # Retain this instance even when the first check revokes it. A later
        # rollback must not create another child for the same revoked grant.
        self.channel = LocalSession(
            self.home, self.root, self.bundle.revision, self.bundle.exposed("daily"), lang=local["lang"],
            web_port=local["webPort"], verify=self.verify, session=self.session,
            restricted=self.mode == "investigation", verify_start=lambda: self.installation.check(full=True),
            verify_idle=self.installation.audit,
        )
        await self._channels.enter_async_context(self.channel)

    @asynccontextmanager
    async def open(self) -> AsyncIterator[Daily]:
        self.session = api.local_open(self.home, self.bundle.revision, self.mode)
        try:
            async with self._channels:
                await self._connect()
                yield self
        finally:
            self.close()

    def close(self) -> None:
        with suppress(Exception):
            api.local_close(self.home, self.session)

    def stale_profile(self) -> Json:
        """Only advise reconnecting for a confirmed change to this launch or grant."""
        issue = None
        if not self._disabled:
            try:
                self.bundle.verify_root(self.root)
                issue = api.local_session_issue(
                    self.home, self.root, self.bundle.revision, self.session, self.mode,
                )
                if issue == "session_ended":
                    self.installation.check(full=True)
            except Exception:
                # Binding, installation and storage errors are not evidence of an expired chat.
                issue = None
        return failure("stale_profile", session_issue=issue)

    def check_extension(self, channel: str) -> None:
        api.local_check(self.home, self.session, channel, "extension")

    def begin_extension(self, channel: str) -> Callable[[bool], None]:
        operation = api.local_send(self.home, self.session, channel, "extension")
        return lambda success: self.finish(operation, "ok" if success else "error", "upstream")

    def finish(self, operation: str, outcome: str, reason: str) -> None:
        try:
            api.local_finish(self.home, operation, outcome, reason)
        except Exception:
            self.previews.clear()
            self._read_only = True
            try:
                self.session = api.local_readback(self.home, self.session, operation)
            except Exception:
                # Never reacquire a closed grant or continue on a broken ledger.
                self._disabled = True
                self.close()
            raise

    def reject(self, name: str, effect: str, reason: str, problem: InputError | None = None) -> Json:
        with suppress(Exception):
            api.local_reject(self.home, self.session, name, effect, reason)
        return failure(reason, problem=problem)

    def record_preview(self, name: str, args: Json, reply: Json) -> None:
        if args.get("action") != "close_with_cascade" or args.get("dry_run") is not True:
            return
        target = reply.get("structuredContent", {}).get("target", {})
        revision = reply.get("_meta", {}).get("second-brain/cascade")
        if target.get("revision") and isinstance(revision, str) and re.fullmatch("[0-9a-f]{64}", revision):
            key = digest([name, dict(args, dry_run=False, revision=target["revision"])])
            self.previews[key] = monotonic() + 300, revision
            self.previews.move_to_end(key)
            if len(self.previews) > 32:
                self.previews.popitem(last=False)

    def settle(self, name: str, args: Json, effect: str, operation: str, reply: Json) -> Json:
        refused = bool(reply.get("isError"))
        category = reply.get("_meta", {}).get("second-brain/error")
        outcome = "refused" if refused else "ok"
        reason = "conflict" if category == "conflict" else "denied"
        if refused and category == "technical":
            reason = "upstream"
            outcome = "unknown" if effect == "write" else "error"
            if outcome == "unknown":
                warning = failure("unknown", operation=operation)
                reply["content"].extend(warning["content"])
                reply["_meta"].update(warning["_meta"])
        try:
            self.finish(operation, outcome, reason)
        except Exception:
            _accounting_warning(reply, operation, effect)
        if self.mode == "investigation" and refused:
            return failure("scope")
        if not refused:
            self.record_preview(name, args, reply)
        return reply

    async def _review(self, request: api.ConfirmationRequired, intent: str) -> Json:
        # The write has not been sent. Use the same session, admission checks and ledger as a normal web call.
        key = request.request_id
        if not self.open_confirmations or not request.created:
            return failure("confirmation_required", operation=key, intent=intent,
                           browser="pending" if not request.created else "disabled")
        status, url = "failed", ""
        diagnostic: Json = {}
        try:
            result = await self.invoke("open_web", {"view": "gateway", "confirmation_id": key, "open_browser": True})
            diagnostic = result.get("_meta", {}).get("second-brain/gateway", {})
            port = result.get("structuredContent", {}).get("port")
            if not result.get("isError") and not diagnostic and type(port) is int and 0 < port <= 65535:
                # Never copy a launch URL, arguments or exception text into the receipt.
                status, url = "opened", f"http://127.0.0.1:{port}/#gateway?confirmation={key}"
        except Exception:
            # A browser failure cannot discard the pending request or approve it.
            pass
        reply = failure("confirmation_required", operation=key, intent=intent, browser=status, review_url=url)
        if diagnostic:
            reply["_meta"]["second-brain/gateway"]["web"] = diagnostic
        return reply

    async def invoke(self, name: str, args: Json) -> Json:
        if self._disabled:
            return failure("stale_profile")
        effect = "read"
        try:
            effect, approval = self.bundle.decision(self.mode, name, args, root=self.root)
            if self._read_only and effect != "read":
                return self.reject(name, effect, "read_only")
            fingerprint, legacy = _fingerprints(name, args)
            cascade = approval and args.get("action") == "close_with_cascade"
            preview = digest([name, dict(args, dry_run=False)]) if cascade else ""
            expires, revision = self.previews.get(preview, (0.0, ""))
            if preview and expires <= monotonic():
                raise ValueError("preview_required")
            intent = [name, dict(args, cascadeRevision=revision) if preview else args]
            confirmation = ""
            if approval:
                # Approve the complete intent even when the duplicate key omits presentation fields.
                confirmation = digest(intent) if cascade or legacy else fingerprint
        except InputError as problem:
            if self.mode == "daily":
                problem.check_inbox_size(name, args.get("action"))
            return self.reject(name, effect, problem.code, problem)
        except Exception as exc:
            code = str(exc) if isinstance(exc, ValueError) and str(exc) in _FAILURES else "arguments"
            return self.reject(name, effect, code)
        operation = ""
        checking = False
        session = self.session
        binding = (self.root, self.bundle.revision)

        def send() -> None:
            nonlocal operation, checking
            if preview and (self.previews.get(preview) != (expires, revision) or expires <= monotonic()):
                raise ValueError("preview_required")
            checking = True
            operation = api.local_send(self.home, session, name, effect, fingerprint=fingerprint,
                                       confirmation=confirmation, binding=binding, legacy_fingerprints=legacy)
            if preview:
                self.previews.pop(preview, None)

        try:
            checking = True
            api.local_check(self.home, session, name, effect, binding=binding)
            checking = False
            if self.channel.session != session:
                # The previous worker cannot serve a replacement grant. A new
                # child repeats the binding, installation and catalog checks.
                await self._connect()
            reply = await self.channel.call(name, args, send, cascade_revision=revision, approval=approval,
                                            bound_admission=True)
        except (Exception, asyncio.CancelledError) as exc:
            cancelled = isinstance(exc, asyncio.CancelledError)
            raw = str(exc) if isinstance(exc, ValueError) else ""
            reason = raw if raw in _FAILURES else ("cancelled" if cancelled else "unavailable")
            if operation:
                uncertain = effect == "write"
                outcome = failure("unknown" if uncertain else reason, operation=operation)
                try:
                    self.finish(operation, "unknown" if uncertain else "error", reason)
                except Exception:
                    _accounting_warning(outcome, operation, effect)
                else:
                    if not uncertain and reason == "stale_profile":
                        return self.stale_profile()
                if cancelled:
                    raise
                return outcome
            if not checking:
                self.reject(name, effect, reason)
            if cancelled:
                raise
            if reason == "stale_profile":
                return self.stale_profile()
            if approval and isinstance(exc, api.ConfirmationRequired) and re.fullmatch("[0-9a-f]{24}", exc.request_id):
                return await self._review(exc, compact(intent))
            return failure(reason)
        return self.settle(name, args, effect, operation, reply)

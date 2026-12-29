"""Management is available only out-of-band. The MCP connection itself has no admin tools."""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from pydantic import ValidationError

from second_brain.gateway import api

from . import wire
from .builder import self_check_builder, validate_shop_lab_labels
from .bundle import Bundle, Json, installed, pin, read, read_only_conflict, write_new
from .client_plan import PolicyRefusalError, build_client_plan
from .defaults import VERSION, VERSION_V2, defaults
from .draft import draft
from .launch import parse_session_units, validate_serve_argv
from .policy import Profile, RuleV2, compact, digest
from .redaction import compile_custom_key_pattern
from .runtime import Runtime, clean


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="second-brain-gateway",
        description="Scoped reads from external MCP servers.",
        allow_abbrev=False,
    )
    commands = root.add_subparsers(dest="action", required=True)
    for name, help_text in {
        "defaults": "Show starting bounds. No sources or grants.",
        "draft": "Expand selected bindings to a new policy offline. Does not connect or activate.",
        "inspect": "Read a trusted server catalog without calling tools. Save field names and types privately.",
        "lint": "Validate a draft policy offline.",
        "pin": "Fetch selected tool contracts and seal a new private lock file.",
        "check": "Check expected permit/deny decisions against a sealed lock offline.",
        "activate": "Register the reviewed lock for a vault. Specify the previous digest when replacing it.",
        "client": "Create a private brain-environment changes file for one client connection.",
        "serve": "Offer the selected tools over stdio.",
        "status": "Read the safe local dashboard projection.",
        "pause": "Stop admission for a route.",
        "resume": "Reopen admission for a route.",
    }.items():
        sub = commands.add_parser(name, help=help_text, allow_abbrev=False)
        if name == "defaults":
            sub.add_argument("--preset", choices=(VERSION, VERSION_V2), default=VERSION)
        if name == "draft":
            sub.add_argument("--spec", type=Path, required=True)
        if name == "inspect":
            sub.add_argument("--server", type=Path, required=True)
        if name in {"lint", "pin"}:
            sub.add_argument("--config", type=Path, required=True)
        if name in {"draft", "inspect", "pin", "client"}:
            sub.add_argument("--out", type=Path, required=True)
        if name in {"check", "activate"}:
            sub.add_argument("--lock", type=Path, required=True)
        if name == "activate":
            sub.add_argument("--previous", default="", help="Previously active lock SHA-256")
        if name in {"activate", "status"}:
            sub.add_argument("--previous-device", type=int, metavar="N",
                             help="Previous macOS device number for a one-time migration of the same vault directory")
        if name == "check":
            sub.add_argument("--cases", type=Path, required=True)
        if name in {"client", "serve", "check"}:
            sub.add_argument("--environment", required=True)
        if name == "client":
            sub.add_argument("--replace", action="store_true")
            sub.add_argument("--mode", choices=("separate", "subagent"), default="separate")
            sub.add_argument("--client", choices=("claude", "codex", "antigravity"), default=None)
            sub.add_argument("--name", default=None)
            sub.add_argument("--agent-name", default=None)
            sub.add_argument("--session-units", type=str, default=None)
            sub.add_argument("--allow-unverified-subagent", action="store_true")
        if name == "serve":
            sub.add_argument("--session-units", type=str, default=None)
        if name in {"client", "serve", "activate"}:
            sub.add_argument("--revision", required=True, help="Reviewed lock SHA-256")
        if name in {"status", "activate", "pause", "resume"}:
            sub.add_argument("--vault", type=Path, required=True)
        if name in {"pause", "resume"}:
            sub.add_argument("--source", required=True)
            sub.add_argument("--state", required=True, help="Latest dashboard revision from status")
        if name in {"status", "activate", "pause", "resume", "client", "serve"}:
            sub.add_argument("--home", type=Path, default=api.default_home())
    return root


def _evaluate_policy_cases(bundle: Bundle, environment: str, raw_cases: Any) -> list[Json]:
    if not isinstance(raw_cases, list) or not raw_cases:
        raise ValueError("invalid_cases")
    allowed_keys = {"tool", "arguments", "expect", "expectReason", "expectDetail"}
    required_keys = {"tool", "arguments", "expect"}
    decisions: list[Json] = []
    for case in raw_cases:
        if not isinstance(case, dict) or not required_keys <= set(case) <= allowed_keys:
            raise ValueError("invalid_cases")
        if case["expect"] not in ("allow", "deny") or not isinstance(case["arguments"], dict) or not isinstance(case["tool"], str):
            raise ValueError("invalid_cases")
        if case["expect"] == "allow" and ("expectReason" in case or "expectDetail" in case):
            raise ValueError("invalid_cases")
        if "expectReason" in case and not isinstance(case["expectReason"], str):
            raise ValueError("invalid_cases")
        if "expectDetail" in case and not isinstance(case["expectDetail"], str):
            raise ValueError("invalid_cases")
        verdict, reason, detail = "allow", "", ""
        try:
            bundle.check(environment, case["tool"], case["arguments"])
        except ValueError as exc:
            verdict = "deny"
            reason = str(exc) if str(exc) in {"scope", "window", "rows", "arguments", "schema", "query"} else "policy"
            detail = str(getattr(exc, "detail", "") or "")
        matched = case["expect"] == verdict
        if "expectReason" in case:
            matched = matched and (case["expectReason"] == reason)
        if "expectDetail" in case:
            matched = matched and (case["expectDetail"] == detail)
        row: Json = {"decision": verdict, "reason": reason, "matched": matched}
        if detail or "expectDetail" in case:
            row["detail"] = detail
        decisions.append(row)
    return decisions


def _evaluate_redaction_cases(bundle: Bundle, environment: str, raw_cases: Any) -> list[Json]:
    if not isinstance(raw_cases, list):
        raise ValueError("invalid_cases")
    allowed_keys = {"tool", "reply", "expectResult", "expectError"}
    decisions: list[Json] = []
    for case in raw_cases:
        if not isinstance(case, dict) or not set(case) <= allowed_keys:
            raise ValueError("invalid_cases")
        if not isinstance(case.get("tool"), str) or not isinstance(case.get("reply"), dict):
            raise ValueError("invalid_cases")
        has_result = "expectResult" in case
        has_error = "expectError" in case
        if has_result == has_error:
            raise ValueError("invalid_cases")
        if has_result and not isinstance(case["expectResult"], dict):
            raise ValueError("invalid_cases")
        if has_error and not isinstance(case["expectError"], str):
            raise ValueError("invalid_cases")
        route = bundle.route(environment, case["tool"])
        try:
            actual = clean(case["reply"], route.rule)
        except ValueError as exc:
            err_reason = str(exc) if str(exc) in {"redaction", "response_size", "upstream"} else "redaction"
            matched = has_error and (err_reason == case["expectError"])
            decisions.append({"matched": matched, "decision": "error", "reason": err_reason})
        else:
            matched = has_result and (actual == case["expectResult"])
            decisions.append({"matched": matched, "decision": "ok", "reason": ""})
    return decisions


def cases(bundle: Bundle, environment: str, data: Json) -> Json:
    bundle.exposed(environment)
    if not isinstance(data, dict) or not {"cases"} <= set(data) <= {"cases", "redactionCases"}:
        raise ValueError("invalid_cases")
    decisions = _evaluate_policy_cases(bundle, environment, data["cases"])
    if "redactionCases" not in data:
        return {"ok": all(row["matched"] for row in decisions), "revision": bundle.revision, "decisions": decisions}
    redaction_decisions = _evaluate_redaction_cases(bundle, environment, data["redactionCases"])
    ok = all(row["matched"] for row in decisions) and all(row["matched"] for row in redaction_decisions)
    return {
        "ok": ok,
        "revision": bundle.revision,
        "decisions": decisions,
        "redactionDecisions": redaction_decisions,
    }


def changes(home: Path, bundle: Bundle, environment: str, replace: bool) -> Json:
    plan, _ = build_client_plan(home, bundle, environment, replace=replace)
    return plan


async def inspect(server: Json) -> Json:
    wire.validate_server(server)
    async with asyncio.timeout(30):
        entries = await wire.discover(server)
    fields = []
    for entry in entries:
        schema = entry["inputSchema"]
        names = {name: item.get("type") for name, item in schema.get("properties", {}).items()
                 if type(item) is dict and re.fullmatch(r"[a-zA-Z0-9_.-]{1,96}", name)}
        item: Json = {"name": entry["name"], "sha256": digest(entry), "fields": names,
                      "required": schema.get("required", [])}
        hints = entry.get("annotations")
        if isinstance(hints, dict):
            for key in ("readOnlyHint", "destructiveHint"):
                if type(hints.get(key)) is bool:
                    item[key] = hints[key]
        if read_only_conflict(entry):
            item["reason"] = "read_only_conflict"
        fields.append(item)
    return {"serverRevision": digest(server), "tools": fields}


def _status(args: argparse.Namespace) -> Json:
    return api.status(args.home, args.vault, include_active=True, previous_device=getattr(args, "previous_device", None))


def _lint_profile(data: Json, profile: Profile) -> Json:
    is_shop_lab = profile.profile == "delivery-lab" or any(
        isinstance(rule, RuleV2)
        and rule.queryBuilder is not None
        and rule.queryBuilder.fixedLabels.get("environment") == "shop-lab"
        for source in profile.sources.values()
        for rule in source.tools.values()
    )
    query_modes: set[str] = set()
    categories: set[str] = set()
    limits: dict[str, Json] = {}
    for src_name, source in profile.sources.items():
        wire.validate_server(source.server)
        for tool_name, rule in source.tools.items():
            Draft202012Validator.check_schema(rule.input_schema())
            Draft202012Validator.check_schema(rule.upstream_schema())
            if isinstance(rule, RuleV2):
                compile_custom_key_pattern(rule.redactText.customKeyNames)
                query_modes.add(rule.queryMode)
                categories.update(rule.redactText.categories)
                if rule.queryMode == "builder" and rule.queryBuilder is not None:
                    self_check_builder(rule.queryBuilder)
                    if is_shop_lab:
                        validate_shop_lab_labels(rule.queryBuilder.fixedLabels)
                limit_entry: Json = {
                    "kind": rule.kind,
                    "queryMode": rule.queryMode,
                    "responseFormat": rule.responseFormat,
                    "windowSeconds": rule.window.seconds if rule.window else 0,
                    "baselineWindowSeconds": rule.baselineWindow.seconds if rule.baselineWindow else 0,
                    "maxRows": rule.rows.maximum if rule.rows else rule.lines.count if rule.lines else 0,
                    "maxBytes": rule.maxBytes,
                }
                if rule.kind == "metrics" and rule.queryMode == "templates" and rule.stepField is None:
                    limit_entry["stepReviewRequired"] = True
                limits[f"{src_name}__{tool_name}"] = limit_entry
    summary: Json = {"ok": True, "config": digest(data), "sources": len(profile.sources)}
    if profile.policyVersion:
        summary["policyVersion"] = profile.policyVersion
        summary["queryModes"] = sorted(query_modes)
        summary["categories"] = sorted(categories)
        summary["limits"] = limits
    return summary


async def execute(args: argparse.Namespace) -> Json | None:
    action = args.action
    if action == "defaults":
        return defaults(args.preset)
    if action == "draft":
        spec_data = read(args.spec)
        config = draft(spec_data)
        write_new(args.out, config)
        return {"ok": True, "preset": spec_data.get("preset", VERSION), "config": digest(config), "sources": len(config["sources"])}
    if action == "inspect":
        report = await inspect(read(args.server))
        write_new(args.out, report)
        return {"tools": len(report["tools"]), "serverRevision": report["serverRevision"],
                "readOnlyConflicts": sum("reason" in item for item in report["tools"])}
    if action == "lint":
        data = read(args.config)
        profile = Profile.model_validate(data)
        return _lint_profile(data, profile)
    if action == "pin":
        bundle = await pin(read(args.config))
        write_new(args.out, bundle.data)
        return {"revision": bundle.revision, "tools": len(bundle.catalog)}
    if action == "check":
        return cases(Bundle(read(args.lock)), args.environment, read(args.cases))
    if not args.home.is_absolute():
        raise ValueError("unsafe_home")
    if action == "activate":
        bundle = Bundle(read(args.lock))
        if args.revision != bundle.revision:
            raise ValueError("stale_lock")
        bundle.install(args.home, args.vault, args.previous, previous_device=getattr(args, "previous_device", None))
        return {"active": bundle.revision, "restartClients": True}
    if action == "status":
        return _status(args)
    if action in ("pause", "resume"):
        if args.source == "@local":
            raise ValueError("local_source")
        report = api.pause(args.home, args.vault, args.source, action == "pause", args.state)
        return {"revision": report["revision"], "paused": action == "pause"}
    bundle = installed(args.home, args.revision)
    if action == "client":
        plan, summary = build_client_plan(
            args.home,
            bundle,
            args.environment,
            replace=args.replace,
            mode=args.mode,
            client=args.client,
            name=args.name,
            agent_name=args.agent_name,
            session_units=args.session_units,
            allow_unverified_subagent=args.allow_unverified_subagent,
        )
        write_new(args.out, plan)
        return summary
    units = parse_session_units(args.session_units) if args.session_units is not None else None
    instance = Runtime(args.home, bundle, args.environment, session_units=units)
    await instance.serve()
    return None


def _error(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, PolicyRefusalError):
        return exc.payload
    if isinstance(exc, ValidationError):
        return {"error": "policy", "issues": [
            {"field": ".".join(map(str, item["loc"])), "code": item["type"]}
            for item in exc.errors(include_input=False, include_context=False)[:12]
        ]}
    if isinstance(exc, FileExistsError):
        return {"error": "output_exists"}
    public = {"output_exists", "local_source", "stale_profile", "stale_lock", "server", "scope", "policy", "upstream", "schema", "unknown_tool",
              "missing_required", "unknown_field", "bundle", "different_vault", "unsafe_home", "invalid_cases",
              "invalid_file", "invalid_object", "too_large", "duplicate_key", "group_busy", "read_only_conflict"}
    return {"error": str(exc) if type(exc) is ValueError and str(exc) in public else "gateway_failed"}


def main(argv: list[str] | None = None) -> None:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if raw_argv[:1] == ["serve"]:
            validate_serve_argv(raw_argv[1:])
        args = parser().parse_args(raw_argv)
        result = asyncio.run(execute(args))
        if result is not None:
            print(compact(result))
            if result.get("ok") is False:
                raise SystemExit(1)
    except Exception as exc:
        print(json.dumps(_error(exc)), file=sys.stderr)
        raise SystemExit(2) from None

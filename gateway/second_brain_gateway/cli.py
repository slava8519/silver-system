"""Management is available only out-of-band. The MCP connection itself has no admin tools."""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from second_brain.gateway import api

from . import wire
from .bundle import Bundle, Json, installed, pin, prepare, read, read_only_conflict, write_new
from .defaults import VERSION, defaults
from .draft import draft
from .effects import requires_approval
from .installation import doctor
from .policy import Profile, compact, digest
from .runtime import Runtime


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="second-brain-gateway")
    commands = root.add_subparsers(dest="action", required=True)
    for name, help_text in {
        "doctor": "Verify the installed local commands, builds and reviewed contract.",
        "prepare": "Prepare the local daily profile offline and optionally pin an investigation.",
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
        sub = commands.add_parser(name, help=help_text)
        if name in {"doctor", "prepare"}:
            sub.add_argument("--core-python", type=Path, help="Absolute path of a separate trusted core interpreter")
        if name == "prepare":
            sub.add_argument("--lang", choices=["ru", "en"])
            sub.add_argument("--web-port", type=int, default=0)
            sub.add_argument("--investigation", nargs=2, metavar=("ID", "SOURCE_KEY"))
            sub.add_argument("--external", type=Path, help="Reviewed external lock for the investigation only")
            sub.add_argument("--scope", help="Selected environment in that lock")
        if name == "serve":
            sub.add_argument("--vault", type=Path)
        if name == "draft":
            sub.add_argument("--spec", type=Path, required=True)
        if name == "inspect":
            sub.add_argument("--server", type=Path, required=True)
        if name in {"lint", "pin"}:
            sub.add_argument("--config", type=Path, required=True)
        if name in {"prepare", "draft", "inspect", "pin", "client"}:
            sub.add_argument("--out", type=Path, required=True)
        if name in {"check", "activate"}:
            sub.add_argument("--lock", type=Path, required=True)
        if name == "activate":
            sub.add_argument("--previous", default="", help="Previously active lock SHA-256")
        if name in {"prepare", "activate", "status"}:
            sub.add_argument("--previous-device", type=int, metavar="N",
                             help="Previous macOS device number for a one-time migration of the same vault directory")
        if name == "check":
            sub.add_argument("--cases", type=Path, required=True)
        if name in {"client", "serve", "check"}:
            sub.add_argument("--environment", required=True)
        if name == "client":
            sub.add_argument("--replace", action="store_true")
        if name in {"client", "serve", "activate"}:
            sub.add_argument("--revision", required=True, help="Reviewed lock SHA-256")
        if name in {"prepare", "status", "activate", "pause", "resume"}:
            sub.add_argument("--vault", type=Path, required=True)
        if name in {"pause", "resume"}:
            sub.add_argument("--source", required=True)
            sub.add_argument("--state", required=True, help="Latest dashboard revision from status")
        if name in {"prepare", "status", "activate", "pause", "resume", "client", "serve"}:
            sub.add_argument("--home", type=Path, default=api.default_home())
    return root


def cases(bundle: Bundle, environment: str, data: Json) -> Json:
    bundle.exposed(environment)
    if set(data) != {"cases"} or not isinstance(data["cases"], list) or not data["cases"]:
        raise ValueError("invalid_cases")
    decisions = []
    for case in data["cases"]:
        if (set(case) != {"tool", "arguments", "expect"} or case["expect"] not in ("allow", "deny")
                or not isinstance(case["arguments"], dict) or not isinstance(case["tool"], str)):
            raise ValueError("invalid_cases")
        verdict, reason = "allow", ""
        extras: Json = {}
        try:
            effect = bundle.check(environment, case["tool"], case["arguments"])
            if bundle.local is not None:
                extras["effect"] = effect
                extras["approvalRequired"] = effect == "write" and requires_approval(case["tool"], case["arguments"])
        except ValueError as exc:
            verdict = "deny"
            reason = str(exc) if str(exc) in {"scope", "window", "rows", "arguments", "schema", "query"} else "policy"
        decisions.append({"decision": verdict, "reason": reason, "matched": case["expect"] == verdict, **extras})
    return {"ok": all(row["matched"] for row in decisions), "revision": bundle.revision, "decisions": decisions}


def changes(home: Path, bundle: Bundle, environment: str, replace: bool) -> Json:
    tools = bundle.exposed(environment)
    # Pass references required by this scope only. Never copy a token into client configuration.
    variables = set()
    for entry in tools:
        route = bundle.route(environment, entry["name"])
        if route.rule is None:
            continue
        server = bundle.profile.sources[route.source].server
        variables.update(server.get("env", {}).values())
        if "bearerEnv" in server:
            variables.add(server["bearerEnv"])
    change: Json = {"op": "replace" if replace else "add", "name": "second-brain-gateway",
                    "command": str(Path(sys.executable).absolute()),
                    "args": ["-I", "-m", "second_brain_gateway", "serve", "--home", str(home.absolute()),
                             "--revision", bundle.revision, "--environment", environment]}
    if bundle.local is not None:
        change["args"].extend(["--vault", str(api.local_root(home, bundle.revision))])
    if variables:
        change["env_vars"] = sorted(variables)
    return {"changes": [change]}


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


def prepare_profile(args: argparse.Namespace) -> Json:
    root = args.vault.resolve(strict=True)
    if (not args.home.is_absolute() or args.home.is_symlink() or args.home.resolve().is_relative_to(root)
            or args.out.resolve().is_relative_to(root)):
        raise ValueError("unsafe_home")
    if not doctor(args.core_python)["ok"]:
        raise ValueError("build_mismatch")
    external = Bundle(read(args.external)) if args.external else None
    bundle = prepare(args.vault, lang=args.lang, web_port=args.web_port, pair=args.investigation,
                     external=external, scope=args.scope)
    state = _status(args)
    active = state.get("active", "")
    if not active and (getattr(args, "previous_device", None) is not None or (args.home / "gateway.sqlite3").exists()):
        raise ValueError("different_vault")
    prior = state.get("local", {})
    previous = set(prior.get("tools", []))
    daily = set(bundle.routes["daily"])
    old = read(args.home / (active + ".json")) if active else {}
    if active and digest(old) != active:
        raise ValueError("bundle")
    old_local = old.get("local", {})
    old_external = old.get("external") if old_local else old
    earlier = {src["id"] + "__" + t["name"] for src in state.get("sources", []) for t in src["tools"]}
    planned = set(bundle.routes.get("investigation", {})) - {"record_get"}
    if args.out.exists():
        if digest(read(args.out)) != bundle.revision:
            raise ValueError("output_exists")
    else:
        write_new(args.out, bundle.data)
    return {"ok": True, "revision": bundle.revision, "previous": active, "unchanged": bundle.revision == active,
            "modes": list(bundle.routes), "previousModes": prior.get("modes", []),
            "added": sorted(daily - previous), "removed": sorted(previous - daily),
            "investigationTools": sorted(bundle.routes.get("investigation", {})),
            "externalRevision": external.revision if external else None,
            "externalAdded": sorted(planned - earlier), "externalRemoved": sorted(earlier - planned),
            "externalPolicyChanged": (external.data if external else None) != (old_external or None),
            "contextChanged": args.investigation != old_local.get("pair"),
            "buildChanged": old_local.get("build") != bundle.data["local"]["build"]}


async def execute(args: argparse.Namespace) -> Json | None:
    action = args.action
    if action == "doctor":
        return doctor(args.core_python)
    if action == "prepare":
        return prepare_profile(args)
    if action == "defaults":
        return defaults()
    if action == "draft":
        config = draft(read(args.spec))
        write_new(args.out, config)
        return {"ok": True, "preset": VERSION, "config": digest(config), "sources": len(config["sources"])}
    if action == "inspect":
        report = await inspect(read(args.server))
        write_new(args.out, report)
        return {"tools": len(report["tools"]), "serverRevision": report["serverRevision"],
                "readOnlyConflicts": sum("reason" in item for item in report["tools"])}
    if action == "lint":
        data = read(args.config)
        profile = Profile.model_validate(data)
        for source in profile.sources.values():
            wire.validate_server(source.server)
        return {"ok": True, "config": digest(data), "sources": len(profile.sources)}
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
        report = api.pause(args.home, args.vault, args.source, action == "pause", args.state)
        return {"revision": report["revision"], "paused": action == "pause"}
    bundle = installed(args.home, args.revision)
    if action == "client":
        change = changes(args.home, bundle, args.environment, args.replace)
        if bundle.local and args.out.resolve().is_relative_to(api.local_root(args.home, bundle.revision).resolve()):
            raise ValueError("unsafe_home")
        if not (bundle.local and args.out.exists() and read(args.out) == change):
            write_new(args.out, change)
        return {"server": "second-brain-gateway", "tools": len(bundle.exposed(args.environment))}
    if args.vault and (not bundle.local or args.vault.absolute() != api.local_root(args.home, bundle.revision)):
        raise ValueError("different_vault")
    instance = Runtime(args.home, bundle, args.environment)
    await instance.serve()
    return None


def _error(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, ValidationError):
        return {"error": "policy", "issues": [
            {"field": ".".join(map(str, item["loc"])), "code": item["type"]}
            for item in exc.errors(include_input=False, include_context=False)[:12]
        ]}
    if isinstance(exc, FileExistsError):
        return {"error": "output_exists"}
    public = {"output_exists", "unreviewed_contract", "build_mismatch", "stale_profile", "stale_lock", "server", "scope", "policy", "upstream", "schema", "unknown_tool",
              "missing_required", "unknown_field", "bundle", "different_vault", "unsafe_home", "invalid_cases",
              "invalid_file", "invalid_object", "too_large", "duplicate_key", "group_busy", "read_only_conflict"}
    return {"error": str(exc) if type(exc) is ValueError and str(exc) in public else "gateway_failed"}


def main() -> None:
    args = parser().parse_args()
    try:
        result = asyncio.run(execute(args))
        if result is not None:
            print(compact(result))
            if result.get("ok") is False:
                raise SystemExit(1)
    except Exception as exc:
        print(json.dumps(_error(exc)), file=sys.stderr)
        raise SystemExit(2) from None

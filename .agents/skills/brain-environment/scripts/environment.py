"""Inspect one MCP client scope. Preview a change before applying or undoing it."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from typing import Any, Iterator
from urllib.parse import urlsplit

# Isolated Python (-I) does not include the installed skill directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import catalog
import client_config


class Refused(ValueError):
    """Fixed diagnostic only. Never include a path, payload or a parser exception."""


PROJECT = {"codex": ".codex/config.toml", "claude": ".mcp.json", "antigravity": ".agents/mcp_config.json"}
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")
VARIABLE = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
TOOL = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
HEX = re.compile(r"[a-f0-9]{64}")
GATEWAY = "second-brain-gateway"
SERVE = ["-I", "-m", "second_brain_gateway", "serve"]


def require(ok: Any, reason: str) -> None:
    if not ok:
        raise Refused(reason)


def digest(*values: Any) -> str:
    data = json.dumps(values, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def unique(rows: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(rows)
    require(len(obj) == len(rows), "duplicate_json_key")
    return obj


def read_bytes(path: Path) -> bytes | None:
    require(not path.is_symlink() and path.resolve() == path, "unsafe_path")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "expected_regular_unlinked_file")
    return path.read_bytes()


def document(path: Path) -> dict[str, Any]:
    data = read_bytes(path.parent.resolve() / path.name)
    if not data:
        raise Refused("empty_input")
    obj = json.loads(data, object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise Refused("expected_json_object")
    return obj


def target(args: argparse.Namespace) -> Path:
    home = Path.home().resolve()
    codex = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    if args.project is not None:
        root = Path(args.project).expanduser().absolute()
        require(root.is_dir() and not root.is_symlink(), "expected_project_directory")
        path = root.resolve() / PROJECT[args.client]
        if args.client == "codex":
            require(path.parent.resolve() not in (codex.resolve(), (home / ".codex").resolve()),
                    "project_would_change_user_config")
        return path
    if args.client == "codex":
        require(codex.is_absolute() and not codex.is_symlink(), "expected_absolute_codex_home")
        return codex.resolve() / "config.toml"
    if args.client == "claude":
        require(not os.environ.get("CLAUDE_CONFIG_DIR"), "use_native_claude_for_custom_home")
        return home / ".claude.json"
    default = home / ".gemini/config/mcp_config.json"
    alternative = home / ".gemini/antigravity/mcp_config.json"
    if alternative.exists() or alternative.is_symlink():
        require(not (default.exists() or default.is_symlink()), "ambiguous_antigravity_config")
        return alternative
    return default


def state_dir(args: argparse.Namespace) -> Path:
    path = Path.home().resolve() / ".local/state/second-brain/environment"
    if args.project is not None:
        require(not path.is_relative_to(args.project.expanduser().resolve()), "backup_inside_project")
    if args.action == "switch":
        require(not path.is_relative_to(args.vault.expanduser().resolve()), "backup_inside_vault")
    require(path.resolve() == path, "unsafe_backup_directory")
    return path


def strings(value: Any, pattern: re.Pattern[str]) -> list[str]:
    if (not isinstance(value, list) or not value or not all(isinstance(s, str) and pattern.fullmatch(s) for s in value)
            or len(set(value)) != len(value)):
        raise Refused("invalid_or_empty_name_list")
    return value


def endpoint(value: Any) -> str:
    if (not isinstance(value, str) or not value.isascii() or not all(32 < ord(c) < 127 for c in value)
            or any(c in value for c in r"\?#$@")):
        raise Refused("expected_url_without_credentials_or_query")
    url = urlsplit(value)
    if not url.hostname or url.username is not None or url.port == 0:
        raise Refused("invalid_server_url")
    if url.scheme != "https":
        require(url.scheme == "http" and (url.hostname == "localhost" or ipaddress.ip_address(url.hostname).is_loopback),
                "https_required_except_loopback")
    return value


def working_directory(client: str, value: Any) -> str:
    if (client == "claude" or not isinstance(value, str) or not Path(value).is_absolute()
            or not Path(value).is_dir() or Path(value).resolve() != Path(value)):
        raise Refused("unsupported_or_invalid_cwd")
    return value


def build_entry(client: str, op: dict[str, Any], project: bool) -> dict[str, Any]:
    """Translate a complete, non-secret connection. Reject unsupported policy conversions."""
    entry: dict[str, Any] = {}
    common = {"name", "op", "tools"}
    if "url" in op:
        require(op.keys() <= common | {"url", "token_env"}, "invalid_http_fields")
        entry["serverUrl" if client == "antigravity" else "url"] = endpoint(op["url"])
        if client == "claude":
            entry["type"] = "http"
        if "token_env" in op:
            variable = op["token_env"]
            require(isinstance(variable, str) and VARIABLE.fullmatch(variable), "expected_variable_name")
            if client == "codex":
                entry["bearer_token_env_var"] = variable
            elif client == "claude" and project:
                entry["headers"] = {"Authorization": "Bearer ${" + variable + "}"}
            else:
                raise Refused("use_client_authentication_for_this_scope")
    else:
        require(op.keys() <= common | {"command", "args", "env_vars", "cwd"}, "invalid_stdio_fields")
        cmd, args = op.get("command"), op.get("args", [])
        require(isinstance(cmd, str) and cmd.strip() and isinstance(args, list)
                and all(isinstance(s, str) and s.isprintable() and "${" not in s for s in [cmd, *args]),
                "expected_literal_stdio_command_and_args")
        require(not any(re.search(r"(?i)(?:^--?(?:api[-_]?key|token|password|secret|authorization)(?:=|$)"
                                  r"|^bearer\s|^authorization:|^.+://[^/]*@)", arg) for arg in args),
                "use_environment_references_for_credentials")
        entry.update(command=cmd, args=args)
        if "cwd" in op:
            entry["cwd"] = working_directory(client, op["cwd"])
        if client == "claude":
            entry["type"] = "stdio"
        if "env_vars" in op:
            names = strings(op["env_vars"], VARIABLE)
            if client == "codex":
                entry["env_vars"] = names
            elif client == "claude" and project:
                entry["env"] = {name: "${" + name + "}" for name in names}
            else:
                raise Refused("use_client_authentication_for_this_scope")
    if "tools" in op:
        require(client != "claude", "claude_requires_native_tool_permissions")
        entry["enabled_tools" if client == "codex" else "enabledTools"] = strings(op["tools"], TOOL)
    return entry


def enabled(entry: dict) -> bool:
    return entry.get("enabled", True) is True and entry.get("disabled", False) is False


def server_summary(client: str, path: Path, name: str, entry: dict) -> dict[str, Any]:
    transport = "stdio" if "command" in entry else "http" if "url" in entry or "serverUrl" in entry else "other"
    return dict(name=name, transport=transport, enabledInFile=enabled(entry),
                revision=digest(client, str(path), name, entry))


def edit(client: str, old: dict | None, item: dict[str, Any], project: bool) -> dict | None:
    op = item["op"]
    require(op in ("add", "replace", "enable", "disable", "remove"), "unknown_action")
    if op in ("add", "replace"):
        entry = build_entry(client, item, project)
        if op == "add":
            require(old is None or old == entry, "server_exists_use_replace")
        else:
            if old is None:
                raise Refused("unknown_server")
            # Never silently drop a custom policy or forward an old secret to a new host.
            managed = {"url", "serverUrl", "type", "command", "args", "env_vars", "bearer_token_env_var", "cwd",
                       "enabled_tools", "enabledTools", "enabled", "disabled"}
            if client == "claude" and project:
                if isinstance(old.get("headers"), dict) and list(old["headers"]) == ["Authorization"] and re.fullmatch(
                        r"Bearer \$\{[A-Za-z_][A-Za-z_0-9]*\}", old["headers"]["Authorization"]):
                    managed.add("headers")
                if isinstance(old.get("env"), dict) and all(VARIABLE.fullmatch(k) and v == "${" + k + "}"
                                                          for k, v in old["env"].items()):
                    managed.add("env")
            require(old.keys() <= managed, "unmanaged_settings_use_native_client")
            for key in ("enabled", "disabled", "enabled_tools", "enabledTools"):
                if key in old and key not in entry:
                    entry[key] = old[key]
        return entry
    require(item.keys() == {"op", "name"}, "unexpected_action_fields")
    if op == "remove":
        return None
    if old is None:
        raise Refused("unknown_server")
    require(client != "claude", "use_claude_mcp_toggle_per_project")
    return dict(old, enabled=op == "enable") if client == "codex" else dict(old, disabled=op == "disable")


def gateway_options(entry: dict, vault: Path, *, previous: bool = False) -> dict[str, str]:
    """Only accept the isolated stdio launch format produced by Gateway client."""
    command, argv = entry.get("command"), entry.get("args")
    if not (isinstance(command, str) and Path(command).is_absolute() and isinstance(argv, list)
            and all(isinstance(s, str) for s in argv) and argv[:4] == SERVE):
        raise Refused("expected_gateway_command")
    if not previous:
        require(Path(command).is_file() and os.access(command, os.X_OK), "gateway_python_unavailable")
    options = dict(zip(argv[4::2], argv[5::2]))
    legacy = previous and "--vault" not in options
    expected = {"--environment", "--revision", "--home"}
    if not legacy:
        expected.add("--vault")
    require(len(argv) == 4 + 2 * len(expected) and options.keys() == expected
            and HEX.fullmatch(options["--revision"]) and IDENTIFIER.fullmatch(options["--environment"]),
            "expected_local_gateway_profile")
    if not legacy:
        require(options["--environment"] in ("daily", "investigation"), "expected_local_gateway_profile")
        route = Path(options["--vault"])
        require(route.is_absolute() and route.resolve() == vault, "different_gateway_vault")
    home = Path(options["--home"])
    require(home.is_absolute() and not home.resolve().is_relative_to(vault), "expected_private_gateway_home")
    return options


def direct_vault(entry: dict) -> Path | None:
    """Recognize the two installed entrypoints and their python -m equivalents."""
    cmd, argv = entry.get("command"), entry.get("args")
    if not isinstance(cmd, str) or not isinstance(argv, list) or not all(isinstance(s, str) for s in argv):
        return None
    executable = Path(cmd).stem if cmd.lower().endswith(".exe") else Path(cmd).name
    if executable == "uv":
        if argv[:2] == ["tool", "run"]:
            argv = argv[2:]
        elif argv[:1] == ["run"]:
            argv = argv[1:]
        else:
            return None
        if argv[:1] == ["--"]:
            argv = argv[1:]
        if not argv:
            return None
        executable, argv = Path(argv[0]).name.removesuffix(".exe"), argv[1:]
    if re.fullmatch(r"python[0-9.]*", executable):
        while argv and argv[0] in ("-I", "-B"):
            argv = argv[1:]
        if not argv or argv[0] not in ("-m", "-Im", "-IBm"):
            return None
        module = argv[1:2]
        executable = "second-brain" if module == ["second_brain"] else (
            "second-brain-mcp" if module == ["second_brain.mcp_server"] else "")
    if executable != "second-brain-mcp" and not (executable == "second-brain" and "mcp" in argv):
        return None
    paths = [arg[8:] for arg in argv if arg.startswith("--vault=")]
    paths.extend(value for flag, value in zip(argv, argv[1:]) if flag == "--vault")
    if len(paths) != 1 or not Path(paths[0]).is_absolute():
        return None
    return Path(paths[0]).resolve()


def switch_items(args: argparse.Namespace, servers: dict[str, dict], items: list) -> tuple[list[dict], dict]:
    vault = args.vault.expanduser().resolve()
    require(vault.is_dir(), "expected_vault_directory")
    require(len(items) == 1 and isinstance(items[0], dict) and items[0].get("name") == GATEWAY
            and items[0].get("op") in ("add", "replace")
            and items[0].keys() <= {"op", "name", "command", "args", "env_vars"}, "expected_gateway_change")
    options = gateway_options(items[0], vault)
    info = dict(profile=options["--environment"], lockRevision=options["--revision"],
                environmentVariables=items[0].get("env_vars", []))
    if GATEWAY in servers:
        old = gateway_options(servers[GATEWAY], vault, previous=True)
        if "--vault" not in old:
            require(items[0]["op"] == "replace" and old["--home"] == options["--home"],
                    "legacy_requires_replace_in_same_home")
        info.update(previousProfile=old["--environment"] if "--vault" in old else "legacy",
                    previousLockRevision=old["--revision"])
    updates = [dict(items[0], op="replace" if GATEWAY in servers else "add")]
    direct = args.direct or "second-brain"
    require(IDENTIFIER.fullmatch(direct) and direct != GATEWAY, "invalid_direct_name")
    for name, entry in servers.items():
        if name == GATEWAY:
            continue
        if name == direct:
            require(direct_vault(entry) == vault, "unverified_direct_vault")
            # Claude's per-project toggle lives outside .mcp.json. Remove only
            # this definition in the selected file and retain a full receipt.
            updates.append(dict(name=name, op="remove" if args.client == "claude" else "disable"))
        elif enabled(entry):
            argv = entry.get("args")
            require(direct_vault(entry) != vault and not (isinstance(argv, list) and argv[:4] == SERVE),
                    "other_direct_or_gateway_route")
    return updates, info


def instruction_review(vault: Path) -> dict[str, Any]:
    """Report clues for manual review without returning any instructions."""
    result = {}
    for name in ("AGENTS.md", "CLAUDE.md"):
        data = read_bytes(vault / name)
        result[name] = dict(present=data is not None, mentionsGateway=GATEWAY.encode() in (data or b""),
                            importsAgents=any(line.strip() in (b"@AGENTS.md", b"@./AGENTS.md")
                                              for line in (data or b"").splitlines()))
    return result


def preview(args: argparse.Namespace, path: Path, raw: bytes | None) -> tuple[bytes | None, list[dict]]:
    spec = document(args.spec)
    items = spec.get("changes")
    if set(spec) != {"changes"} or not isinstance(items, list) or not items:
        raise Refused("expected_changes")
    if args.action == "switch":
        items, profile = switch_items(args, client_config.servers(args.client, raw or b""), items)
    seen: set[str] = set()
    rows = []
    data = raw or b""
    for item in items:
        require(isinstance(item, dict) and isinstance(item.get("name"), str)
                and IDENTIFIER.fullmatch(item["name"]), "invalid_server_name")
        name = item["name"]
        require(name not in seen, "duplicate_change")
        seen.add(name)
        old = client_config.servers(args.client, data).get(name)
        entry = edit(args.client, old, item, args.project is not None)
        new_data = client_config.replace(args.client, data, name, entry)
        rows.append(dict(name=name, op=item["op"], changed=data != new_data,
                         before=server_summary(args.client, path, name, old) if old is not None else None,
                         after=server_summary(args.client, path, name, entry) if entry is not None else None))
        if args.action == "switch" and name == GATEWAY:
            require(rows[-1]["after"]["enabledInFile"], "gateway_disabled_in_file")
            rows[-1].update(profile)
        data = new_data
    return (raw if data == (raw or b"") else data), rows


def snapshot(data: bytes | None) -> str:
    return "absent" if data is None else hashlib.sha256(data).hexdigest()


def write_new(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise


@contextmanager
def locked(directory: Path, path: Path) -> Iterator[None]:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(directory.resolve() == directory and directory.is_dir(), "unsafe_backup_directory")
    if os.name == "posix":
        info = directory.stat()
        require(info.st_uid == os.getuid() and info.st_mode & 0o077 == 0, "private_backup_directory_required")
    lock = directory / (digest(str(path)) + ".lock")
    require(not lock.is_symlink(), "unsafe_configuration_lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0), 0o600)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and (
            os.name != "posix" or (info.st_uid == os.getuid() and not info.st_mode & 0o077)),
            "unsafe_configuration_lock")
        try:
            if os.name == "nt":
                import msvcrt
                if not info.st_size:
                    os.write(fd, b"0")
                os.lseek(fd, 0, os.SEEK_SET)
                getattr(msvcrt, "locking")(fd, getattr(msvcrt, "LK_NBLCK"), 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Refused("configuration_locked") from None
        yield
    finally:
        # Keep the inode stable for concurrent clients. The OS releases on exit.
        os.close(fd)


def commit(path: Path, before: bytes | None, after: bytes | None, state: Path) -> str:
    """Compare again under a per-file lock. Other clients need not honour our lock."""
    receipt = digest("undo", str(path), snapshot(before), snapshot(after))
    with locked(state, path):
        require(read_bytes(path) == before, "configuration_changed")
        backup = state / (receipt + ".bak")
        content = b"0" if before is None else b"1" + before
        previous = read_bytes(backup)
        if previous is None:
            write_new(backup, content)
        else:
            require(previous == content, "backup_changed")
        if after is None:
            require(read_bytes(path) == before, "configuration_changed")
            path.unlink()
        else:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            require(path.parent.resolve() == path.parent, "unsafe_path")
            fd, filename = tempfile.mkstemp(dir=path.parent, prefix=".brain-")
            tmp = Path(filename)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(after)
                    stream.flush()
                    os.fsync(stream.fileno())
                require(read_bytes(path) == before, "configuration_changed")
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
        require(read_bytes(path) == after, "write_verification_failed_check_client")
    return receipt


def changes(args: argparse.Namespace, path: Path, raw: bytes | None) -> dict[str, Any]:
    state = state_dir(args)
    if args.action == "rollback":
        require(HEX.fullmatch(args.receipt), "invalid_receipt")
        content = read_bytes(state / (args.receipt + ".bak"))
        if not content or (content != b"0" and content[:1] != b"1"):
            raise Refused("backup_unavailable")
        result = content[1:] if content[:1] == b"1" else None
        require(args.receipt == digest("undo", str(path), snapshot(result), snapshot(raw)),
                "wrong_scope_changed_backup_or_stale_rollback")
        was = client_config.servers(args.client, raw or b"")
        now = client_config.servers(args.client, result or b"")
        rows = [dict(name=name, op="restore") for name in sorted(was.keys() | now.keys())
                if was.get(name) != now.get(name)]
    else:
        result, rows = preview(args, path, raw)
    plan = digest("plan", args.client, str(path), snapshot(raw), snapshot(result), rows)
    if args.action == "switch":
        # A client file can stay byte-identical while a copied vault replaces
        # the reviewed directory or a symlink points at a different vault.
        vault = args.vault.expanduser().resolve(strict=True)
        identity = vault.stat()
        plan = digest("switch", plan, str(vault), identity.st_dev, identity.st_ino)
    response = dict(changes=rows, plan=plan, changed=raw != result, applied=False)
    if args.action == "switch":
        response.update(instructionReview=instruction_review(vault),
                        otherScopesVerified=False, applicationVerified=False)
    if args.plan is not None:
        require(args.plan == plan, "stale_or_wrong_plan")
        if raw != result:
            receipt = commit(path, raw, result, state)
            response.update(applied=True, receipt=receipt, reloadRequired=True)
    return response


def tool_allowed(client: str, server: dict, tool: str) -> bool:
    allow = server.get("enabled_tools" if client == "codex" else "enabledTools")
    deny = server.get("disabled_tools" if client == "codex" else "disabledTools", [])
    return ((allow is None or isinstance(allow, list) and tool in allow)
            and isinstance(deny, list) and tool not in deny)


def check_profile(args: argparse.Namespace, path: Path, servers: dict) -> dict[str, Any]:
    """Cross-check a private profile against this exact scope and redacted catalog."""
    profile = document(args.profile)
    exported = document(args.catalog)
    checked = catalog.check(profile, exported, args.environment)
    if "reason" in checked:
        return checked
    bindings = profile.get("bindings", {})
    require(isinstance(bindings, dict), "invalid_bindings")
    for key, status in checked["operations"].items():
        spec = profile["operations"][key]
        page = exported.get(spec["source"])
        revision = page.get("serverRevision") if isinstance(page, dict) else None
        status["catalogOrigin"] = "bound" if revision is not None else "external"
        binding = bindings.get(spec["source"], {})
        require(isinstance(binding, dict), "invalid_binding")
        name = binding.get("server")
        server = servers.get(name)
        if not name or not binding.get("revision"):
            reason = "unbound_source"
        elif not server:
            reason = "missing_server"
        else:
            summary = server_summary(args.client, path, name, server)
            if not summary["enabledInFile"]:
                reason = "disabled_server"
            elif not tool_allowed(args.client, server, spec["tool"]):
                reason = "tool_blocked"
            elif summary["revision"] != binding["revision"]:
                reason = "changed_server"
            elif revision is not None and revision != summary["revision"]:
                reason = "stale_catalog"
            else:
                reason = "matched"
        status["binding"] = reason
        if reason != "matched":
            checked["complete"] = False
    return checked


def discover(args: argparse.Namespace, path: Path, servers: dict) -> dict[str, Any]:
    """Explicit local opt-in only. Never invoke a tool or replay arbitrary client options."""
    entry = servers.get(args.server)
    if not entry or not TOOL.fullmatch(args.source):
        raise Refused("unknown_server_or_invalid_source")
    summary = server_summary(args.client, path, args.server, entry)
    require(args.revision == summary["revision"] and summary["enabledInFile"], "disabled_or_changed_server")
    require(summary["transport"] == "stdio" and entry.get("type", "stdio") == "stdio",
            "use_client_catalog_for_this_transport")
    require(entry.keys() <= {"command", "args", "type", "enabled", "disabled", "env", "env_vars", "cwd",
                             "enabled_tools", "disabled_tools", "enabledTools", "disabledTools"},
            "use_client_catalog_for_custom_settings")
    output = args.output.parent.resolve() / args.output.name
    require(output.parent.is_dir() and not output.exists() and not output.is_symlink()
            and (args.project is None or not output.is_relative_to(args.project.expanduser().resolve())),
            "new_private_catalog_outside_project_required")
    names = entry.get("env_vars", [])
    if "env" in entry:
        env = entry["env"]
        require(args.client == "claude" and args.project and isinstance(env, dict)
                and all(v == "${" + k + "}" for k, v in env.items()), "use_client_catalog_for_custom_environment")
        names = list(env)
    if names:
        names = strings(names, VARIABLE)
    require(all(os.environ.get(k) for k in names), "missing_stdio_environment")
    cmd, argv = entry["command"], entry.get("args", [])
    require(isinstance(cmd, str) and Path(cmd).is_absolute() and isinstance(argv, list)
            and all(isinstance(s, str) and "${" not in s for s in [cmd, *argv]), "use_absolute_literal_stdio_command")
    require("cwd" in entry or args.project is not None, "use_client_catalog_for_unknown_working_directory")
    cwd = (working_directory(args.client, entry["cwd"]) if "cwd" in entry
           else str(args.project.expanduser().resolve()))
    page = catalog.discover_stdio(cmd, argv, {k: os.environ[k] for k in names}, cwd=cwd)
    page["tools"] = [t for t in page["tools"] if tool_allowed(args.client, entry, t["name"])]
    page["serverRevision"] = summary["revision"]
    require(client_config.servers(args.client, read_bytes(path) or b"").get(args.server) == entry, "server_changed")
    data = {args.source: page}
    write_new(output, (json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n").encode())
    return dict(toolCount=len(page["tools"]), revision=summary["revision"], source=args.source)


def execute(args: argparse.Namespace) -> dict[str, Any]:
    path = target(args)
    if args.client == "codex" and sys.version_info < (3, 11):
        raise Refused("codex_requires_python_3_11_or_later")
    raw = read_bytes(path)
    require(raw != b"" or args.client == "codex", "existing_json_file_is_empty")
    servers = client_config.servers(args.client, raw or b"")
    if args.action == "list":
        details = dict(servers=[server_summary(args.client, path, key, servers[key]) for key in sorted(servers)])
    elif args.action == "check":
        details = check_profile(args, path, servers)
    elif args.action == "discover":
        details = discover(args, path, servers)
    else:
        details = changes(args, path, raw)
    return dict(client=args.client, scope="project" if args.project else "user", config=str(path), **details)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--client", choices=sorted(PROJECT), required=True)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--project", type=Path)
    scope.add_argument("--user", action="store_true")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("list")
    switch = commands.add_parser("switch", allow_abbrev=False,
                                 help="Plan one Gateway entry and retirement of the direct MCP in this file")
    switch.add_argument("spec", type=Path, help="Private file emitted by second-brain-gateway client")
    switch.add_argument("--vault", type=Path, required=True)
    switch.add_argument("--direct", help="Direct MCP server name, defaults to second-brain")
    switch.add_argument("--plan", help="Apply the preview digest, otherwise only show the plan")
    for name in ("plan", "apply"):
        edit_cmd = commands.add_parser(name, allow_abbrev=False)
        edit_cmd.add_argument("spec", type=Path)
        edit_cmd.set_defaults(plan=None)
        if name == "apply":
            edit_cmd.add_argument("--plan", required=True)
    rollback = commands.add_parser("rollback", allow_abbrev=False)
    rollback.add_argument("receipt")
    rollback.add_argument("--plan", help="Without the preview digest only show the rollback plan")
    check = commands.add_parser("check")
    check.add_argument("profile", type=Path)
    check.add_argument("catalog", type=Path)
    check.add_argument("--environment", required=True)
    live = commands.add_parser("discover", allow_abbrev=False)
    live.add_argument("--server", required=True)
    live.add_argument("--revision", required=True)
    live.add_argument("--source", required=True)
    live.add_argument("--output", type=Path, required=True)
    live.add_argument("--allow-stdio", action="store_true", required=True,
                      help="Start this trusted executable to request its catalog")
    args = parser.parse_args()
    try:
        result = execute(args)
    except Refused as exc:
        print(json.dumps(dict(error=str(exc))), file=sys.stderr)
        return 2
    except (OSError, RuntimeError, TypeError, ValueError, KeyError, OverflowError, RecursionError):
        print('{"error":"invalid_input_unsupported_config_or_io_failure"}', file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("complete", True) else 1


if __name__ == "__main__":
    sys.exit(main())

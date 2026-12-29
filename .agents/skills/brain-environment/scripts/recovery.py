"""Transactional multi-file journal, ordered apply, crash recovery, and rollback."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from typing import Any, Callable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))
import client_adapters
from client_adapters import (
    AGENT_NAME_RE,
    FORBIDDEN_AGENTS,
    GATEWAY_NAME_RE,
    HEX64_RE,
    MAX_ARTIFACT_BYTES,
    MAX_ARTIFACTS,
    MAX_MAIN_CONFIG_BYTES,
    Refused,
    digest,
    edit_antigravity_hooks_json,
    gateway_details,
    read_checked_bytes,
    render_antigravity_hook,
    require,
    safe_rel_path,
    snapshot,
    unique_pairs,
    validate_claude_agent_md,
    validate_codex_agent_toml,
)
import client_config


@dataclass(frozen=True)
class FileMutation:
    path: Path
    before: bytes | None
    after: bytes | None
    role: str  # "restriction" or "config"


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


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(path.parent.resolve() == path.parent, "unsafe_path")
    fd, filename = tempfile.mkstemp(dir=path.parent, prefix=".brain-")
    tmp = Path(filename)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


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
        os.close(fd)


def _scope_journal_path(state: Path, client: str, scope_key: str) -> Path:
    return state / (digest("journal", client, scope_key) + ".journal.json")


def _blob_path(state: Path, content: bytes | None, suffix: str) -> tuple[str, bytes]:
    raw = b"0" if content is None else b"1" + content
    name = hashlib.sha256(raw).hexdigest() + suffix
    return name, raw


def _ensure_blob(path: Path, raw: bytes) -> None:
    existing = read_checked_bytes(path)
    if existing is None:
        write_new(path, raw)
    else:
        require(existing == raw, "backup_changed")


def _read_blob(state: Path, name: str, expected_sha: str) -> bytes | None:
    raw = read_checked_bytes(state / name)
    if raw is None or (raw != b"0" and raw[:1] != b"1"):
        raise Refused("backup_unavailable")
    data = raw[1:] if raw[:1] == b"1" else None
    require(snapshot(data) == expected_sha, "backup_changed")
    return data


def _apply_step(path: Path, expected_current: bytes | None, target: bytes | None, *, root: Path | None = None) -> None:
    require(read_checked_bytes(path, root=root) == expected_current, "configuration_changed")
    if target is None:
        if path.exists():
            path.unlink()
    else:
        if root is not None:
            rel = path.relative_to(root)
            cur = root
            for part in rel.parts[:-1]:
                cur = cur / part
                if cur.exists() or cur.is_symlink():
                    require(not cur.is_symlink() and cur.is_dir(), "unsafe_path")
                else:
                    cur.mkdir(mode=0o700)
        write_atomic(path, target)
    require(read_checked_bytes(path, root=root) == target, "write_verification_failed_check_client")


def recover_scope(state: Path, client: str, scope_key: str, *, root: Path | None = None) -> dict[str, Any] | None:
    """Inspect any incomplete journal for this scope. Close access first; halt on manual edit."""
    journal_path = _scope_journal_path(state, client, scope_key)
    raw = read_checked_bytes(journal_path)
    if raw is None:
        return None
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs)
    require(isinstance(doc, dict) and doc.get("client") == client and doc.get("scopeKey") == scope_key,
            "recovery_conflict")
    if doc.get("status") != "in_progress":
        journal_path.unlink(missing_ok=True)
        return None
    steps = doc.get("steps")
    require(isinstance(steps, list) and bool(steps), "recovery_conflict")
    assert isinstance(steps, list)
    direction = doc.get("direction", "apply")
    resolved: list[tuple[Path, bytes | None, bytes | None, bytes | None, str]] = []
    for step in steps:
        require(isinstance(step, dict), "recovery_conflict")
        fpath = Path(step["path"])
        before_data = _read_blob(state, step["beforeBackup"], step["beforeSha"])
        after_data = _read_blob(state, step["afterBackup"], step["afterSha"])
        current = read_checked_bytes(fpath, root=root)
        cur_sha = snapshot(current)
        if cur_sha not in (step["beforeSha"], step["afterSha"]):
            raise Refused("recovery_conflict")
        target = before_data if direction == "apply" else after_data
        resolved.append((fpath, current, target, before_data, step["role"]))
    # Close access first: restore "config" entries before "restriction" entries.
    ordered = sorted(resolved, key=lambda item: 0 if item[4] == "config" else 1)
    for fpath, current, target, _, _ in ordered:
        if current != target:
            _apply_step(fpath, current, target, root=root)
    for fpath, _, target, _, _ in ordered:
        require(read_checked_bytes(fpath, root=root) == target, "recovery_conflict")
    journal_path.unlink(missing_ok=True)
    return {"direction": direction, "steps": steps}


def check_incomplete_journal_conflict(state: Path, client: str, scope_key: str, *, root: Path | None = None) -> None:
    """Read-only check: if an incomplete journal exists and a manual edit broke pre/post state, halt."""
    journal_path = _scope_journal_path(state, client, scope_key)
    raw = read_checked_bytes(journal_path)
    if raw is None:
        return
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs)
    if not isinstance(doc, dict) or doc.get("status") != "in_progress":
        return
    require(doc.get("client") == client and doc.get("scopeKey") == scope_key, "recovery_conflict")
    steps = doc.get("steps")
    if not isinstance(steps, list) or not steps:
        raise Refused("recovery_conflict")
    for step in steps:
        require(isinstance(step, dict), "recovery_conflict")
        _read_blob(state, step["beforeBackup"], step["beforeSha"])
        _read_blob(state, step["afterBackup"], step["afterSha"])
        cur_sha = snapshot(read_checked_bytes(Path(step["path"]), root=root))
        if cur_sha not in (step["beforeSha"], step["afterSha"]):
            raise Refused("recovery_conflict")


def _ordered_mutations(mutations: list[FileMutation], *, close_first: bool) -> list[FileMutation]:
    if close_first:
        return sorted(mutations, key=lambda m: 0 if m.role == "config" else 1)
    return sorted(mutations, key=lambda m: 0 if m.role == "restriction" else 1)


def is_closing_operation(rows: list[dict[str, Any]]) -> bool:
    return any(row.get("op") in ("remove", "disable") for row in rows if "name" in row) and not any(
        row.get("op") in ("add", "replace", "enable") for row in rows if "name" in row
    )


def commit_mutations(
    client: str,
    scope_key: str,
    mutations: list[FileMutation],
    state: Path,
    *,
    root: Path | None = None,
    is_rollback: bool = False,
    closing: bool = False,
    on_step: Callable[[int, FileMutation], None] | None = None,
) -> str:
    changed = [m for m in mutations if m.before != m.after]
    require(bool(changed), "nothing_to_apply")
    # Preserve single-file legacy .bak receipt format for pure single-file main config edits.
    if len(changed) == 1 and changed[0].role == "config" and str(changed[0].path) == scope_key:
        m = changed[0]
        receipt = digest("undo", str(m.path), snapshot(m.before), snapshot(m.after))
        with locked(state, Path(scope_key)):
            recover_scope(state, client, scope_key, root=root)
            require(read_checked_bytes(m.path, root=root) == m.before, "configuration_changed")
            if not is_rollback:
                content = b"0" if m.before is None else b"1" + m.before
                _ensure_blob(state / (receipt + ".bak"), content)
            _apply_step(m.path, m.before, m.after, root=root)
        return receipt

    ordered = _ordered_mutations(changed, close_first=(is_rollback or closing))
    receipt = digest("undo-set", client, scope_key,
                     [[str(m.path), snapshot(m.before), snapshot(m.after)] for m in ordered])
    with locked(state, Path(scope_key)):
        recover_scope(state, client, scope_key, root=root)
        for m in ordered:
            require(read_checked_bytes(m.path, root=root) == m.before, "configuration_changed")
        steps: list[dict[str, str]] = []
        for m in ordered:
            b_name, b_raw = _blob_path(state, m.before, ".bak")
            a_name, a_raw = _blob_path(state, m.after, ".post")
            _ensure_blob(state / b_name, b_raw)
            _ensure_blob(state / a_name, a_raw)
            steps.append({"path": str(m.path), "role": m.role, "beforeSha": snapshot(m.before),
                          "afterSha": snapshot(m.after), "beforeBackup": b_name, "afterBackup": a_name})
        journal_path = _scope_journal_path(state, client, scope_key)
        journal_doc = {"schemaVersion": 1, "status": "in_progress",
                       "direction": "rollback" if is_rollback else "apply",
                       "client": client, "scopeKey": scope_key, "receipt": receipt, "steps": steps}
        write_atomic(journal_path, (json.dumps(journal_doc, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8"))
        for idx, m in enumerate(ordered):
            _apply_step(m.path, m.before, m.after, root=root)
            if on_step is not None:
                on_step(idx, m)
        for m in ordered:
            require(read_checked_bytes(m.path, root=root) == m.after, "write_verification_failed_check_client")
        receipt_doc = {"schemaVersion": 1, "client": client, "scopeKey": scope_key, "receipt": receipt, "steps": steps}
        receipt_bytes = (json.dumps(receipt_doc, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        receipt_path = state / (receipt + ".receipt.json")
        existing_receipt = read_checked_bytes(receipt_path)
        if existing_receipt is None:
            write_new(receipt_path, receipt_bytes)
        else:
            require(existing_receipt == receipt_bytes, "backup_changed")
        journal_path.unlink(missing_ok=True)
    return receipt


def plan_digest(
    client: str,
    scope_key: str,
    state: Path,
    mutations: list[FileMutation],
    rows: list[dict[str, Any]],
    meta: dict[str, Any],
) -> str:
    resolved_state = state.resolve()
    file_sig = [[str(m.path), m.role, snapshot(m.before), snapshot(m.after)] for m in mutations]
    return digest("plan-v2", client, scope_key, str(resolved_state), file_sig, rows, meta)


def rollback_preview(
    client: str, scope_key: str, state: Path, receipt: str,
    main_path: Path, main_raw: bytes | None, project_root: Path | None,
) -> tuple[list[FileMutation], list[dict[str, Any]], bool]:
    require(HEX64_RE.fullmatch(receipt), "invalid_receipt")
    multi = read_checked_bytes(state / (receipt + ".receipt.json"))
    if multi is not None:
        doc = json.loads(multi.decode("utf-8"), object_pairs_hook=unique_pairs)
        require(isinstance(doc, dict) and doc.get("client") == client and doc.get("scopeKey") == scope_key
                and doc.get("receipt") == receipt, "wrong_scope_changed_backup_or_stale_rollback")
        steps = doc.get("steps")
        require(isinstance(steps, list) and bool(steps), "backup_unavailable")
        mutations: list[FileMutation] = []
        rows: list[dict[str, Any]] = []
        for step in steps:
            fpath = Path(step["path"])
            require(fpath.is_relative_to(project_root) if project_root is not None else fpath == main_path,
                    "wrong_scope_changed_backup_or_stale_rollback")
            current = read_checked_bytes(fpath, root=project_root)
            require(snapshot(current) == step["afterSha"], "wrong_scope_changed_backup_or_stale_rollback")
            original = _read_blob(state, step["beforeBackup"], step["beforeSha"])
            mutations.append(FileMutation(fpath, current, original, step["role"]))
            label = fpath.relative_to(project_root).as_posix() if project_root is not None else fpath.name
            rows.append({"path": label, "op": "delete" if original is None else "restore"})
        return mutations, rows, True
    content = read_checked_bytes(state / (receipt + ".bak"))
    if not content or (content != b"0" and content[:1] != b"1"):
        raise Refused("backup_unavailable")
    result = content[1:] if content[:1] == b"1" else None
    require(receipt == digest("undo", str(main_path), snapshot(result), snapshot(main_raw)),
            "wrong_scope_changed_backup_or_stale_rollback")
    was = client_config.servers(client, main_raw or b"")
    now = client_config.servers(client, result or b"")
    rows = [{"name": name, "op": "restore"} for name in sorted(was.keys() | now.keys()) if was.get(name) != now.get(name)]
    return [FileMutation(main_path, main_raw, result, "config")], rows, False


def recovered_rollback_preview(
    client: str, scope_key: str, state: Path, receipt: str,
    main_path: Path, project_root: Path | None, recovered: dict[str, Any],
) -> tuple[list[FileMutation], list[dict[str, Any]]]:
    """Verify post-recovery disk state matches receipt pre-images and reconstruct exact rollback plan."""
    require(HEX64_RE.fullmatch(receipt), "invalid_receipt")
    multi = read_checked_bytes(state / (receipt + ".receipt.json"))
    require(multi is not None, "wrong_scope_changed_backup_or_stale_rollback")
    assert multi is not None
    doc = json.loads(multi.decode("utf-8"), object_pairs_hook=unique_pairs)
    require(isinstance(doc, dict) and doc.get("client") == client and doc.get("scopeKey") == scope_key
            and doc.get("receipt") == receipt, "wrong_scope_changed_backup_or_stale_rollback")
    steps = doc.get("steps")
    require(isinstance(steps, list) and bool(steps), "backup_unavailable")
    rec_steps = {(s["path"], s["afterSha"]) for s in recovered.get("steps", [])}
    exp_steps = {(s["path"], s["beforeSha"]) for s in steps}
    require(rec_steps == exp_steps, "wrong_scope_changed_backup_or_stale_rollback")
    mutations: list[FileMutation] = []
    rows: list[dict[str, Any]] = []
    for step in steps:
        fpath = Path(step["path"])
        require(fpath.is_relative_to(project_root) if project_root is not None else fpath == main_path,
                "wrong_scope_changed_backup_or_stale_rollback")
        current = read_checked_bytes(fpath, root=project_root)
        require(snapshot(current) == step["beforeSha"], "wrong_scope_changed_backup_or_stale_rollback")
        original = _read_blob(state, step["beforeBackup"], step["beforeSha"])
        post = _read_blob(state, step["afterBackup"], step["afterSha"])
        mutations.append(FileMutation(fpath, post, original, step["role"]))
        label = fpath.relative_to(project_root).as_posix() if project_root is not None else fpath.name
        rows.append({"path": label, "op": "delete" if original is None else "restore"})
    return mutations, rows


def build_extended_mutations(
    client: str,
    project_root: Path | None,
    main_path: Path,
    main_raw: bytes | None,
    spec: dict[str, Any],
    edit_fn: Callable[[str, dict | None, dict[str, Any], bool, bool], dict | None],
) -> tuple[list[FileMutation], list[dict[str, Any]], dict[str, Any]]:
    meta = client_adapters.validate_plan_spec(client, project_root, spec)
    allow_ag_env = meta["allow_antigravity_env"]
    data = main_raw or b""
    seen_servers: set[str] = set()
    rows: list[dict[str, Any]] = []
    gw_servers: dict[str, dict[str, Any]] = {}
    for item in spec["changes"]:
        require(isinstance(item, dict) and isinstance(item.get("name"), str)
                and client_adapters.TOOL_RE.fullmatch(item["name"]), "invalid_server_name")
        name = item["name"]
        require(name not in seen_servers, "duplicate_change")
        seen_servers.add(name)
        old = client_config.servers(client, data).get(name)
        entry = edit_fn(client, old, item, project_root is not None, allow_ag_env)
        new_data = client_config.replace(client, data, name, entry)
        row: dict[str, Any] = {
            "name": name, "op": item["op"], "changed": data != new_data,
            "before": {"revision": digest(client, str(main_path), name, old)} if old is not None else None,
            "after": {"revision": digest(client, str(main_path), name, entry)} if entry is not None else None,
        }
        if entry is not None and item["op"] != "disable":
            details = gateway_details(name, entry)
            row.update(details)
            if details:
                gw_servers[name] = entry
        rows.append(row)
        data = new_data

    # Codex agentRoles[] in .codex/config.toml
    role_meta: dict[str, dict[str, Any]] = {}
    seen_roles: set[str] = set()
    for role_item in spec.get("agentRoles", []):
        require(isinstance(role_item, dict) and role_item.get("op") in ("add", "replace", "remove"), "invalid_agent_role")
        rname = role_item.get("name")
        require(isinstance(rname, str) and AGENT_NAME_RE.fullmatch(rname) and rname.lower() not in FORBIDDEN_AGENTS,
                "invalid_agent_name")
        require(rname not in seen_roles, "duplicate_agent_role")
        seen_roles.add(rname)
        existing_roles = client_config.section_entries("codex", data, "agents")
        old_role = existing_roles.get(rname)
        rop = role_item["op"]
        if rop == "remove":
            require(role_item.keys() <= {"op", "name", "description", "config_file"}, "invalid_agent_role")
            new_role = None
        else:
            require(role_item.keys() == {"op", "name", "description", "config_file"}, "invalid_agent_role")
            desc, cfg_file = role_item["description"], role_item["config_file"]
            require(isinstance(desc, str) and bool(desc.strip()) and cfg_file == f"agents/{rname}.toml",
                    "invalid_agent_role")
            new_role = {"description": desc, "config_file": cfg_file}
            if old_role is not None:
                require(old_role.keys() <= {"description", "config_file"}, "unmanaged_settings_use_native_client")
                if rop == "add":
                    require(old_role == new_role, "role_exists_use_replace")
            elif rop == "replace":
                raise Refused("unknown_role")
            role_meta[rname] = new_role
        new_data = client_config.replace_section("codex", data, "agents", rname, new_role)
        rows.append({"agentRole": rname, "op": rop, "changed": data != new_data})
        data = new_data

    mutations: list[FileMutation] = []
    if data != (main_raw or b""):
        mutations.append(FileMutation(main_path, main_raw, data if data else None, "config"))

    if project_root is not None:
        files_mutations, file_rows = _process_files(
            client, project_root, spec.get("files", []), data, gw_servers, role_meta,
        )
        mutations.extend(files_mutations)
        rows.extend(file_rows)
        if client == "codex":
            planned_files = {r["path"] for r in file_rows if r.get("op") in ("add", "replace")}
            for rname, rcfg in role_meta.items():
                rel_toml = f".codex/{rcfg['config_file']}"
                if rel_toml not in planned_files:
                    disk = read_checked_bytes(project_root / rel_toml, max_bytes=MAX_ARTIFACT_BYTES, root=project_root)
                    require(disk is not None, "missing_codex_agent_file")
                    assert disk is not None
                    parsed = validate_codex_agent_toml(rel_toml, disk)
                    require(parsed["description"] == rcfg["description"], "inconsistent_agent_role")

    plan_meta = {
        "mode": meta["mode"],
        "client": spec.get("client"),
        "isolation": meta["isolation"],
        "warnings": spec.get("warnings", []),
    }
    return mutations, rows, plan_meta


def _process_files(
    client: str,
    project_root: Path,
    files_list: list[dict[str, Any]],
    main_after_bytes: bytes,
    gw_servers: dict[str, dict[str, Any]],
    role_meta: dict[str, dict[str, Any]],
) -> tuple[list[FileMutation], list[dict[str, Any]]]:
    mutations: list[FileMutation] = []
    rows: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    hooks_json_path = project_root / ".agents" / "hooks.json"
    hooks_before = read_checked_bytes(hooks_json_path, max_bytes=MAX_ARTIFACT_BYTES, root=project_root) if client == "antigravity" else None
    hooks_cur = hooks_before
    hooks_touched = False

    # Count existing + new artifacts per client
    existing_count = _count_client_artifacts(client, project_root)
    new_adds = 0
    for item in files_list:
        require(isinstance(item, dict) and item.get("op") in ("add", "replace", "remove"), "invalid_artifact_item")
        rel = safe_rel_path(item.get("path")).as_posix()
        require(rel.casefold() not in seen_paths, "duplicate_artifact_path")
        seen_paths.add(rel.casefold())
        _check_artifact_allowlist(client, rel)
        target_path = project_root / rel
        before = read_checked_bytes(target_path, max_bytes=MAX_ARTIFACT_BYTES, root=project_root)
        if before is None and item["op"] != "remove":
            new_adds += 1
        require(existing_count + new_adds <= MAX_ARTIFACTS, "too_many_artifacts")
        if "expectedSha256" in item:
            require(item["expectedSha256"] == snapshot(before), "stale_artifact_preimage")
        if item["op"] == "remove":
            require(item.keys() <= {"path", "op", "expectedSha256"}, "invalid_artifact_item")
            after: bytes | None = None
        else:
            require({"path", "op", "content", "sha256"} <= item.keys() <= {"path", "op", "content", "sha256", "expectedSha256"},
                    "invalid_artifact_item")
            require(isinstance(item["content"], str) and isinstance(item["sha256"], str)
                    and HEX64_RE.fullmatch(item["sha256"]), "invalid_artifact_item")
            after = item["content"].encode("utf-8")
            require(len(after) <= MAX_ARTIFACT_BYTES, "file_too_large")
            require(hashlib.sha256(after).hexdigest() == item["sha256"], "artifact_sha256_mismatch")
            if item["op"] == "add" and before is not None:
                require(before == after, "file_exists_use_replace")
            if item["op"] == "replace":
                require(before is not None, "unknown_file")

        extra_row, hooks_cur, touched = _validate_and_track_artifact(
            client, rel, item["op"], after, main_after_bytes, gw_servers, role_meta, hooks_cur,
        )
        if touched:
            hooks_touched = True
        mutations.append(FileMutation(target_path, before, after, "restriction"))
        rows.append({"path": rel, "op": item["op"], "changed": before != after,
                     "beforeSha": snapshot(before), "afterSha": snapshot(after), **extra_row})

    if client == "antigravity" and hooks_touched and hooks_cur != hooks_before:
        mutations.append(FileMutation(hooks_json_path, hooks_before, hooks_cur, "restriction"))
        rows.append({"path": ".agents/hooks.json", "op": "remove" if hooks_cur is None else "replace",
                     "changed": True, "beforeSha": snapshot(hooks_before), "afterSha": snapshot(hooks_cur)})
    return mutations, rows


def _count_client_artifacts(client: str, project_root: Path) -> int:
    dirs = {
        "claude": [project_root / ".claude" / "agents"],
        "codex": [project_root / ".codex" / "agents"],
        "antigravity": [project_root / ".agents" / "hooks", project_root / ".agents" / "subagents"],
    }[client]
    total = 0
    for d in dirs:
        if d.is_symlink():
            raise Refused("unsafe_path")
        if d.is_dir():
            total += sum(1 for p in d.iterdir() if p.is_file() or p.is_symlink())
    return total


def _check_artifact_allowlist(client: str, rel: str) -> None:
    if client == "claude":
        require(client_adapters.CLAUDE_AGENT_RE.fullmatch(rel), "unsafe_artifact_path")
    elif client == "codex":
        require(client_adapters.CODEX_AGENT_RE.fullmatch(rel), "unsafe_artifact_path")
    else:
        require(client_adapters.AG_HOOK_RE.fullmatch(rel) or client_adapters.AG_SUBAGENT_RE.fullmatch(rel),
                "unsafe_artifact_path")


def _validate_and_track_artifact(
    client: str,
    rel: str,
    op: str,
    after: bytes | None,
    main_after_bytes: bytes,
    gw_servers: dict[str, dict[str, Any]],
    role_meta: dict[str, dict[str, Any]],
    hooks_cur: bytes | None,
) -> tuple[dict[str, Any], bytes | None, bool]:
    if client == "claude":
        if after is None:
            return {}, hooks_cur, False
        info = validate_claude_agent_md(rel, after)
        return info["gateway"], hooks_cur, False

    if client == "codex":
        if after is None:
            return {}, hooks_cur, False
        parsed = validate_codex_agent_toml(rel, after)
        name = parsed["name"]
        if name in role_meta:
            require(role_meta[name]["description"] == parsed["description"], "inconsistent_agent_role")
        else:
            existing = client_config.section_entries("codex", main_after_bytes, "agents").get(name)
            if existing is not None:
                if "developer_instructions" in existing:
                    require(existing.get("developer_instructions") == parsed["developer_instructions"],
                            "inconsistent_agent_role")
                if "config_file" in existing:
                    require(existing["config_file"] == f"agents/{name}.toml", "inconsistent_agent_role")
        return {}, hooks_cur, False

    # Antigravity
    m_hook = client_adapters.AG_HOOK_RE.fullmatch(rel)
    if m_hook:
        agent_name = m_hook.group(1)
        require(agent_name.lower() not in FORBIDDEN_AGENTS, "invalid_agent_name")
        if op == "remove":
            next_hooks = edit_antigravity_hooks_json(hooks_cur, agent_name=agent_name, server_name=None,
                                                      python_cmd=None, remove=True)
            return {}, next_hooks, True
        assert after is not None
        srv_name, entry = _resolve_antigravity_server(main_after_bytes, gw_servers)
        tools = entry.get("enabledTools")
        require(isinstance(tools, list) and bool(tools)
                and all(isinstance(t, str) and client_adapters.TOOL_RE.fullmatch(t) for t in tools),
                "antigravity_subagent_requires_enabled_tools")
        assert isinstance(tools, list)
        expected_hook = render_antigravity_hook(srv_name, agent_name, tools)
        require(after == expected_hook, "tampered_hook_template")
        next_hooks = edit_antigravity_hooks_json(hooks_cur, agent_name=agent_name, server_name=srv_name,
                                                  python_cmd=entry["command"], remove=False)
        return {}, next_hooks, True

    m_sub = client_adapters.AG_SUBAGENT_RE.fullmatch(rel)
    assert m_sub is not None
    agent_name = m_sub.group(1)
    require(agent_name.lower() not in FORBIDDEN_AGENTS, "invalid_agent_name")
    if after is not None:
        doc = json.loads(after.decode("utf-8"), object_pairs_hook=unique_pairs)
        json.dumps(doc, allow_nan=False)
        require(isinstance(doc, dict), "invalid_antigravity_subagent")
        if "name" in doc:
            require(doc["name"] == agent_name, "invalid_antigravity_subagent")
        if "server" in doc:
            require(isinstance(doc["server"], str) and GATEWAY_NAME_RE.fullmatch(doc["server"]),
                    "invalid_antigravity_subagent")
    return {}, hooks_cur, False


def _resolve_antigravity_server(
    main_after_bytes: bytes, gw_servers: dict[str, dict[str, Any]],
) -> tuple[str, dict[str, Any]]:
    if len(gw_servers) == 1:
        return next(iter(gw_servers.items()))
    all_servers = client_config.servers("antigravity", main_after_bytes)
    active = {k: v for k, v in all_servers.items() if GATEWAY_NAME_RE.fullmatch(k) and v.get("disabled") is not True}
    require(len(active) == 1, "ambiguous_gateway_server_for_hook")
    return next(iter(active.items()))

"""Fail-closed schedule and egress policy (Settings/Schedule.md)."""
from __future__ import annotations

from contextlib import suppress
import hashlib, json, re
from pathlib import Path, PurePosixPath
from typing import Any, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from ..core import storage

Row = dict[str, Any]
SCHEDULE_POLICY_PATH, SCHEDULE_POLICY_TYPE, SCHEDULE_SCHEMA_VERSION = "Settings/Schedule.md", "schedule_policy", 1
EGRESS_MODES, SCHEDULE_JOBS, _JOB_PERIODS = ("local_only", "opt_in"), ("health-check", "weekly-review", "nightly-inbox"), frozenset({"day", "week"})

def default_schedule_policy() -> Row:
    return {"schema_version": SCHEDULE_SCHEMA_VERSION, "type": SCHEDULE_POLICY_TYPE, "policy_version": 1,
            "egress_mode": "local_only", "timezone": "UTC", "allow_general_inbox": False, "tagged_sources": [], "opt_in_recipients": [],
            "jobs": {"health-check": {"enabled": True, "include_links": False, "period": "day", "allow_external": False},
                     "weekly-review": {"enabled": True, "period": "week", "allow_external": False},
                     "nightly-inbox": {"enabled": True, "period": "day", "allow_external": False}}}

_SCHEDULE_TOP_KEYS = frozenset(default_schedule_policy())

def _need(ok: bool, err: str) -> None:
    if not ok:
        raise ValueError(err)

def _check_str(val: Any, limit: int, err: str) -> str:
    if not isinstance(val, str) or not val.strip() or len(val) > limit or "\0" in val or val.splitlines() != [val]:
        raise ValueError(err)
    return val.strip()

def _validate_str_list(raw: Any, err: str, max_len: int, *, as_path: bool = False) -> list[str]:
    if not isinstance(raw, list):
        raise ValueError(err)
    out: list[str] = []
    for item in raw:
        clean = _check_str(item, max_len, err)
        if as_path:
            rel = PurePosixPath(clean := clean.replace("\\", "/").removeprefix("./"))
            _need(bool(clean) and not rel.is_absolute() and ".." not in rel.parts and not any(p.startswith(".") for p in rel.parts), err)
        if clean not in out:
            out.append(clean)
    return out

def _validate_schedule_jobs(raw: Any) -> dict[str, Row]:
    if not isinstance(raw, Mapping):
        raise ValueError("invalid_jobs")
    out: dict[str, Row] = {k: dict(v) for k, v in default_schedule_policy()["jobs"].items()}
    for job_name, cfg in raw.items():
        if job_name not in SCHEDULE_JOBS or not isinstance(cfg, Mapping):
            raise ValueError("invalid_jobs")
        merged = dict(out[job_name])
        for k, v in cfg.items():
            if k in ("enabled", "allow_external", "include_links") and type(v) is bool:
                merged[k] = v
            elif k == "period" and isinstance(v, str) and v in _JOB_PERIODS:
                merged[k] = v
            elif k in ("plan_id", "recipient"):
                merged[k] = None if v is None else _check_str(v, 160, "invalid_jobs")
            else:
                raise ValueError("invalid_jobs")
        out[job_name] = merged
    return out

def validate_schedule_policy(data: Mapping[str, Any], *, strict_egress: bool = True) -> Row:
    if not isinstance(data, Mapping) or set(data.keys()) - _SCHEDULE_TOP_KEYS:
        raise ValueError("invalid_fields")
    _need(type(sv := data.get("schema_version", SCHEDULE_SCHEMA_VERSION)) is int and sv == SCHEDULE_SCHEMA_VERSION, "invalid_schema_version")
    _need(data.get("type", SCHEDULE_POLICY_TYPE) == SCHEDULE_POLICY_TYPE, "invalid_type")
    _need(type(pv := data.get("policy_version", 1)) is int and pv >= 1, "invalid_policy_version")
    em = "local_only" if (em := data.get("egress_mode")) in (None, "") else em
    _need(isinstance(em, str) and (not strict_egress or em in EGRESS_MODES), "invalid_egress_mode")
    _need(type(ag := data.get("allow_general_inbox", False)) is bool, "invalid_allow_general_inbox")
    tz = _check_str(data.get("timezone", "UTC"), 100, "invalid_timezone")
    try:
        if tz != "UTC":
            ZoneInfo(tz)
    except (ValueError, KeyError, ZoneInfoNotFoundError) as exc:
        raise ValueError("invalid_timezone") from exc
    return {"schema_version": SCHEDULE_SCHEMA_VERSION, "type": SCHEDULE_POLICY_TYPE, "policy_version": pv,
            "egress_mode": em, "timezone": tz, "allow_general_inbox": ag,
            "tagged_sources": _validate_str_list(data.get("tagged_sources", []), "invalid_tagged_sources", 240, as_path=True),
            "opt_in_recipients": _validate_str_list(data.get("opt_in_recipients", []), "invalid_recipients", 120),
            "jobs": _validate_schedule_jobs(data.get("jobs", {}))}

def _parse_yaml_scalar(raw_val: str) -> Any:
    val = raw_val.strip()
    if val.startswith(("{", "[")):
        parsed, pos = json.JSONDecoder().raw_decode(val)
        _need(not val[pos:].strip() or val[pos:].strip().startswith("#"), "invalid_yaml")
        return parsed
    if val.startswith(('"', "'")):
        return storage.parse_scalar(val)
    val = "" if val.startswith("#") else re.split(r"\s+#", val, maxsplit=1)[0].strip()
    return None if val in ("null", "~", "") else (val == "true" if val in ("true", "false") else (
        int(val) if val.isdigit() or (val.startswith("-") and val[1:].isdigit()) else storage.parse_scalar(val)))

def _parse_yaml_block(lines: list[tuple[int, str]], start: int) -> tuple[Any, int]:
    first_ind, first_txt = lines[start]
    if first_txt[:2] in ("- ", "-"):
        items, idx = [], start
        while idx < len(lines) and lines[idx][0] == first_ind and lines[idx][1][:2] in ("- ", "-"):
            rest, idx = lines[idx][1][2:].strip(), idx + 1
            items.append(_parse_yaml_scalar(rest) if rest else None)
        return items, idx
    mapping: dict[str, Any] = {}
    idx = start
    while idx < len(lines) and lines[idx][0] == first_ind and lines[idx][1][:2] not in ("- ", "-"):
        ind, txt = lines[idx]
        key, sep, raw_val = txt.partition(":")
        clean_key = key.strip(" \"'")
        _need(bool(sep) and bool(clean_key) and clean_key not in mapping, "invalid_yaml")
        val_str, idx = raw_val.strip(), idx + 1
        if val_str and not val_str.startswith("#"):
            mapping[clean_key] = _parse_yaml_scalar(val_str)
        elif idx < len(lines) and lines[idx][0] > ind:
            mapping[clean_key], idx = _parse_yaml_block(lines, idx)
        else:
            mapping[clean_key] = [] if clean_key in ("tagged_sources", "opt_in_recipients") else {}
    return mapping, idx

def parse_schedule_policy_bytes(raw: bytes, *, strict_egress: bool = True) -> Row:
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise ValueError("invalid_encoding") from exc
    _need(bool(lines) and lines[0].strip() == "---", "missing_frontmatter")
    end_idx = next((i for i, ln in enumerate(lines[1:], 1) if ln.strip() in ("---", "...")), None)
    if end_idx is None:
        raise ValueError("unclosed_frontmatter")
    parsed_lines: list[tuple[int, str]] = []
    for ln in lines[1:end_idx]:
        if (s := ln.strip()) and not s.startswith("#"):
            _need("\t" not in ln[: (ind := len(ln) - len(ln.lstrip(" ")))], "invalid_yaml")
            parsed_lines.append((ind, s))
    _need(bool(parsed_lines), "empty_frontmatter")
    parsed, next_idx = _parse_yaml_block(parsed_lines, 0)
    if not isinstance(parsed, dict) or next_idx != len(parsed_lines):
        raise ValueError("invalid_yaml")
    _need("schema_version" in parsed and "type" in parsed, "missing_required_fields")
    return validate_schedule_policy(parsed, strict_egress=strict_egress)

def serialize_schedule_policy(policy: Mapping[str, Any]) -> bytes:
    clean = validate_schedule_policy(policy, strict_egress=True)
    return ("---\n" + "\n".join(f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in clean.items()) + "\n---\n# Политика расписания и передачи данных\n").encode("utf-8")

def read_schedule_policy(root: Path, *, strict: bool = False) -> Row:
    path = storage.inside_vault(root, SCHEDULE_POLICY_PATH)
    base: Row = {**default_schedule_policy(), "exists": False, "path": SCHEDULE_POLICY_PATH, "revision": None}
    if not path.exists() and not path.is_symlink():
        return base
    rev: str | None = None
    try:
        _need(not path.is_symlink() and path.is_file(), "invalid_schedule_policy")
        rev = hashlib.sha256(raw := path.read_bytes()).hexdigest()
        return {**parse_schedule_policy_bytes(raw, strict_egress=strict), "exists": True, "path": SCHEDULE_POLICY_PATH, "revision": rev}
    except ValueError:
        if strict:
            raise
        return {**base, "exists": rev is not None, "revision": rev, "valid": False}

def write_schedule_policy(root: Path, data: Mapping[str, Any], *, expected_revision: str | None = None) -> Row:
    with storage.write_lock(root):
        path = storage.inside_vault(root, SCHEDULE_POLICY_PATH)
        _need(not path.is_symlink(), "invalid_schedule_policy")
        before = path.read_bytes() if path.exists() else None
        if expected_revision is not None and expected_revision != (hashlib.sha256(before).hexdigest() if before is not None else None):
            raise storage.ConflictError("stale_revision")
        merged = dict(data)
        if before is not None and "policy_version" not in merged:
            merged["policy_version"] = 1
            with suppress(ValueError):
                merged["policy_version"] = int(parse_schedule_policy_bytes(before, strict_egress=False)["policy_version"]) + 1
        if before != (after := serialize_schedule_policy(merged)):
            path.parent.mkdir(parents=True, exist_ok=True)
            storage.replace_bytes(path, before, after)
        return {**parse_schedule_policy_bytes(after, strict_egress=True), "exists": True, "path": SCHEDULE_POLICY_PATH, "revision": hashlib.sha256(after).hexdigest()}

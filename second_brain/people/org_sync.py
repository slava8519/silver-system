"""Transactional two-phase agent-driven org structure sync (dry_run=true -> plan_hash -> dry_run=false)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..core import storage
from . import people, teams
from .org_sync_apply import build_sync_response, prepare_sync_tx, publish_sync_tx
from .org_sync_plan import plan_org_sync, split_unit_path


MAX_PAYLOAD_BYTES = 16 * 1024 * 1024


def load_payload(
    root: Path,
    *,
    units: Any,
    people_items: Any,
    payload_path: str | Path | None,
    mode: str | None,
    default_placement: str | None,
    source_path: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str, str, str | None]:
    raw_units: Any = units
    raw_people: Any = people_items
    raw_mode: Any = mode
    raw_placement: Any = default_placement
    raw_source: Any = source_path

    if payload_path is not None:
        if not isinstance(payload_path, (str, Path)) or not str(payload_path).strip():
            raise ValueError("Укажите путь к JSON-файлу payload_path.")
        candidate = Path(payload_path).expanduser()
        if not candidate.is_absolute():
            candidate = (Path(root).resolve() / candidate).resolve()
        if candidate.is_symlink() or not candidate.is_file():
            raise FileNotFoundError(f"Файл payload_path не найден: {payload_path}")
        if candidate.stat().st_size > MAX_PAYLOAD_BYTES:
            raise ValueError("Файл payload_path превышает допустимый размер 16 МиБ.")
        try:
            loaded: Any = json.loads(candidate.read_bytes().decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError(f"Некорректный JSON в payload_path: {exc}") from exc
        if not isinstance(loaded, dict):
            raise ValueError("Файл payload_path должен содержать JSON-объект.")
        if raw_units is None and "units" in loaded:
            raw_units = loaded["units"]
        if raw_people is None and "people" in loaded:
            raw_people = loaded["people"]
        if raw_mode is None and "mode" in loaded:
            raw_mode = loaded["mode"]
        if raw_placement is None and "default_placement" in loaded:
            raw_placement = loaded["default_placement"]
        if raw_source is None and "source_path" in loaded:
            raw_source = loaded["source_path"]

    resolved_mode = "upsert" if raw_mode is None else raw_mode
    resolved_placement = "directory" if raw_placement is None else raw_placement
    if not isinstance(resolved_mode, str) or resolved_mode not in ("upsert", "full"):
        raise ValueError("Параметр mode должен быть 'upsert' или 'full'.")
    if not isinstance(resolved_placement, str) or resolved_placement not in people.PLACEMENTS:
        raise ValueError("Параметр default_placement должен быть 'directory' или 'root'.")
    resolved_source: str | None = None
    if raw_source is not None:
        if not isinstance(raw_source, str) or not people.is_single_line(raw_source):
            raise ValueError("Параметр source_path должен быть одной непустой строкой.")
        resolved_source = raw_source.strip()
    raw_units = [] if raw_units is None else raw_units
    raw_people = [] if raw_people is None else raw_people
    if not isinstance(raw_units, list) or not all(isinstance(u, dict) for u in raw_units):
        raise ValueError("Параметр units должен быть списком объектов.")
    if not isinstance(raw_people, list) or not all(isinstance(p, dict) for p in raw_people):
        raise ValueError("Параметр people должен быть списком объектов.")
    return list(raw_units), list(raw_people), resolved_mode, resolved_placement, resolved_source


def load_existing_state(
    root: Path,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], set[str]]:
    """Load existing teams and people directly from disk under the active vault lock."""
    svc = teams.Teams(root)
    existing_people: dict[str, dict[str, Any]] = {}
    existing_teams: dict[str, dict[str, Any]] = {}
    reserved_paths: set[str] = set()

    for path, raw, record in svc.people.cards():
        rel = path.relative_to(root).as_posix()
        reserved_paths.add(rel)
        mgr_id, _, _ = people.read_person_manager(root, path, record)
        _, header = storage.parse_record(path, raw, kinds={"person"})
        existing_people[record["id"]] = {
            "id": record["id"],
            "path": path,
            "rel": rel,
            "raw": raw,
            "header": header,
            "record": record,
            "name": record["title"],
            "aliases": list(record.get("aliases") or ()),
            "role": record.get("role"),
            "focus": record.get("focus"),
            "contacts": record.get("contacts"),
            "status": record.get("status") or "active",
            "externalId": record.get("external_id"),
            "placement": people.person_placement(root, path),
            "managerId": mgr_id,
            "revision": record["revision"],
        }

    for path, raw, record, header in svc.groups():
        rel = path.relative_to(root).as_posix()
        reserved_paths.add(rel)
        summary_text, _ = teams.read_group_summary(root, record)
        parent_id, _, _, _ = teams.read_group_parent(root, path, record)
        leads, _ = teams.read_group_leads(root, path, record)
        members, _ = teams.read_group_links(root, path, record)
        existing_teams[record["id"]] = {
            "id": record["id"],
            "path": path,
            "rel": rel,
            "raw": raw,
            "header": header,
            "record": record,
            "name": record["title"],
            "aliases": list(record.get("aliases") or ()),
            "groupKind": record.get("group_kind"),
            "summary": summary_text,
            "status": record.get("status") or "active",
            "externalId": record.get("external_id"),
            "parentId": parent_id,
            "leadIds": list(leads.keys()),
            "memberIds": list(members.keys()),
            "revision": record["revision"],
        }

    return existing_people, existing_teams, reserved_paths


def validate_unit_spec(raw: dict[str, Any]) -> dict[str, Any]:
    has_path = "unit_path" in raw and raw["unit_path"] is not None
    has_name = "name" in raw and raw["name"] is not None
    if not has_path and not has_name:
        raise ValueError("Каждое подразделение в units должно содержать name или unit_path.")
    path_parts = split_unit_path(raw["unit_path"]) if has_path else None
    name = raw["name"].strip() if has_name and people.is_single_line(raw["name"]) else (path_parts[-1] if path_parts else None)
    if not isinstance(name, str) or not name or not people.is_single_line(name):
        raise ValueError("Название подразделения должно быть одной непустой строкой.")
    ext_id = raw.get("external_id")
    if ext_id is not None:
        if not people.is_single_line(ext_id):
            raise ValueError("Поле external_id подразделения должно быть непустой строкой.")
        ext_id = str(ext_id).strip()
    spec: dict[str, Any] = {
        "name": name,
        "unit_path_parts": path_parts,
        "parent_ref": raw.get("parent_path_or_id", raw.get("parent")),
        "id": raw.get("id"),
        "external_id": ext_id,
    }
    if spec["id"] is not None and not people.is_single_line(spec["id"]):
        raise ValueError("Поле id подразделения должно быть непустой строкой.")
    if "group_kind" in raw:
        spec["group_kind"] = storage.validate_group_kind(raw["group_kind"])
    if "summary" in raw:
        spec["summary"] = teams.validate_summary(raw["summary"])
    if "status" in raw:
        spec["status"] = storage.validate_team_status(raw["status"])
    if "aliases" in raw:
        aliases = raw["aliases"]
        if aliases is None:
            spec["aliases"] = []
        elif isinstance(aliases, list) and all(people.is_single_line(a) for a in aliases):
            spec["aliases"] = [a.strip() for a in aliases]
        else:
            raise ValueError("Поле aliases подразделения должно быть списком непустых строк.")
    return spec


def validate_person_spec(raw: dict[str, Any], default_placement: str) -> dict[str, Any]:
    name = raw.get("name")
    if not people.is_single_line(name):
        raise ValueError("Каждый человек в people должен содержать непустое поле name.")
    placement = raw.get("placement", default_placement)
    if placement not in people.PLACEMENTS:
        raise ValueError("Поле placement должно быть 'directory' или 'root'.")
    spec: dict[str, Any] = {
        "name": str(name).strip(),
        "placement": placement,
        "id": raw.get("id"),
        "external_id": raw.get("external_id"),
        "replace_units": bool(raw.get("replace_units", False)),
    }
    if spec["id"] is not None and not people.is_single_line(spec["id"]):
        raise ValueError("Поле id человека должно быть непустой строкой.")
    if spec["external_id"] is not None:
        if not people.is_single_line(spec["external_id"]):
            raise ValueError("Поле external_id человека должно быть непустой строкой.")
        spec["external_id"] = str(spec["external_id"]).strip()
    if "aliases" in raw:
        aliases = raw["aliases"]
        if aliases is None:
            spec["aliases"] = []
        elif isinstance(aliases, list) and all(people.is_single_line(a) for a in aliases):
            spec["aliases"] = [a.strip() for a in aliases]
        else:
            raise ValueError("Поле aliases человека должно быть списком непустых строк.")
    for key, label in (("role", "должность"), ("focus", "фокус")):
        if key in raw:
            val = raw[key]
            if val is not None:
                if not people.is_single_line(val):
                    raise ValueError(f"Поле {label} должно быть одной непустой строкой.")
                val = val.strip()
            spec[key] = val
    if "contacts" in raw:
        spec["contacts"] = storage.validate_contacts(raw["contacts"])
    if "status" in raw:
        spec["status"] = storage.validate_person_status(raw["status"])
    if "manager" in raw:
        mgr = raw["manager"]
        if mgr is not None and not people.is_single_line(mgr):
            raise ValueError("Поле manager должно быть непустой строкой или null.")
        spec["manager"] = mgr.strip() if isinstance(mgr, str) else None
    for list_key in ("units", "lead_of"):
        if list_key in raw:
            items = raw[list_key]
            if items is None:
                spec[list_key] = []
            elif isinstance(items, list) and all(people.is_single_line(x) for x in items):
                spec[list_key] = [x.strip() for x in items]
            else:
                raise ValueError(f"Поле {list_key} должно быть списком непустых строк.")
    return spec


def org_sync(
    root: str | Path,
    *,
    units: Any = None,
    people_items: Any = None,
    payload_path: str | Path | None = None,
    mode: str | None = None,
    default_placement: str | None = None,
    source_path: str | None = None,
    dry_run: bool = True,
    plan_hash: str | None = None,
) -> dict[str, Any]:
    """Preview (dry_run=True) or atomically apply (dry_run=False + plan_hash) org structure updates."""
    if type(dry_run) is not bool:
        raise ValueError("Параметр dry_run должен быть логическим.")
    if not dry_run and (not isinstance(plan_hash, str) or not plan_hash.strip()):
        raise ValueError("Для применения org_sync (dry_run=false) укажите plan_hash из предпросмотра.")

    resolved = Path(root).expanduser().resolve()
    raw_units, raw_people, resolved_mode, resolved_placement, resolved_source = load_payload(
        resolved,
        units=units,
        people_items=people_items,
        payload_path=payload_path,
        mode=mode,
        default_placement=default_placement,
        source_path=source_path,
    )
    unit_specs = [validate_unit_spec(u) for u in raw_units]
    person_specs = [validate_person_spec(p, resolved_placement) for p in raw_people]

    lock = storage.vault_lock(resolved, write=False) if dry_run else storage.write_lock(resolved)
    with lock:
        existing_people, existing_teams, reserved_paths = load_existing_state(resolved)
        state = plan_org_sync(
            resolved,
            existing_people,
            existing_teams,
            reserved_paths,
            unit_specs,
            person_specs,
            resolved_mode,
        )
        tx_ops, diffs = prepare_sync_tx(state, resolved_mode, resolved_source)
        response = build_sync_response(
            state,
            diffs,
            mode=resolved_mode,
            default_placement=resolved_placement,
            dry_run=dry_run,
        )
        return publish_sync_tx(
            resolved,
            tx_ops,
            response,
            dry_run=dry_run,
            plan_hash=plan_hash,
        )

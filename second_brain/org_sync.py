"""Transactional two-phase agent-driven org structure sync (dry_run=true -> plan_hash -> dry_run=false)."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import uuid

from . import link_sections, people, plan_transaction, state_store, storage, teams
from .text_utils import normalize


_MAX_PAYLOAD_BYTES = 16 * 1024 * 1024
_UNIT_PATH_SPLIT = "/"


def _split_unit_path(raw: str) -> list[str]:
    if not isinstance(raw, str) or "\0" in raw:
        raise ValueError("Путь подразделения должен быть строкой.")
    parts = [part.strip() for part in raw.split(_UNIT_PATH_SPLIT) if part.strip()]
    if not parts:
        raise ValueError("Укажите непустое название или путь подразделения.")
    for part in parts:
        if part.splitlines() != [part]:
            raise ValueError("Каждый сегмент пути подразделения должен быть одной строкой.")
    return parts


def _canon_path(parts: list[str]) -> str:
    return " / ".join(parts)


def _norm_key(text: str) -> str:
    return normalize(text.strip())


def _load_payload(root: Path, *, units, people_items, payload_path, mode, default_placement, source_path):
    if payload_path is not None:
        if not isinstance(payload_path, (str, Path)) or not str(payload_path).strip():
            raise ValueError("Укажите путь к JSON-файлу payload_path.")
        candidate = Path(payload_path).expanduser()
        if not candidate.is_absolute():
            candidate = (Path(root).resolve() / candidate).resolve()
        if candidate.is_symlink() or not candidate.is_file():
            raise FileNotFoundError(f"Файл payload_path не найден: {payload_path}")
        if candidate.stat().st_size > _MAX_PAYLOAD_BYTES:
            raise ValueError("Файл payload_path превышает допустимый размер 16 МиБ.")
        try:
            loaded = json.loads(candidate.read_bytes().decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError(f"Некорректный JSON в payload_path: {exc}") from exc
        if not isinstance(loaded, dict):
            raise ValueError("Файл payload_path должен содержать JSON-объект.")
        if units is None and "units" in loaded:
            units = loaded["units"]
        if people_items is None and "people" in loaded:
            people_items = loaded["people"]
        if mode is None and "mode" in loaded:
            mode = loaded["mode"]
        if default_placement is None and "default_placement" in loaded:
            default_placement = loaded["default_placement"]
        if source_path is None and "source_path" in loaded:
            source_path = loaded["source_path"]

    mode = "upsert" if mode is None else mode
    default_placement = "directory" if default_placement is None else default_placement
    if mode not in ("upsert", "full"):
        raise ValueError("Параметр mode должен быть 'upsert' или 'full'.")
    if default_placement not in people.PLACEMENTS:
        raise ValueError("Параметр default_placement должен быть 'directory' или 'root'.")
    if source_path is not None:
        if not people.is_single_line(source_path):
            raise ValueError("Параметр source_path должен быть одной непустой строкой.")
        source_path = source_path.strip()
    units = [] if units is None else units
    people_items = [] if people_items is None else people_items
    if not isinstance(units, list) or not all(isinstance(u, dict) for u in units):
        raise ValueError("Параметр units должен быть списком объектов.")
    if not isinstance(people_items, list) or not all(isinstance(p, dict) for p in people_items):
        raise ValueError("Параметр people должен быть списком объектов.")
    return units, people_items, mode, default_placement, source_path


def _deterministic_id(kind: str, seed: str, existing_ids: set[str]) -> str:
    candidate = str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/org-sync/{kind}/{seed}"))
    counter = 1
    while candidate in existing_ids:
        counter += 1
        candidate = str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/org-sync/{kind}/{seed}#{counter}"))
    return candidate


def _unique_card_path(root: Path, folder: str, title: str, identifier: str, reserved_paths: set[str]) -> Path:
    stem = storage.safe_filename(title)
    rel = f"{folder}/{stem}.md"
    path = storage.inside_vault(root, rel)
    if rel in reserved_paths or path.exists():
        rel = f"{folder}/{stem} ({identifier}).md"
        path = storage.inside_vault(root, rel)
    reserved_paths.add(rel)
    return path


def _load_existing_state(root: Path):
    """Load existing teams and people directly from disk under the active vault lock."""
    svc = teams.Teams(root)
    existing_people = {}
    existing_teams = {}
    reserved_paths = set()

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


def _validate_unit_spec(raw: dict) -> dict:
    has_path = "unit_path" in raw and raw["unit_path"] is not None
    has_name = "name" in raw and raw["name"] is not None
    if not has_path and not has_name:
        raise ValueError("Каждое подразделение в units должно содержать name или unit_path.")
    path_parts = _split_unit_path(raw["unit_path"]) if has_path else None
    name = raw["name"].strip() if has_name and people.is_single_line(raw["name"]) else (path_parts[-1] if path_parts else None)
    if not name or not people.is_single_line(name):
        raise ValueError("Название подразделения должно быть одной непустой строкой.")
    spec = {
        "name": name,
        "unit_path_parts": path_parts,
        "parent_ref": raw.get("parent_path_or_id", raw.get("parent")),
        "id": raw.get("id"),
        "external_id": raw.get("external_id"),
    }
    if spec["id"] is not None and not people.is_single_line(spec["id"]):
        raise ValueError("Поле id подразделения должно быть непустой строкой.")
    if spec["external_id"] is not None:
        if not people.is_single_line(spec["external_id"]):
            raise ValueError("Поле external_id подразделения должно быть непустой строкой.")
        spec["external_id"] = spec["external_id"].strip()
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


def _validate_person_spec(raw: dict, default_placement: str) -> dict:
    name = raw.get("name")
    if not people.is_single_line(name):
        raise ValueError("Каждый человек в people должен содержать непустое поле name.")
    placement = raw.get("placement", default_placement)
    if placement not in people.PLACEMENTS:
        raise ValueError("Поле placement должно быть 'directory' или 'root'.")
    spec = {
        "name": name.strip(),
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
        spec["external_id"] = spec["external_id"].strip()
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
    root: Path,
    *,
    units=None,
    people_items=None,
    payload_path=None,
    mode: str | None = None,
    default_placement: str | None = None,
    source_path: str | None = None,
    dry_run: bool = True,
    plan_hash: str | None = None,
) -> dict:
    """Preview (dry_run=True) or atomically apply (dry_run=False + plan_hash) org structure updates."""
    if type(dry_run) is not bool:
        raise ValueError("Параметр dry_run должен быть логическим.")
    if not dry_run and (not isinstance(plan_hash, str) or not plan_hash.strip()):
        raise ValueError("Для применения org_sync (dry_run=false) укажите plan_hash из предпросмотра.")

    resolved = Path(root).expanduser().resolve()
    raw_units, raw_people, mode, default_placement, source_path = _load_payload(
        resolved,
        units=units,
        people_items=people_items,
        payload_path=payload_path,
        mode=mode,
        default_placement=default_placement,
        source_path=source_path,
    )
    unit_specs = [_validate_unit_spec(u) for u in raw_units]
    person_specs = [_validate_person_spec(p, default_placement) for p in raw_people]

    lock = storage.vault_lock(resolved, write=False) if dry_run else storage.write_lock(resolved)
    with lock:
        existing_people, existing_teams, reserved_paths = _load_existing_state(resolved)
        all_ids = set(existing_people) | set(existing_teams)

        # Build lookup indices for existing teams.
        team_by_ext: dict[str, list[str]] = {}
        team_by_name: dict[str, list[str]] = {}
        team_by_parent_name: dict[tuple[str | None, str], list[str]] = {}
        for tid, t in existing_teams.items():
            if t["externalId"]:
                team_by_ext.setdefault(t["externalId"], []).append(tid)
            for label in (t["name"], *t["aliases"]):
                nk = _norm_key(label)
                if nk:
                    team_by_name.setdefault(nk, []).append(tid)
            team_by_parent_name.setdefault((t["parentId"], _norm_key(t["name"])), []).append(tid)

        # Build lookup indices for existing people.
        person_by_ext: dict[str, list[str]] = {}
        person_by_name: dict[str, list[str]] = {}
        for pid, p in existing_people.items():
            if p["externalId"]:
                person_by_ext.setdefault(p["externalId"], []).append(pid)
            for label in (p["name"], *p["aliases"]):
                nk = _norm_key(label)
                if nk:
                    person_by_name.setdefault(nk, []).append(pid)

        ambiguous: list[dict] = []
        cycles: list[dict] = []

        # Planned state copies (id -> mutable plan dict)
        planned_units: dict[str, dict] = {
            tid: {
                "id": tid,
                "existing": True,
                "name": t["name"],
                "path": t["path"],
                "rel": t["rel"],
                "aliases": list(t["aliases"]),
                "groupKind": t["groupKind"],
                "summary": t["summary"],
                "status": t["status"],
                "externalId": t["externalId"],
                "parentId": t["parentId"],
                "leadIds": list(t["leadIds"]),
                "memberIds": list(t["memberIds"]),
            }
            for tid, t in existing_teams.items()
        }
        planned_people: dict[str, dict] = {
            pid: {
                "id": pid,
                "existing": True,
                "name": p["name"],
                "path": p["path"],
                "rel": p["rel"],
                "placement": p["placement"],
                "aliases": list(p["aliases"]),
                "role": p["role"],
                "focus": p["focus"],
                "contacts": p["contacts"],
                "status": p["status"],
                "externalId": p["externalId"],
                "managerId": p["managerId"],
            }
            for pid, p in existing_people.items()
        }

        # Track lookup tables across both existing and newly planned units/people.
        planned_unit_by_path: dict[str, str] = {}
        planned_unit_by_ext: dict[str, list[str]] = {k: list(v) for k, v in team_by_ext.items()}
        planned_unit_by_name: dict[str, list[str]] = {k: list(v) for k, v in team_by_name.items()}
        planned_unit_by_parent_name: dict[tuple[str | None, str], list[str]] = {
            k: list(v) for k, v in team_by_parent_name.items()
        }

        # Precompute existing unit canonical paths (root / ... / leaf).
        def _existing_unit_path(tid: str) -> str:
            parts = []
            seen = set()
            cur = tid
            while cur and cur not in seen and cur in existing_teams:
                seen.add(cur)
                parts.append(existing_teams[cur]["name"])
                cur = existing_teams[cur]["parentId"]
            parts.reverse()
            return _norm_key(_canon_path(parts))

        for tid in existing_teams:
            pk = _existing_unit_path(tid)
            if pk and pk not in planned_unit_by_path:
                planned_unit_by_path[pk] = tid

        synced_unit_ids: set[str] = set()
        create_units_diff: list[dict] = []
        update_units_diff: list[dict] = []

        def _register_new_unit(name: str, parent_id: str | None, *, external_id=None, group_kind=None, summary=None, aliases=None, status=None, path_key=None) -> str:
            fallback_key = f"{parent_id or ''}::{_norm_key(name)}"
            seed = f"ext:{external_id}" if external_id else f"path:{path_key or fallback_key}"
            uid = _deterministic_id("team", seed, all_ids)
            all_ids.add(uid)
            u_path = _unique_card_path(resolved, teams.TEAM_KINDS["team"], name, uid, reserved_paths)
            u_rel = u_path.relative_to(resolved).as_posix()
            unit_obj = {
                "id": uid,
                "existing": False,
                "name": name,
                "path": u_path,
                "rel": u_rel,
                "aliases": list(aliases or ()),
                "groupKind": group_kind,
                "summary": summary,
                "status": status or "active",
                "externalId": external_id,
                "parentId": parent_id,
                "leadIds": [],
                "memberIds": [],
            }
            planned_units[uid] = unit_obj
            if external_id:
                planned_unit_by_ext.setdefault(external_id, []).append(uid)
            for lbl in (name, *unit_obj["aliases"]):
                nk = _norm_key(lbl)
                if nk:
                    planned_unit_by_name.setdefault(nk, []).append(uid)
            planned_unit_by_parent_name.setdefault((parent_id, _norm_key(name)), []).append(uid)
            if path_key:
                planned_unit_by_path[path_key] = uid
            synced_unit_ids.add(uid)
            return uid

        def _ensure_unit_path_chain(parts: list[str]) -> str | None:
            parent_id = None
            prefix: list[str] = []
            for seg in parts:
                prefix.append(seg)
                pk = _norm_key(_canon_path(prefix))
                if pk in planned_unit_by_path:
                    parent_id = planned_unit_by_path[pk]
                    synced_unit_ids.add(parent_id)
                    continue
                cands = planned_unit_by_parent_name.get((parent_id, _norm_key(seg)), [])
                if len(cands) == 1:
                    parent_id = cands[0]
                    planned_unit_by_path[pk] = parent_id
                    synced_unit_ids.add(parent_id)
                    continue
                if len(cands) > 1:
                    ambiguous.append({
                        "kind": "unit",
                        "ref": _canon_path(prefix),
                        "reason": "multiple_units_same_parent",
                        "candidates": [{"id": c, "name": planned_units[c]["name"], "path": planned_units[c]["rel"]} for c in cands],
                    })
                    return None
                parent_id = _register_new_unit(seg, parent_id, path_key=pk)
            return parent_id

        def _resolve_unit_ref(ref: str, *, auto_create_path: bool = False) -> str | None:
            if ref in planned_units:
                return ref
            ext_hits = planned_unit_by_ext.get(ref, [])
            if len(ext_hits) == 1:
                return ext_hits[0]
            if len(ext_hits) > 1:
                ambiguous.append({
                    "kind": "unit",
                    "ref": ref,
                    "reason": "duplicate_external_id",
                    "candidates": [{"id": c, "name": planned_units[c]["name"], "path": planned_units[c]["rel"]} for c in ext_hits],
                })
                return None
            if _UNIT_PATH_SPLIT in ref:
                parts = _split_unit_path(ref)
                pk = _norm_key(_canon_path(parts))
                if pk in planned_unit_by_path:
                    return planned_unit_by_path[pk]
                if auto_create_path:
                    return _ensure_unit_path_chain(parts)
            nk = _norm_key(ref)
            if nk in planned_unit_by_path:
                return planned_unit_by_path[nk]
            name_hits = list(dict.fromkeys(planned_unit_by_name.get(nk, [])))
            if len(name_hits) == 1:
                return name_hits[0]
            if len(name_hits) > 1:
                ambiguous.append({
                    "kind": "unit",
                    "ref": ref,
                    "reason": "ambiguous_unit_name",
                    "candidates": [{"id": c, "name": planned_units[c]["name"], "path": planned_units[c]["rel"]} for c in name_hits],
                })
                return None
            if auto_create_path:
                return _ensure_unit_path_chain([ref])
            return None

        # Phase 1: Ensure / match units from unit_specs.
        deferred_unit_parents: list[tuple[str, str]] = []
        for spec in unit_specs:
            uid = None
            parent_id = None
            path_key = None
            if spec["unit_path_parts"]:
                parts = spec["unit_path_parts"]
                if len(parts) > 1:
                    parent_id = _ensure_unit_path_chain(parts[:-1])
                    if parent_id is None:
                        continue
                path_key = _norm_key(_canon_path(parts))
            # Match priority: id -> external_id -> path_key -> (parent_id, name) -> unique name/alias.
            if spec["id"] and spec["id"] in planned_units:
                uid = spec["id"]
            elif spec["external_id"]:
                ext_hits = planned_unit_by_ext.get(spec["external_id"], [])
                if len(ext_hits) == 1:
                    uid = ext_hits[0]
                elif len(ext_hits) > 1:
                    ambiguous.append({
                        "kind": "unit",
                        "ref": spec["name"],
                        "externalId": spec["external_id"],
                        "reason": "duplicate_external_id",
                        "candidates": [{"id": c, "name": planned_units[c]["name"], "path": planned_units[c]["rel"]} for c in ext_hits],
                    })
                    continue
            if uid is None and path_key and path_key in planned_unit_by_path:
                uid = planned_unit_by_path[path_key]
            if uid is None and parent_id is not None:
                pn_hits = planned_unit_by_parent_name.get((parent_id, _norm_key(spec["name"])), [])
                if len(pn_hits) == 1:
                    uid = pn_hits[0]
                elif len(pn_hits) > 1:
                    ambiguous.append({
                        "kind": "unit",
                        "ref": spec["name"],
                        "reason": "ambiguous_unit_name",
                        "candidates": [{"id": c, "name": planned_units[c]["name"], "path": planned_units[c]["rel"]} for c in pn_hits],
                    })
                    continue
            if uid is None and not spec["unit_path_parts"]:
                name_hits = list(dict.fromkeys(planned_unit_by_name.get(_norm_key(spec["name"]), [])))
                if len(name_hits) == 1:
                    uid = name_hits[0]
                elif len(name_hits) > 1:
                    ambiguous.append({
                        "kind": "unit",
                        "ref": spec["name"],
                        "reason": "ambiguous_unit_name",
                        "candidates": [{"id": c, "name": planned_units[c]["name"], "path": planned_units[c]["rel"]} for c in name_hits],
                    })
                    continue

            if uid is None:
                uid = _register_new_unit(
                    spec["name"],
                    parent_id,
                    external_id=spec["external_id"],
                    group_kind=spec.get("group_kind"),
                    summary=spec.get("summary"),
                    aliases=spec.get("aliases"),
                    status=spec.get("status"),
                    path_key=path_key,
                )
            else:
                synced_unit_ids.add(uid)
                u = planned_units[uid]
                if path_key:
                    planned_unit_by_path[path_key] = uid
                if parent_id is not None:
                    u["parentId"] = parent_id
                if spec["name"] != u["name"]:
                    u["name"] = spec["name"]
                if "group_kind" in spec:
                    u["groupKind"] = spec["group_kind"]
                if "summary" in spec:
                    u["summary"] = spec["summary"]
                if "status" in spec and spec["status"] is not None:
                    u["status"] = spec["status"]
                if "aliases" in spec:
                    u["aliases"] = spec["aliases"]
                if spec["external_id"] is not None:
                    u["externalId"] = spec["external_id"]
                    if uid not in planned_unit_by_ext.get(spec["external_id"], []):
                        planned_unit_by_ext.setdefault(spec["external_id"], []).append(uid)

            if spec["parent_ref"] is not None and not spec["unit_path_parts"]:
                deferred_unit_parents.append((uid, spec["parent_ref"]))

        # Resolve deferred parent_path_or_id references after all units are registered.
        for uid, pref in deferred_unit_parents:
            resolved_pid = _resolve_unit_ref(pref, auto_create_path=True)
            if resolved_pid is None:
                ambiguous.append({"kind": "unit", "ref": pref, "forUnit": planned_units[uid]["name"], "reason": "parent_not_found"})
                continue
            planned_units[uid]["parentId"] = resolved_pid

        # Phase 2: Match / create people.
        planned_person_by_ext: dict[str, list[str]] = {k: list(v) for k, v in person_by_ext.items()}
        planned_person_by_name: dict[str, list[str]] = {k: list(v) for k, v in person_by_name.items()}
        synced_person_ids: set[str] = set()
        resolved_person_specs: list[tuple[str, dict]] = []

        for spec in person_specs:
            pid = None
            if spec["id"] and spec["id"] in planned_people:
                pid = spec["id"]
            elif spec["external_id"]:
                ext_hits = planned_person_by_ext.get(spec["external_id"], [])
                if len(ext_hits) == 1:
                    pid = ext_hits[0]
                elif len(ext_hits) > 1:
                    ambiguous.append({
                        "kind": "person",
                        "ref": spec["name"],
                        "externalId": spec["external_id"],
                        "reason": "duplicate_external_id",
                        "candidates": [{"id": c, "name": planned_people[c]["name"], "path": planned_people[c]["rel"]} for c in ext_hits],
                    })
                    continue
            if pid is None:
                keys = [_norm_key(lbl) for lbl in (spec["name"], *spec.get("aliases", ())) if _norm_key(lbl)]
                matched_set = []
                for k in keys:
                    for cid in planned_person_by_name.get(k, ()):
                        if cid not in matched_set:
                            matched_set.append(cid)
                if len(matched_set) == 1:
                    pid = matched_set[0]
                elif len(matched_set) > 1:
                    ambiguous.append({
                        "kind": "person",
                        "ref": spec["name"],
                        "reason": "namesake_ambiguous",
                        "candidates": [
                            {
                                "id": c,
                                "name": planned_people[c]["name"],
                                "path": planned_people[c]["rel"],
                                **({"role": planned_people[c]["role"]} if planned_people[c].get("role") else {}),
                            }
                            for c in matched_set
                        ],
                    })
                    continue

            if pid is None:
                seed = f"ext:{spec['external_id']}" if spec["external_id"] else f"name:{_norm_key(spec['name'])}"
                pid = _deterministic_id("person", seed, all_ids)
                all_ids.add(pid)
                folder = people.DIRECTORY_FOLDER if spec["placement"] == "directory" else "People"
                p_path = _unique_card_path(resolved, folder, spec["name"], pid, reserved_paths)
                p_rel = p_path.relative_to(resolved).as_posix()
                p_obj = {
                    "id": pid,
                    "existing": False,
                    "name": spec["name"],
                    "path": p_path,
                    "rel": p_rel,
                    "placement": spec["placement"],
                    "aliases": list(spec.get("aliases") or ()),
                    "role": spec.get("role"),
                    "focus": spec.get("focus"),
                    "contacts": spec.get("contacts"),
                    "status": spec.get("status") or "active",
                    "externalId": spec["external_id"],
                    "managerId": None,
                }
                planned_people[pid] = p_obj
                if spec["external_id"]:
                    planned_person_by_ext.setdefault(spec["external_id"], []).append(pid)
                for lbl in (p_obj["name"], *p_obj["aliases"]):
                    nk = _norm_key(lbl)
                    if nk:
                        planned_person_by_name.setdefault(nk, []).append(pid)
            else:
                # Existing card: NEVER change placement or move file.
                p_obj = planned_people[pid]
                if "aliases" in spec:
                    p_obj["aliases"] = spec["aliases"]
                if "role" in spec:
                    p_obj["role"] = spec["role"]
                if "focus" in spec:
                    p_obj["focus"] = spec["focus"]
                if "contacts" in spec:
                    p_obj["contacts"] = spec["contacts"]
                if "status" in spec and spec["status"] is not None:
                    p_obj["status"] = spec["status"]
                if spec["external_id"] is not None:
                    p_obj["externalId"] = spec["external_id"]
                    if pid not in planned_person_by_ext.get(spec["external_id"], []):
                        planned_person_by_ext.setdefault(spec["external_id"], []).append(pid)

            synced_person_ids.add(pid)
            resolved_person_specs.append((pid, spec))

        # Phase 3: Resolve person managers, unit memberships, and leads.
        def _resolve_person_ref(ref: str) -> str | None:
            if ref in planned_people:
                return ref
            ext_hits = planned_person_by_ext.get(ref, [])
            if len(ext_hits) == 1:
                return ext_hits[0]
            if len(ext_hits) > 1:
                ambiguous.append({"kind": "person", "ref": ref, "reason": "duplicate_external_id"})
                return None
            name_hits = list(dict.fromkeys(planned_person_by_name.get(_norm_key(ref), [])))
            if len(name_hits) == 1:
                return name_hits[0]
            if len(name_hits) > 1:
                ambiguous.append({
                    "kind": "person",
                    "ref": ref,
                    "reason": "ambiguous_manager",
                    "candidates": [{"id": c, "name": planned_people[c]["name"], "path": planned_people[c]["rel"]} for c in name_hits],
                })
                return None
            return None

        move_memberships: list[dict] = []
        before_member_units: dict[str, set[str]] = {}
        for tid, t in existing_teams.items():
            for mid in t["memberIds"]:
                before_member_units.setdefault(mid, set()).add(tid)

        for pid, spec in resolved_person_specs:
            p_obj = planned_people[pid]
            if "manager" in spec:
                if spec["manager"] is None:
                    p_obj["managerId"] = None
                else:
                    mgr_id = _resolve_person_ref(spec["manager"])
                    if mgr_id is None:
                        ambiguous.append({"kind": "manager", "ref": spec["manager"], "forPerson": p_obj["name"], "reason": "manager_not_found"})
                    elif mgr_id == pid:
                        cycles.append({"kind": "manager", "id": pid, "name": p_obj["name"], "reason": "self_manager"})
                    else:
                        p_obj["managerId"] = mgr_id

            if "units" in spec:
                target_uids = []
                for uref in spec["units"]:
                    uid = _resolve_unit_ref(uref, auto_create_path=True)
                    if uid is not None and uid not in target_uids:
                        target_uids.append(uid)
                        synced_unit_ids.add(uid)
                # Remove from stale units depending on mode.
                if mode == "full" or spec["replace_units"]:
                    scope_to_clean = set(planned_units.keys())
                else:
                    scope_to_clean = synced_unit_ids
                for tid in scope_to_clean:
                    u = planned_units[tid]
                    if tid in target_uids:
                        if pid not in u["memberIds"]:
                            u["memberIds"].append(pid)
                    else:
                        if pid in u["memberIds"]:
                            u["memberIds"] = [m for m in u["memberIds"] if m != pid]

            if "lead_of" in spec:
                target_lead_uids = []
                for uref in spec["lead_of"]:
                    uid = _resolve_unit_ref(uref, auto_create_path=True)
                    if uid is not None and uid not in target_lead_uids:
                        target_lead_uids.append(uid)
                        synced_unit_ids.add(uid)
                scope_to_clean = set(planned_units.keys()) if mode == "full" else synced_unit_ids
                for tid in scope_to_clean:
                    u = planned_units[tid]
                    if tid in target_lead_uids:
                        if pid not in u["leadIds"]:
                            u["leadIds"].append(pid)
                    else:
                        if pid in u["leadIds"]:
                            u["leadIds"] = [l for l in u["leadIds"] if l != pid]

        # Phase 4: In mode == "full", mark missing existing active people as inactive (NEVER delete files).
        mark_inactive: list[dict] = []
        if mode == "full":
            for pid, p_obj in planned_people.items():
                if p_obj["existing"] and pid not in synced_person_ids and p_obj["status"] != "inactive":
                    p_obj["status"] = "inactive"
                    mark_inactive.append({"id": pid, "name": p_obj["name"], "path": p_obj["rel"]})

        # Phase 5: Cycle check across planned parent hierarchy.
        planned_parent_map = {tid: u["parentId"] for tid, u in planned_units.items()}
        for tid, u in planned_units.items():
            if u["parentId"] is not None:
                try:
                    teams.check_parent_cycle(planned_parent_map, tid, u["parentId"])
                except ValueError:
                    cycles.append({
                        "kind": "unit_parent",
                        "id": tid,
                        "name": u["name"],
                        "parentId": u["parentId"],
                    })

        # Compute membership moves for people whose unit memberships changed.
        after_member_units: dict[str, set[str]] = {}
        for tid, u in planned_units.items():
            for mid in u["memberIds"]:
                after_member_units.setdefault(mid, set()).add(tid)
        for pid in sorted(synced_person_ids, key=lambda x: (planned_people[x]["name"].casefold(), x)):
            prev_set = before_member_units.get(pid, set())
            next_set = after_member_units.get(pid, set())
            if prev_set != next_set:
                removed = sorted(prev_set - next_set)
                added = sorted(next_set - prev_set)
                move_memberships.append({
                    "personId": pid,
                    "name": planned_people[pid]["name"],
                    "path": planned_people[pid]["rel"],
                    "removedUnits": [{"id": tid, "name": planned_units[tid]["name"]} for tid in removed if tid in planned_units],
                    "addedUnits": [{"id": tid, "name": planned_units[tid]["name"]} for tid in added if tid in planned_units],
                })

        # Phase 6: Prepare exact transactional bytes and diffs.
        tx_ops: list[tuple] = []
        create_people_diff: list[dict] = []
        update_people_diff: list[dict] = []
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        source_note = f" · источник: {source_path}" if source_path else ""

        def _person_link(pid: str, from_dir: Path) -> str:
            p = planned_people[pid]
            return storage.markdown_link(p["name"], p["path"], from_dir)

        def _unit_link(tid: str, from_dir: Path) -> str:
            u = planned_units[tid]
            return storage.markdown_link(u["name"], u["path"], from_dir)

        # Prepare person files (create + update).
        for pid in sorted(planned_people, key=lambda x: (planned_people[x]["rel"], x)):
            p_obj = planned_people[pid]
            if not p_obj["existing"]:
                fields = {"type": "person", "schema_version": 1, "id": pid, "title": p_obj["name"]}
                if p_obj["aliases"]:
                    fields["aliases"] = p_obj["aliases"]
                if p_obj["role"] is not None:
                    fields["role"] = p_obj["role"]
                if p_obj["focus"] is not None:
                    fields["focus"] = p_obj["focus"]
                if p_obj["contacts"] is not None:
                    fields["contacts"] = p_obj["contacts"]
                if p_obj["status"] != "active":
                    fields["status"] = p_obj["status"]
                if p_obj["externalId"] is not None:
                    fields["external_id"] = p_obj["externalId"]
                header = "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in fields.items())
                body = "# " + storage.markdown_label(p_obj["name"]) + "\n"
                if p_obj["managerId"] and p_obj["managerId"] in planned_people:
                    body += f"\n{people.MANAGER_HEADING}\n\n- {_person_link(p_obj['managerId'], p_obj['path'].parent)}\n"
                after = ("---\n" + header + "---\n" + body).encode("utf-8")
                storage.parse_record(p_obj["path"], after, kinds={"person"})
                tx_ops.append((p_obj["path"], None, after))
                if p_obj["managerId"] and p_obj["managerId"] in planned_people:
                    mgr = planned_people[p_obj["managerId"]]
                    s_path, s_before, s_after = state_store.prepare_domains(
                        resolved, "person", pid, {"manager": {"id": mgr["id"], "path": mgr["rel"]}}
                    )
                    if s_after != s_before:
                        tx_ops.append((s_path, s_before, s_after, p_obj["path"]))
                create_people_diff.append({
                    "id": pid,
                    "name": p_obj["name"],
                    "path": p_obj["rel"],
                    "placement": p_obj["placement"],
                    **({"role": p_obj["role"]} if p_obj.get("role") else {}),
                })
                continue

            orig = existing_people[pid]
            header_patch = {}
            changed_fields = []
            if p_obj["aliases"] != orig["aliases"]:
                header_patch["aliases"] = p_obj["aliases"]
                changed_fields.append("aliases")
            if p_obj["role"] != orig["role"]:
                header_patch["role"] = p_obj["role"]
                changed_fields.append("role")
            if p_obj["focus"] != orig["focus"]:
                header_patch["focus"] = p_obj["focus"]
                changed_fields.append("focus")
            if p_obj["contacts"] != orig["contacts"]:
                header_patch["contacts"] = p_obj["contacts"]
                changed_fields.append("contacts")
            if p_obj["status"] != orig["status"]:
                header_patch["status"] = p_obj["status"]
                changed_fields.append("status")
            if p_obj["externalId"] != orig["externalId"]:
                header_patch["external_id"] = p_obj["externalId"]
                changed_fields.append("external_id")
            mgr_changed = p_obj["managerId"] != orig["managerId"]
            if mgr_changed:
                changed_fields.append("manager")
            if not changed_fields:
                continue

            new_header = storage.patch_header(orig["header"], orig["record"], header_patch)
            newline = storage.header_newline(orig["header"])
            body_lines = orig["record"]["body"].splitlines(keepends=True)
            state_updates = {}
            if mgr_changed:
                if p_obj["managerId"] and p_obj["managerId"] in planned_people:
                    mgr = planned_people[p_obj["managerId"]]
                    link_sections.replace_section_content(
                        body_lines,
                        people.MANAGER_HEADING,
                        ["- " + _person_link(mgr["id"], orig["path"].parent)],
                        newline,
                        before_headings=(people.SHARED_HEADING, people.PERSONAL_HEADING),
                    )
                    state_updates["manager"] = {"id": mgr["id"], "path": mgr["rel"]}
                else:
                    link_sections.replace_section_content(body_lines, people.MANAGER_HEADING, None, newline)
                    state_updates["manager"] = None
            after = new_header + "".join(body_lines).encode("utf-8")
            storage.parse_record(orig["path"], after, kinds={"person"})
            if after != orig["raw"]:
                tx_ops.append((orig["path"], orig["raw"], after))
            if state_updates:
                s_path, s_before, s_after = state_store.prepare_domains(resolved, "person", pid, state_updates)
                if s_after != s_before:
                    tx_ops.append((s_path, s_before, s_after, orig["path"] if after != orig["raw"] else None))
            update_people_diff.append({
                "id": pid,
                "name": p_obj["name"],
                "path": orig["rel"],
                "fields": changed_fields,
            })

        # Prepare unit files (create + update).
        for tid in sorted(planned_units, key=lambda x: (planned_units[x]["rel"], x)):
            u_obj = planned_units[tid]
            if not u_obj["existing"]:
                fields = {"type": "team", "schema_version": 1, "id": tid, "title": u_obj["name"]}
                if u_obj["aliases"]:
                    fields["aliases"] = u_obj["aliases"]
                if u_obj["groupKind"] is not None:
                    fields["group_kind"] = u_obj["groupKind"]
                if u_obj["status"] != "active":
                    fields["status"] = u_obj["status"]
                if u_obj["externalId"] is not None:
                    fields["external_id"] = u_obj["externalId"]
                header = "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in fields.items())
                parts = ["# " + storage.markdown_label(u_obj["name"])]
                if u_obj["summary"]:
                    parts.append(f"{teams.SUMMARY_HEADING}\n\n{u_obj['summary']}")
                if u_obj["parentId"] and u_obj["parentId"] in planned_units:
                    parts.append(f"{teams.PARENT_HEADING}\n\n- {_unit_link(u_obj['parentId'], u_obj['path'].parent)}")
                if u_obj["leadIds"]:
                    l_lines = "\n".join("- " + _person_link(lid, u_obj["path"].parent) for lid in u_obj["leadIds"] if lid in planned_people)
                    if l_lines:
                        parts.append(f"{teams.LEADS_HEADING}\n\n{l_lines}")
                m_lines = "\n".join("- " + _person_link(mid, u_obj["path"].parent) for mid in u_obj["memberIds"] if mid in planned_people)
                parts.append(f"{teams.ROSTER_HEADING}\n\n{m_lines}" if m_lines else teams.ROSTER_HEADING)
                body = "\n\n".join(parts) + "\n"
                after = ("---\n" + header + "---\n" + body).encode("utf-8")
                storage.parse_record(u_obj["path"], after, kinds=teams.TEAM_KINDS)
                tx_ops.append((u_obj["path"], None, after))
                st_payload = {
                    "parent": {"id": u_obj["parentId"], "path": planned_units[u_obj["parentId"]]["rel"]}
                    if u_obj["parentId"] and u_obj["parentId"] in planned_units else None,
                    "leads": [{"id": lid, "path": planned_people[lid]["rel"]} for lid in u_obj["leadIds"] if lid in planned_people],
                    "members": [{"id": mid, "path": planned_people[mid]["rel"]} for mid in u_obj["memberIds"] if mid in planned_people],
                    "summary": u_obj["summary"],
                    "groupKind": u_obj["groupKind"],
                    "status": u_obj["status"],
                    "externalId": u_obj["externalId"],
                    "history": [{"updated": stamp, "message": f"Создано через org_sync ({mode}){source_note}"}],
                }
                s_path, s_before, s_after = state_store.prepare_domains(resolved, "team", tid, st_payload)
                if s_after != s_before:
                    tx_ops.append((s_path, s_before, s_after, u_obj["path"]))
                create_units_diff.append({
                    "id": tid,
                    "name": u_obj["name"],
                    "path": u_obj["rel"],
                    **({"groupKind": u_obj["groupKind"]} if u_obj.get("groupKind") else {}),
                    **({"parentId": u_obj["parentId"]} if u_obj.get("parentId") else {}),
                })
                continue

            orig = existing_teams[tid]
            header_patch = {}
            changed_fields = []
            if u_obj["name"] != orig["name"]:
                header_patch["title"] = u_obj["name"]
                changed_fields.append("name")
            if u_obj["aliases"] != orig["aliases"]:
                header_patch["aliases"] = u_obj["aliases"]
                changed_fields.append("aliases")
            if u_obj["groupKind"] != orig["groupKind"]:
                header_patch["group_kind"] = u_obj["groupKind"]
                changed_fields.append("group_kind")
            if u_obj["status"] != orig["status"]:
                header_patch["status"] = u_obj["status"]
                changed_fields.append("status")
            if u_obj["externalId"] != orig["externalId"]:
                header_patch["external_id"] = u_obj["externalId"]
                changed_fields.append("external_id")
            if u_obj["summary"] != orig["summary"]:
                changed_fields.append("summary")
            if u_obj["parentId"] != orig["parentId"]:
                changed_fields.append("parent")
            if u_obj["leadIds"] != orig["leadIds"]:
                changed_fields.append("leads")
            if u_obj["memberIds"] != orig["memberIds"]:
                changed_fields.append("members")
            if not changed_fields:
                continue

            new_header = storage.patch_header(orig["header"], orig["record"], header_patch)
            newline = storage.header_newline(orig["header"])
            body_lines = orig["record"]["body"].splitlines(keepends=True)
            if "name" in changed_fields:
                old_h1 = "# " + storage.markdown_label(orig["name"])
                if body_lines and body_lines[0].rstrip("\r\n") == old_h1:
                    body_lines[0] = "# " + storage.markdown_label(u_obj["name"]) + body_lines[0][len(old_h1):]
            if "summary" in changed_fields:
                link_sections.replace_section_content(
                    body_lines,
                    teams.SUMMARY_HEADING,
                    u_obj["summary"].splitlines() if u_obj["summary"] else None,
                    newline,
                    before_headings=(teams.PARENT_HEADING, teams.LEADS_HEADING, teams.ROSTER_HEADING),
                )
            if "parent" in changed_fields:
                p_lines = (
                    ["- " + _unit_link(u_obj["parentId"], orig["path"].parent)]
                    if u_obj["parentId"] and u_obj["parentId"] in planned_units
                    else None
                )
                link_sections.replace_section_content(
                    body_lines,
                    teams.PARENT_HEADING,
                    p_lines,
                    newline,
                    before_headings=(teams.LEADS_HEADING, teams.ROSTER_HEADING),
                )
            if "leads" in changed_fields:
                l_lines = ["- " + _person_link(lid, orig["path"].parent) for lid in u_obj["leadIds"] if lid in planned_people]
                link_sections.replace_section_content(
                    body_lines,
                    teams.LEADS_HEADING,
                    l_lines or None,
                    newline,
                    before_headings=(teams.ROSTER_HEADING,),
                )
            if "members" in changed_fields:
                is_legacy = (
                    teams.ROSTER_MARKERS[0] in orig["record"]["body"]
                    or teams.ROSTER_MARKERS[1] in orig["record"]["body"]
                    or "<!-- person-id:" in orig["record"]["body"]
                )
                if is_legacy:
                    teams.strip_legacy_team_markers(body_lines)
                m_lines = ["- " + _person_link(mid, orig["path"].parent) for mid in u_obj["memberIds"] if mid in planned_people]
                link_sections.replace_section_content(
                    body_lines,
                    teams.ROSTER_HEADING,
                    m_lines or None,
                    newline,
                )
            after = new_header + "".join(body_lines).encode("utf-8")
            storage.parse_record(orig["path"], after, kinds=teams.TEAM_KINDS)
            if after != orig["raw"]:
                tx_ops.append((orig["path"], orig["raw"], after))
            _, existing_hist = state_store.get_domain(resolved, "team", tid, "history")
            hist = list(existing_hist) if isinstance(existing_hist, list) else []
            hist.append({"updated": stamp, "message": f"Обновлено через org_sync ({', '.join(changed_fields)}){source_note}"})
            st_updates = {
                "parent": {"id": u_obj["parentId"], "path": planned_units[u_obj["parentId"]]["rel"]}
                if u_obj["parentId"] and u_obj["parentId"] in planned_units else None,
                "leads": [{"id": lid, "path": planned_people[lid]["rel"]} for lid in u_obj["leadIds"] if lid in planned_people],
                "members": [{"id": mid, "path": planned_people[mid]["rel"]} for mid in u_obj["memberIds"] if mid in planned_people],
                "summary": u_obj["summary"],
                "groupKind": u_obj["groupKind"],
                "status": u_obj["status"],
                "externalId": u_obj["externalId"],
                "history": hist,
            }
            s_path, s_before, s_after = state_store.prepare_domains(resolved, "team", tid, st_updates)
            if s_after != s_before:
                tx_ops.append((s_path, s_before, s_after, orig["path"] if after != orig["raw"] else None))
            update_units_diff.append({
                "id": tid,
                "name": u_obj["name"],
                "path": orig["rel"],
                "fields": changed_fields,
            })

        # Compute deterministic planHash from diff + current revisions of all touched existing files.
        touched_revs = sorted([
            *(existing_people[d["id"]]["revision"] for d in update_people_diff),
            *(existing_teams[d["id"]]["revision"] for d in update_units_diff),
        ])
        hash_payload = {
            "mode": mode,
            "defaultPlacement": default_placement,
            "createUnits": create_units_diff,
            "updateUnits": update_units_diff,
            "createPeople": create_people_diff,
            "updatePeople": update_people_diff,
            "moveMemberships": move_memberships,
            "markInactive": mark_inactive,
            "ambiguous": ambiguous,
            "cycles": cycles,
            "touchedRevisions": touched_revs,
        }
        computed_hash = hashlib.sha256(
            json.dumps(hash_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

        response = {
            "dryRun": dry_run,
            "mode": mode,
            "defaultPlacement": default_placement,
            "planHash": computed_hash,
            "createUnits": create_units_diff,
            "updateUnits": update_units_diff,
            "createPeople": create_people_diff,
            "updatePeople": update_people_diff,
            "moveMemberships": move_memberships,
            "markInactive": mark_inactive,
            "ambiguous": ambiguous,
            "cycles": cycles,
            "summary": {
                "createUnits": len(create_units_diff),
                "updateUnits": len(update_units_diff),
                "createPeople": len(create_people_diff),
                "updatePeople": len(update_people_diff),
                "moveMemberships": len(move_memberships),
                "markInactive": len(mark_inactive),
                "ambiguous": len(ambiguous),
                "cycles": len(cycles),
                "appliedFiles": 0,
            },
        }
        if dry_run:
            return response

        if cycles:
            raise ValueError("Невозможно применить org_sync: обнаружены циклы в иерархии подразделений.")
        if ambiguous:
            raise ValueError("Невозможно применить org_sync: есть неоднозначные совпадения (тёзки). Укажите external_id или id.")
        if plan_hash != computed_hash:
            raise storage.ConflictError("План изменений устарел — хранилище изменилось. Повторите org_sync с dry_run=true.")

        if tx_ops:
            plan_transaction.publish(resolved, tx_ops)
        response["summary"]["appliedFiles"] = len(tx_ops)
        return response

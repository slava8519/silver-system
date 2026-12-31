"""Target validation, chain resolution, and structural fingerprinting for context skills."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Callable, Mapping, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..core import environment_notes, primitives, state_store, storage
from ..okr import api as okr_api
from ..people import api as people_api
from ..personalization import api as personalization_api
from ..planning import api as planning_api
from ..reports import api as reports_api
from . import record_registry

TARGET_KINDS: tuple[str, ...] = personalization_api.TARGET_KINDS
_NON_PEOPLE_FOLDERS = record_registry.NON_PEOPLE_RECORD_FOLDERS
_SCOPES = record_registry.RECORD_SCOPES
_OPTIONAL_SCALARS = record_registry.RECORD_OPTIONAL_SCALARS
_PARENT_FIELDS_BY_KIND: dict[str, tuple[str, ...]] = {
    "direction": (),
    "project": ("direction",),
    "note": ("direction",),
    "task": ("project", "direction"),
    "objective": ("direction", "plan_id"),
    "key_result": ("direction", "objective_id"),
    "weekly_review": ("plan_id",),
    "plan": (),
}
_MANAGED_TYPES: frozenset[str] = record_registry.NON_PEOPLE_RECORD_TYPES


class ContextScopeError(ValueError):
    """Raised when a target or its parent chain cannot be uniquely resolved."""

    def __init__(self, message: str = "Не удалось подтвердить целевой объект.", *, code: str = "invalid_scope") -> None:
        super().__init__(message)
        self.code = code


@dataclass
class _TargetIndex:
    non_template: dict[str, list[Path]] = field(default_factory=dict)
    templates: dict[str, list[tuple[Path, int | None]]] = field(default_factory=dict)


@dataclass
class _ChainAcc:
    chain: list[dict[str, Any]] = field(default_factory=list)
    revisions: list[dict[str, Any]] = field(default_factory=list)
    structural: list[dict[str, Any]] = field(default_factory=list)

    def add(self, step: dict[str, Any], revision: str | None, struct: dict[str, Any]) -> None:
        self.chain.append(step)
        self.revisions.append({"target": step, "revision": revision})
        self.structural.append(struct)

    def add_id(self, kind: str, identifier: str, revision: str, **struct_fields: Any) -> None:
        self.add({"kind": kind, "id": identifier}, revision, {"kind": kind, "id": identifier, **struct_fields})


def validate_target_dict(target: object) -> dict[str, Any]:
    """Validate and normalize a Target JSON mapping without inspecting the vault."""
    return personalization_api.validate_target_shape(target)


def _scope_fingerprint(entries: list[dict[str, Any]]) -> str:
    return primitives.sha256_json(["context-scope-v1", entries])


def _nonempty_str(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() and value.splitlines() == [value] else None


def _parse_iso_dt(raw: str) -> datetime:
    norm = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    return datetime.fromisoformat(norm)


def _parse_template_version(raw: str) -> int | None:
    stripped = raw.strip()
    if re.fullmatch(r"[1-9][0-9]*", stripped):
        return int(stripped)
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return None
    if type(parsed) is int and parsed >= 1:
        return parsed
    return int(parsed) if isinstance(parsed, str) and re.fullmatch(r"[1-9][0-9]*", parsed) else None


def _extract_header_claims(data: bytes) -> tuple[list[str], list[str], int | None]:
    lines = data.splitlines(keepends=True)
    if not lines or not storage.frontmatter_start(lines[0]):
        return [], [], None
    end = next((i for i in range(1, len(lines)) if lines[i].rstrip(b"\r\n") in (b"---", b"...")), None)
    ids: list[str] = []
    types: list[str] = []
    version: int | None = None
    for raw in (lines[1:end] if end is not None else lines[1:]):
        if raw.startswith((b"id:", b"type:")):
            n = 3 if raw.startswith(b"id:") else 5
            try:
                val = storage.parse_scalar(raw[n:].decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if val:
                (ids if n == 3 else types).append(val)
        elif raw.startswith(b"version:") and version is None:
            try:
                version = _parse_template_version(raw[8:].decode("utf-8"))
            except UnicodeDecodeError:
                pass
    return (ids, types, version) if ids and any(k in _MANAGED_TYPES for k in types) else ([], [], None)


def _scan_index(root: Path, pending: storage.PreviousVersions) -> _TargetIndex:
    index = _TargetIndex()
    try:
        paths = list(storage.versioned_paths(root, _NON_PEOPLE_FOLDERS, pending))
    except (OSError, ValueError) as error:
        raise ContextScopeError("Не удалось прочитать каталоги карточек хранилища.") from error
    for path in paths:
        try:
            data = storage.read_version(path, pending) if path in pending else storage.read_header(path)
        except (OSError, ValueError) as error:
            raise ContextScopeError("Не удалось прочитать заголовок карточки хранилища.") from error
        ids, types, version = _extract_header_claims(data)
        bucket = index.templates if "report_template" in types else index.non_template
        for identifier in ids:
            entry = (path, version) if "report_template" in types else path
            cast("list[Any]", bucket.setdefault(identifier, [])).append(entry)
    return index


def _call_lookup(fn: Callable[[], dict[str, Any] | None], message: str) -> dict[str, Any] | None:
    try:
        return fn()
    except FileNotFoundError:
        return None
    except (storage.ConflictError, ValueError) as error:
        raise ContextScopeError(message) from error


def _ensure_global_unique(session: TargetResolverSession, kind: str, identifier: str) -> None:
    index = session.index()
    if kind in ("person", "team"):
        if identifier in index.non_template or identifier in index.templates:
            raise ContextScopeError(f"Идентификатор {identifier} используется другой карточкой хранилища.")
        return
    if kind == "report_template":
        if identifier in index.non_template:
            raise ContextScopeError(f"Идентификатор шаблона {identifier} конфликтует с другой карточкой.")
    elif len(index.non_template.get(identifier, ())) > 1 or identifier in index.templates:
        raise ContextScopeError(f"Идентификатор {identifier} найден в нескольких карточках.")
    msg = f"Конфликт идентификатора в каталоге людей: {identifier}."
    p_index = session.people_index()
    if (
        _call_lookup(lambda: people_api.resolve_indexed_context_target(p_index, "person", identifier), msg) is not None
        or _call_lookup(lambda: people_api.resolve_indexed_context_target(p_index, "team", identifier), msg) is not None
    ):
        raise ContextScopeError(f"Идентификатор {identifier} конфликтует с карточкой в каталоге людей.")


def _read_managed_card(session: TargetResolverSession, expected_kind: str, identifier: str) -> Mapping[str, Any]:
    cached = session.get_managed(expected_kind, identifier)
    if cached is not None:
        return cached
    _ensure_global_unique(session, expected_kind, identifier)
    index = session.index()
    claims = index.non_template.get(identifier, [])
    if len(claims) != 1:
        raise ContextScopeError(f"Карточка {expected_kind} с ID {identifier} не найдена.")
    path = claims[0]
    root = session.root
    if not any(root / folder in path.parents for folder in _SCOPES[expected_kind]) or path.is_symlink():
        raise ContextScopeError(f"Карточка {expected_kind} с ID {identifier} находится вне допустимого раздела.")
    try:
        data = storage.read_version(path, session.pending())
        record, header = (
            okr_api.parse_key_result(path, data)
            if expected_kind == "key_result"
            else storage.parse_record(path, data, kinds=(expected_kind,), optional_scalars=_OPTIONAL_SCALARS[expected_kind])
        )
        state_store.apply_revision(root, record)
    except (OSError, ValueError, TypeError, storage.UnmanagedMarkdown, storage.UnsupportedSchema) as error:
        raise ContextScopeError(f"Не удалось прочитать карточку {expected_kind} с ID {identifier}.") from error
    if record["type"] != expected_kind or record["id"] != identifier:
        raise ContextScopeError(f"Карточка не соответствует ожидаемому типу {expected_kind}.")
    field_lines = record.get("field_lines", {})
    for key in _PARENT_FIELDS_BY_KIND.get(expected_kind, ()):
        try:
            storage.editable_scalar(record, header, key)
        except ValueError as error:
            raise ContextScopeError(f"Некорректное нескалярное поле {key} в карточке {expected_kind}.") from error
        if key in field_lines and _nonempty_str(record.get(key)) is None:
            raise ContextScopeError(f"Некорректное или пустое поле {key} в карточке {expected_kind}.")
    rec_map = cast("Mapping[str, Any]", record)
    session.put_managed(expected_kind, identifier, rec_map)
    return rec_map


def _resolve_plan(session: TargetResolverSession, plan_id: str) -> tuple[Mapping[str, Any], str]:
    rec = _read_managed_card(session, "plan", plan_id)
    try:
        planning_api.closed_metadata(rec, root=session.root)
    except (storage.ConflictError, ValueError) as error:
        raise ContextScopeError(f"Повреждены метаданные закрытого плана {plan_id}.") from error
    return rec, str(rec["revision"])


def _append_direction(session: TargetResolverSession, raw_dir: object, acc: _ChainAcc) -> None:
    if raw_dir is None:
        return
    direction_id = _nonempty_str(raw_dir)
    if direction_id is None:
        raise ContextScopeError("Некорректный идентификатор направления в карточке.")
    rec = _read_managed_card(session, "direction", direction_id)
    acc.add_id("direction", direction_id, str(rec["revision"]))


def _resolve_objective_steps(session: TargetResolverSession, objective_id: str, acc: _ChainAcc) -> str:
    rec = _read_managed_card(session, "objective", objective_id)
    direction_id, plan_id = _nonempty_str(rec.get("direction")), _nonempty_str(rec.get("plan_id"))
    if direction_id is None or plan_id is None:
        raise ContextScopeError("Цель OKR должна указывать корректные direction и plan_id.")
    _resolve_plan(session, plan_id)
    acc.add_id("objective", objective_id, str(rec["revision"]), plan_id=plan_id, direction=direction_id)
    _append_direction(session, direction_id, acc)
    return direction_id


def _resolve_task_steps(session: TargetResolverSession, task_id: str, acc: _ChainAcc) -> None:
    rec = _read_managed_card(session, "task", task_id)
    project_id, task_dir = rec.get("project"), rec.get("direction")
    if task_dir is not None and _nonempty_str(task_dir) is None:
        raise ContextScopeError("Некорректное направление задачи.")
    acc.add_id("task", task_id, str(rec["revision"]), project=project_id, direction=task_dir)
    effective_dir: object = task_dir
    if project_id is not None:
        clean_proj = _nonempty_str(project_id)
        if clean_proj is None:
            raise ContextScopeError("Некорректный проект задачи.")
        proj_rec = _read_managed_card(session, "project", clean_proj)
        proj_dir = proj_rec.get("direction")
        if task_dir is not None and (proj_dir is None or proj_dir != task_dir):
            raise ContextScopeError("Направление задачи не согласуется с направлением её проекта.")
        acc.add_id("project", clean_proj, str(proj_rec["revision"]), direction=proj_dir)
        effective_dir = proj_dir
    _append_direction(session, effective_dir, acc)


def _resolve_note_or_source(session: TargetResolverSession, norm: dict[str, Any], acc: _ChainAcc) -> None:
    note_id = norm["id"]
    rec = _read_managed_card(session, "note", note_id)
    role = environment_notes.note_role(rec)
    if norm["kind"] == "source":
        if role != "environment":
            raise ContextScopeError("Источник должен ссылаться на заметку с маркером environment/v1.")
        source_key = norm["sourceKey"]
        lines = environment_notes.declared_source_lines(rec["body"], body_start=rec["body_start"]).get(source_key)
        if not lines:
            raise ContextScopeError(f"Ключ источника {source_key} не объявлен в разделе источников окружения.")
        acc.add(
            {"kind": "source", "id": note_id, "sourceKey": source_key}, str(rec["revision"]),
            {"kind": "source", "id": note_id, "sourceKey": source_key, "declaredLines": list(lines)},
        )
    acc.add_id("note", note_id, str(rec["revision"]), role=role, direction=rec.get("direction"))
    _append_direction(session, rec.get("direction"), acc)


def _verify_weekly_review_period(wr_rec: Mapping[str, Any], closed: Mapping[str, Any] | None) -> None:
    if closed is None:
        raise ContextScopeError("Недельный обзор должен ссылаться на закрытый план.")
    start_date, end_date = storage.iso_date(wr_rec.get("period_start")), storage.iso_date(wr_rec.get("period_end"))
    tz_name = _nonempty_str(wr_rec.get("timezone"))
    if start_date is None or end_date is None or end_date < start_date or (end_date - start_date).days > 6 or tz_name is None:
        raise ContextScopeError("Период недельного обзора не согласуется с границами закрытого снимка.")
    try:
        zone = timezone.utc if tz_name == "UTC" else ZoneInfo(tz_name)
        plan_closed = _parse_iso_dt(str(closed["closedAt"]))
        wr_closed = _parse_iso_dt(str(wr_rec["closed_at"])) if wr_rec.get("closed_at") is not None else None
    except (ValueError, TypeError, KeyError, ZoneInfoNotFoundError) as error:
        raise ContextScopeError("Некорректный часовой пояс или дата закрытия снимка.") from error
    if plan_closed.tzinfo is None or end_date > plan_closed.astimezone(zone).date():
        raise ContextScopeError("Период недельного обзора выходит за дату закрытия плана.")
    if wr_closed is not None and (wr_closed.tzinfo is None or wr_closed != plan_closed):
        raise ContextScopeError("Момент закрытия в недельном обзоре расходится с планом.")


def _resolve_weekly_review(session: TargetResolverSession, target_id: str, acc: _ChainAcc) -> None:
    root = session.root
    issue = _call_lookup(
        lambda: reports_api.resolve_report_issue_target(root, "weekly_review", target_id),
        f"Не удалось подтвердить недельный обзор {target_id}.",
    )
    if issue is None:
        raise ContextScopeError(f"Недельный обзор с ID {target_id} не найден.")
    wr_rec = _read_managed_card(session, "weekly_review", target_id)
    plan_id = _nonempty_str((issue.get("plan_id") if "plan_id" in issue else issue.get("planId")) or wr_rec.get("plan_id"))
    if plan_id is None:
        raise ContextScopeError("Недельный обзор должен указывать plan_id.")
    plan_rec, plan_rev = _resolve_plan(session, plan_id)
    try:
        closed = planning_api.closed_metadata(plan_rec, root=root)
        if closed is not None:
            planning_api.frozen_rows(plan_rec, closed, root=root)
    except (storage.ConflictError, ValueError) as error:
        raise ContextScopeError(f"Не удалось проверить снимок закрытого плана {plan_id}.") from error
    _verify_weekly_review_period(wr_rec, closed)
    acc.add_id("weekly_review", target_id, str(issue["revision"]), plan_id=plan_id)
    acc.add_id("plan", plan_id, plan_rev)


def _resolve_gantt_group(session: TargetResolverSession, target_id: str, acc: _ChainAcc) -> None:
    _ensure_global_unique(session, "gantt_group", target_id)
    root = session.root
    group = _call_lookup(
        lambda: planning_api.read_saved_gantt_group(root, target_id),
        f"Не удалось прочитать сохранённую группу {target_id}.",
    )
    if group is None:
        raise ContextScopeError(f"Сохранённая группа плана с ID {target_id} не найдена.")
    plan_id = _nonempty_str(group.get("plan_id") if "plan_id" in group else group.get("planId"))
    group_key = _nonempty_str(group.get("group_key") if "group_key" in group else group.get("groupKey"))
    rev = _nonempty_str(group.get("revision"))
    if plan_id is None or group_key is None or rev is None or planning_api.group_card_id(plan_id, group_key) != target_id:
        raise ContextScopeError(f"Некорректные реквизиты группы плана {target_id}.")
    _, plan_rev = _resolve_plan(session, plan_id)
    acc.add_id("gantt_group", target_id, rev, plan_id=plan_id, group_key=group_key)
    acc.add_id("plan", plan_id, plan_rev)


def _resolve_report_target(session: TargetResolverSession, norm: dict[str, Any], acc: _ChainAcc) -> None:
    kind, target_id = norm["kind"], norm["id"]
    _ensure_global_unique(session, kind, target_id)
    root = session.root
    index = session.index()
    if kind == "report_series":
        res = _call_lookup(lambda: reports_api.resolve_report_series_target(root, target_id), f"Не удалось подтвердить {kind} {target_id}.")
    elif kind == "report_issue":
        res = _call_lookup(lambda: reports_api.resolve_report_issue_target(root, "report_issue", target_id), f"Не удалось подтвердить {kind} {target_id}.")
    else:
        expected_path = _call_lookup(lambda: {"p": reports_api.template_path(root, target_id, norm["version"])}, f"Некорректный ID шаблона {target_id}.")
        res = _call_lookup(lambda: reports_api.resolve_report_template_target(root, target_id, norm["version"]), f"Не удалось подтвердить {kind} {target_id}.")
    if res is None:
        raise ContextScopeError(f"Объект {kind} с ID {target_id} не найден.")
    if kind == "report_template":
        ver = norm["version"]
        assert expected_path is not None
        if any(claimed_ver == ver and path != expected_path["p"] for path, claimed_ver in index.templates.get(target_id, ())):
            raise ContextScopeError(f"Версия v{ver} шаблона {target_id} найдена по постороннему пути.")
        step = {"kind": "report_template", "id": target_id, "version": ver}
        acc.add(step, str(res["revision"]), dict(step))
    elif kind == "report_series":
        acc.add_id("report_series", target_id, str(res["revision"]))
    else:
        raw_series = res.get("series_id") if "series_id" in res else res.get("seriesId")
        series_id = _nonempty_str(raw_series) if raw_series is not None else None
        if raw_series is not None and series_id is None:
            raise ContextScopeError("Некорректный series_id выпуска отчёта.")
        acc.add_id("report_issue", target_id, str(res["revision"]), series_id=series_id)
        if series_id is not None:
            _resolve_report_target(session, {"kind": "report_series", "id": series_id}, acc)


def _resolve_key_result(session: TargetResolverSession, target_id: str, acc: _ChainAcc) -> None:
    rec = _read_managed_card(session, "key_result", target_id)
    kr_dir, obj_id = _nonempty_str(rec.get("direction")), rec.get("objective_id")
    if kr_dir is None:
        raise ContextScopeError("Ключевой результат должен указывать направление.")
    acc.add_id("key_result", target_id, str(rec["revision"]), objective_id=obj_id, direction=kr_dir)
    if obj_id is not None:
        clean_obj = _nonempty_str(obj_id)
        if clean_obj is None:
            raise ContextScopeError("Некорректный objective_id в ключевом результате.")
        if _resolve_objective_steps(session, clean_obj, acc) != kr_dir:
            raise ContextScopeError("Направление ключевого результата не совпадает с направлением его цели.")
    else:
        _append_direction(session, kr_dir, acc)


def _copy_resolution(res: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "target": dict(res["target"]),
        "chain": [dict(step) for step in res["chain"]],
        "scopeFingerprint": str(res["scopeFingerprint"]),
        "revisions": [{"target": dict(entry["target"]), "revision": entry["revision"]} for entry in res["revisions"]],
    }


def _resolve_chain(session: TargetResolverSession, norm: dict[str, Any]) -> dict[str, Any]:
    if not session.root.is_dir():
        raise ContextScopeError("Каталог хранилища не найден.")
    kind = norm["kind"]
    acc = _ChainAcc()
    if kind != "vault":
        if kind == "direction":
            _append_direction(session, norm["id"], acc)
        elif kind == "project":
            rec = _read_managed_card(session, "project", norm["id"])
            acc.add_id("project", norm["id"], str(rec["revision"]), direction=rec.get("direction"))
            _append_direction(session, rec.get("direction"), acc)
        elif kind == "task":
            _resolve_task_steps(session, norm["id"], acc)
        elif kind in ("note", "source"):
            _resolve_note_or_source(session, norm, acc)
        elif kind in ("person", "team"):
            _ensure_global_unique(session, kind, norm["id"])
            msg = f"Конфликт идентификатора в каталоге людей: {norm['id']}."
            p_index = session.people_index()
            resolved = _call_lookup(lambda: people_api.resolve_indexed_context_target(p_index, kind, norm["id"]), msg)
            other_kind = "team" if kind == "person" else "person"
            other = _call_lookup(lambda: people_api.resolve_indexed_context_target(p_index, other_kind, norm["id"]), msg)
            if resolved is None or other is not None:
                raise ContextScopeError(f"Не удалось однозначно подтвердить {kind} с ID {norm['id']}.")
            acc.add_id(kind, norm["id"], str(resolved["revision"]))
        elif kind == "plan":
            _, plan_rev = _resolve_plan(session, norm["id"])
            acc.add_id("plan", norm["id"], plan_rev)
        elif kind == "objective":
            _resolve_objective_steps(session, norm["id"], acc)
        elif kind == "key_result":
            _resolve_key_result(session, norm["id"], acc)
        elif kind == "gantt_group":
            _resolve_gantt_group(session, norm["id"], acc)
        elif kind == "weekly_review":
            _resolve_weekly_review(session, norm["id"], acc)
        else:
            _resolve_report_target(session, norm, acc)
    seen_nodes: set[tuple[str, str | None, int | None]] = set()
    for step in acc.chain:
        node_key = (step["kind"], cast("str | None", step.get("id")), cast("int | None", step.get("version")))
        if node_key in seen_nodes:
            raise ContextScopeError("Обнаружен цикл в цепочке принадлежности цели.")
        seen_nodes.add(node_key)
    acc.add({"kind": "vault"}, None, {"kind": "vault"})
    return {"target": norm, "chain": acc.chain, "scopeFingerprint": _scope_fingerprint(acc.structural), "revisions": acc.revisions}


class TargetResolverSession:
    """Per-operation target index, card cache, and chain resolution cache under caller's lock."""

    def __init__(self, root: str | Path) -> None:
        self.root: Path = Path(root).resolve()
        self._pending: storage.PreviousVersions | None = None
        self._index: _TargetIndex | None = None
        self._people_index: people_api.PeopleTargetIndex | None = None
        self._managed_cache: dict[tuple[str, str], Mapping[str, Any]] = {}
        self._chain_cache: dict[tuple[Any, ...], dict[str, Any] | ContextScopeError] = {}

    def pending(self) -> storage.PreviousVersions:
        if self._pending is None:
            self._pending = storage.previous_versions(self.root)
        return self._pending

    def index(self) -> _TargetIndex:
        if self._index is None:
            self._index = _scan_index(self.root, self.pending())
        return self._index

    def people_index(self) -> people_api.PeopleTargetIndex:
        if self._people_index is None:
            self._people_index = people_api.index_people_targets(self.root, pending=self.pending())
        return self._people_index

    def get_managed(self, expected_kind: str, identifier: str) -> Mapping[str, Any] | None:
        return self._managed_cache.get((expected_kind, identifier))

    def put_managed(self, expected_kind: str, identifier: str, record: Mapping[str, Any]) -> None:
        self._managed_cache[(expected_kind, identifier)] = record

    def read_managed_card(self, expected_kind: str, identifier: str) -> Mapping[str, Any]:
        """Resolve and cache a unique managed vault card for expected_kind and identifier."""
        return _read_managed_card(self, expected_kind, identifier)

    def resolve(self, target: object) -> dict[str, Any]:
        """Validate target and resolve its unique chain, fingerprint, and revisions."""
        try:
            norm = validate_target_dict(target)
        except ValueError as error:
            raise ContextScopeError(str(error)) from error
        key = personalization_api.target_key(norm)
        cached = self._chain_cache.get(key)
        if cached is not None:
            if isinstance(cached, ContextScopeError):
                raise ContextScopeError(str(cached), code=cached.code)
            return _copy_resolution(cached)
        try:
            result = _resolve_chain(self, norm)
        except ContextScopeError as error:
            self._chain_cache[key] = error
            raise
        self._chain_cache[key] = result
        return _copy_resolution(result)

    def scope_checker(self, *, normalize_error_code: bool = False) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
        """Return a scope checker callable backed by this TargetResolverSession."""
        def _check(target_or_binding: Mapping[str, Any]) -> dict[str, Any]:
            target = (
                target_or_binding["target"]
                if "target" in target_or_binding and "kind" not in target_or_binding
                else target_or_binding
            )
            try:
                return self.resolve(target)
            except ContextScopeError as exc:
                if normalize_error_code:
                    raise ContextScopeError(exc.code, code=exc.code) from exc
                raise

        return _check


def load_context_book_for_session(
    vault_root: Path,
    session: TargetResolverSession,
    *,
    now: str | None = None,
    require_scopes: bool = True,
    normalize_error_code: bool = False,
) -> personalization_api.ContextBook:
    """Load ContextBook under caller's lock sharing one TargetResolverSession."""
    return personalization_api.load_context_book(
        vault_root,
        now=now,
        scope_checker=session.scope_checker(normalize_error_code=normalize_error_code) if require_scopes else None,
        require_scopes=require_scopes,
        use_lock=False,
    )


def make_target_resolver_session(root: str | Path) -> TargetResolverSession:
    """Create a per-operation TargetResolverSession under caller's vault lock."""
    return TargetResolverSession(root)


def resolve_target_chain(root: str | Path, target: object, *, use_lock: bool = True) -> dict[str, Any]:
    """Validate target and resolve its unique chain, structural fingerprint, and revisions."""
    try:
        validate_target_dict(target)
    except ValueError as error:
        raise ContextScopeError(str(error)) from error
    vault_root = Path(root).resolve()
    if use_lock:
        with storage.vault_lock(vault_root, write=False):
            return TargetResolverSession(vault_root).resolve(target)
    return TargetResolverSession(vault_root).resolve(target)


def context_target_chain(root: str | Path, target: object) -> dict[str, Any]:
    """Public vault facade entrypoint for context target chain resolution."""
    return resolve_target_chain(root, target, use_lock=True)

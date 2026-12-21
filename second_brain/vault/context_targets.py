"""Target validation, chain resolution, and structural fingerprinting for context skills."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Callable, Mapping, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..core import environment_notes, state_store, storage
from ..okr import api as okr_api
from ..people import api as people_api
from ..planning import api as planning_api
from ..reports import api as reports_api

TARGET_KINDS: tuple[str, ...] = (
    "vault", "direction", "project", "task", "note", "source", "person", "team",
    "plan", "objective", "key_result", "gantt_group", "weekly_review",
    "report_issue", "report_series", "report_template",
)
_TARGET_KIND_SET: frozenset[str] = frozenset(TARGET_KINDS)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")
_NON_PEOPLE_FOLDERS: tuple[str, ...] = (
    *storage.KINDS.values(), "Tasks", "Plans", "Reports", reports_api.SERIES, reports_api.TEMPLATES,
)
_SCOPES: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(storage.KINDS, tuple(storage.KINDS.values())),
    "task": ("Tasks",), "plan": ("Plans",), "key_result": ("Plans/OKR",),
    "objective": ("Plans/OKR",), "gantt_group": (planning_api.GROUP_FOLDER,),
    "weekly_review": ("Reports",), "report_issue": ("Reports",),
    "report_series": (reports_api.SERIES,), "report_template": (reports_api.TEMPLATES,),
}
_OPTIONAL_SCALARS: dict[str, tuple[str, ...]] = {
    "direction": (), "note": (), "project": (), "task": planning_api.TASK_SCALARS,
    "plan": (planning_api.CYCLE_SEAL,), "objective": ("plan_id",),
    "weekly_review": (*storage.WEEKLY_REPORT_FIELDS, "closed_at"),
}
_MANAGED_TYPES: frozenset[str] = frozenset(_SCOPES)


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


def _validate_target_id(value: object) -> str:
    if not isinstance(value, str) or not value or not value.strip() or len(value) > 128:
        raise ValueError("Target id must be 1..128 non-empty characters.")
    if _CONTROL_CHARS_RE.search(value) or value.splitlines() != [value]:
        raise ValueError("Target id must be a single line without control characters.")
    return value


def validate_target_dict(target: object) -> dict[str, Any]:
    """Validate and normalize a Target JSON mapping without inspecting the vault."""
    if not isinstance(target, Mapping):
        raise ValueError("Target must be a JSON object.")
    kind = target.get("kind")
    if not isinstance(kind, str) or kind not in _TARGET_KIND_SET:
        raise ValueError("Unsupported target kind.")
    keys = set(target.keys())
    if kind == "vault":
        if keys != {"kind"}:
            raise ValueError("Vault target must contain only 'kind'.")
        return {"kind": "vault"}
    if kind == "source":
        if keys != {"kind", "id", "sourceKey"}:
            raise ValueError("Source target must contain exact keys 'kind', 'id', 'sourceKey'.")
        return {"kind": "source", "id": _validate_target_id(target["id"]),
                "sourceKey": environment_notes.validate_source_key(target["sourceKey"])}
    if kind == "report_template":
        if keys != {"kind", "id", "version"}:
            raise ValueError("Report template target must contain exact keys 'kind', 'id', 'version'.")
        version = target["version"]
        if type(version) is not int or version < 1:
            raise ValueError("Report template version must be an integer >= 1.")
        return {"kind": "report_template", "id": _validate_target_id(target["id"]), "version": version}
    if keys != {"kind", "id"}:
        raise ValueError("Target must contain exact keys 'kind' and 'id'.")
    return {"kind": kind, "id": _validate_target_id(target["id"])}


def _scope_fingerprint(entries: list[dict[str, Any]]) -> str:
    payload = json.dumps(["context-scope-v1", entries], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _nonempty_str(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() and value.splitlines() == [value] else None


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


def _ensure_global_unique(root: Path, index: _TargetIndex, kind: str, identifier: str) -> None:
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
    if (_call_lookup(lambda: people_api.resolve_context_target(root, "person", identifier), msg) is not None
            or _call_lookup(lambda: people_api.resolve_context_target(root, "team", identifier), msg) is not None):
        raise ContextScopeError(f"Идентификатор {identifier} конфликтует с карточкой в каталоге людей.")


def _read_managed_card(
    root: Path, index: _TargetIndex, expected_kind: str, identifier: str, pending: storage.PreviousVersions,
) -> Mapping[str, Any]:
    _ensure_global_unique(root, index, expected_kind, identifier)
    claims = index.non_template.get(identifier, [])
    if len(claims) != 1:
        raise ContextScopeError(f"Карточка {expected_kind} с ID {identifier} не найдена.")
    path = claims[0]
    if not any(root / folder in path.parents for folder in _SCOPES[expected_kind]) or path.is_symlink():
        raise ContextScopeError(f"Карточка {expected_kind} с ID {identifier} находится вне допустимого раздела.")
    try:
        data = storage.read_version(path, pending)
        record, _ = (
            okr_api.parse_key_result(path, data) if expected_kind == "key_result"
            else storage.parse_record(path, data, kinds=(expected_kind,), optional_scalars=_OPTIONAL_SCALARS[expected_kind])
        )
        state_store.apply_revision(root, record)
    except (OSError, ValueError, TypeError, storage.UnmanagedMarkdown, storage.UnsupportedSchema) as error:
        raise ContextScopeError(f"Не удалось прочитать карточку {expected_kind} с ID {identifier}.") from error
    if record["type"] != expected_kind or record["id"] != identifier:
        raise ContextScopeError(f"Карточка не соответствует ожидаемому типу {expected_kind}.")
    return cast("Mapping[str, Any]", record)


def _resolve_plan(root: Path, index: _TargetIndex, plan_id: str, pending: storage.PreviousVersions) -> tuple[Mapping[str, Any], str]:
    rec = _read_managed_card(root, index, "plan", plan_id, pending)
    try:
        planning_api.closed_metadata(rec, root=root)
    except (storage.ConflictError, ValueError) as error:
        raise ContextScopeError(f"Повреждены метаданные закрытого плана {plan_id}.") from error
    return rec, str(rec["revision"])


def _append_direction(
    root: Path, index: _TargetIndex, raw_dir: object, pending: storage.PreviousVersions, acc: _ChainAcc,
) -> None:
    if raw_dir is None:
        return
    direction_id = _nonempty_str(raw_dir)
    if direction_id is None:
        raise ContextScopeError("Некорректный идентификатор направления в карточке.")
    rec = _read_managed_card(root, index, "direction", direction_id, pending)
    acc.add_id("direction", direction_id, str(rec["revision"]))


def _resolve_objective_steps(
    root: Path, index: _TargetIndex, objective_id: str, pending: storage.PreviousVersions, acc: _ChainAcc,
) -> str:
    rec = _read_managed_card(root, index, "objective", objective_id, pending)
    direction_id, plan_id = _nonempty_str(rec.get("direction")), _nonempty_str(rec.get("plan_id"))
    if direction_id is None or plan_id is None:
        raise ContextScopeError("Цель OKR должна указывать корректные direction и plan_id.")
    _resolve_plan(root, index, plan_id, pending)
    acc.add_id("objective", objective_id, str(rec["revision"]), plan_id=plan_id, direction=direction_id)
    _append_direction(root, index, direction_id, pending, acc)
    return direction_id


def _resolve_task_steps(
    root: Path, index: _TargetIndex, task_id: str, pending: storage.PreviousVersions, acc: _ChainAcc,
) -> None:
    rec = _read_managed_card(root, index, "task", task_id, pending)
    project_id, task_dir = rec.get("project"), rec.get("direction")
    if task_dir is not None and _nonempty_str(task_dir) is None:
        raise ContextScopeError("Некорректное направление задачи.")
    acc.add_id("task", task_id, str(rec["revision"]), project=project_id, direction=task_dir)
    effective_dir: object = task_dir
    if project_id is not None:
        clean_proj = _nonempty_str(project_id)
        if clean_proj is None:
            raise ContextScopeError("Некорректный проект задачи.")
        proj_rec = _read_managed_card(root, index, "project", clean_proj, pending)
        proj_dir = proj_rec.get("direction")
        if task_dir is not None and (proj_dir is None or proj_dir != task_dir):
            raise ContextScopeError("Направление задачи не согласуется с направлением её проекта.")
        acc.add_id("project", clean_proj, str(proj_rec["revision"]), direction=proj_dir)
        effective_dir = proj_dir
    _append_direction(root, index, effective_dir, pending, acc)


def _resolve_note_or_source(
    root: Path, index: _TargetIndex, norm: dict[str, Any], pending: storage.PreviousVersions, acc: _ChainAcc,
) -> None:
    note_id = norm["id"]
    rec = _read_managed_card(root, index, "note", note_id, pending)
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
    _append_direction(root, index, rec.get("direction"), pending, acc)


def _verify_weekly_review_period(wr_rec: Mapping[str, Any], closed: Mapping[str, Any] | None) -> None:
    if closed is None:
        raise ContextScopeError("Недельный обзор должен ссылаться на закрытый план.")
    start_date, end_date = storage.iso_date(wr_rec.get("period_start")), storage.iso_date(wr_rec.get("period_end"))
    tz_name = _nonempty_str(wr_rec.get("timezone"))
    if start_date is None or end_date is None or end_date < start_date or (end_date - start_date).days > 6 or tz_name is None:
        raise ContextScopeError("Период недельного обзора не согласуется с границами закрытого снимка.")
    try:
        zone = timezone.utc if tz_name == "UTC" else ZoneInfo(tz_name)
        plan_closed = datetime.fromisoformat(str(closed["closedAt"]))
        wr_closed = datetime.fromisoformat(str(wr_rec["closed_at"])) if wr_rec.get("closed_at") is not None else None
    except (ValueError, TypeError, KeyError, ZoneInfoNotFoundError) as error:
        raise ContextScopeError("Некорректный часовой пояс или дата закрытия снимка.") from error
    if plan_closed.tzinfo is None or end_date > plan_closed.astimezone(zone).date():
        raise ContextScopeError("Период недельного обзора выходит за дату закрытия плана.")
    if wr_closed is not None and (wr_closed.tzinfo is None or wr_closed != plan_closed):
        raise ContextScopeError("Момент закрытия в недельном обзоре расходится с планом.")


def _resolve_weekly_review(
    root: Path, index: _TargetIndex, target_id: str, pending: storage.PreviousVersions, acc: _ChainAcc,
) -> None:
    issue = _call_lookup(
        lambda: reports_api.resolve_report_issue_target(root, "weekly_review", target_id),
        f"Не удалось подтвердить недельный обзор {target_id}.",
    )
    if issue is None:
        raise ContextScopeError(f"Недельный обзор с ID {target_id} не найден.")
    wr_rec = _read_managed_card(root, index, "weekly_review", target_id, pending)
    plan_id = _nonempty_str((issue.get("plan_id") if "plan_id" in issue else issue.get("planId")) or wr_rec.get("plan_id"))
    if plan_id is None:
        raise ContextScopeError("Недельный обзор должен указывать plan_id.")
    plan_rec, plan_rev = _resolve_plan(root, index, plan_id, pending)
    try:
        closed = planning_api.closed_metadata(plan_rec, root=root)
        if closed is not None:
            planning_api.frozen_rows(plan_rec, closed, root=root)
    except (storage.ConflictError, ValueError) as error:
        raise ContextScopeError(f"Не удалось проверить снимок закрытого плана {plan_id}.") from error
    _verify_weekly_review_period(wr_rec, closed)
    acc.add_id("weekly_review", target_id, str(issue["revision"]), plan_id=plan_id)
    acc.add_id("plan", plan_id, plan_rev)


def _resolve_gantt_group(
    root: Path, index: _TargetIndex, target_id: str, pending: storage.PreviousVersions, acc: _ChainAcc,
) -> None:
    _ensure_global_unique(root, index, "gantt_group", target_id)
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
    _, plan_rev = _resolve_plan(root, index, plan_id, pending)
    acc.add_id("gantt_group", target_id, rev, plan_id=plan_id, group_key=group_key)
    acc.add_id("plan", plan_id, plan_rev)


def _resolve_report_target(root: Path, index: _TargetIndex, norm: dict[str, Any], acc: _ChainAcc) -> None:
    kind, target_id = norm["kind"], norm["id"]
    _ensure_global_unique(root, index, kind, target_id)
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
            _resolve_report_target(root, index, {"kind": "report_series", "id": series_id}, acc)


def _resolve_key_result(
    root: Path, index: _TargetIndex, target_id: str, pending: storage.PreviousVersions, acc: _ChainAcc,
) -> None:
    rec = _read_managed_card(root, index, "key_result", target_id, pending)
    kr_dir, obj_id = _nonempty_str(rec.get("direction")), rec.get("objective_id")
    if kr_dir is None:
        raise ContextScopeError("Ключевой результат должен указывать направление.")
    acc.add_id("key_result", target_id, str(rec["revision"]), objective_id=obj_id, direction=kr_dir)
    if obj_id is not None:
        clean_obj = _nonempty_str(obj_id)
        if clean_obj is None:
            raise ContextScopeError("Некорректный objective_id в ключевом результате.")
        if _resolve_objective_steps(root, index, clean_obj, pending, acc) != kr_dir:
            raise ContextScopeError("Направление ключевого результата не совпадает с направлением его цели.")
    else:
        _append_direction(root, index, kr_dir, pending, acc)


def _resolve_chain(root: Path, norm: dict[str, Any]) -> dict[str, Any]:
    if not root.is_dir():
        raise ContextScopeError("Каталог хранилища не найден.")
    kind = norm["kind"]
    acc = _ChainAcc()
    if kind != "vault":
        pending = storage.previous_versions(root)
        index = _scan_index(root, pending)
        if kind == "direction":
            _append_direction(root, index, norm["id"], pending, acc)
        elif kind == "project":
            rec = _read_managed_card(root, index, "project", norm["id"], pending)
            acc.add_id("project", norm["id"], str(rec["revision"]), direction=rec.get("direction"))
            _append_direction(root, index, rec.get("direction"), pending, acc)
        elif kind == "task":
            _resolve_task_steps(root, index, norm["id"], pending, acc)
        elif kind in ("note", "source"):
            _resolve_note_or_source(root, index, norm, pending, acc)
        elif kind in ("person", "team"):
            _ensure_global_unique(root, index, kind, norm["id"])
            msg = f"Конфликт идентификатора в каталоге людей: {norm['id']}."
            resolved = _call_lookup(lambda: people_api.resolve_context_target(root, kind, norm["id"]), msg)
            other_kind = "team" if kind == "person" else "person"
            other = _call_lookup(lambda: people_api.resolve_context_target(root, other_kind, norm["id"]), msg)
            if resolved is None or other is not None:
                raise ContextScopeError(f"Не удалось однозначно подтвердить {kind} с ID {norm['id']}.")
            acc.add_id(kind, norm["id"], str(resolved["revision"]))
        elif kind == "plan":
            _, plan_rev = _resolve_plan(root, index, norm["id"], pending)
            acc.add_id("plan", norm["id"], plan_rev)
        elif kind == "objective":
            _resolve_objective_steps(root, index, norm["id"], pending, acc)
        elif kind == "key_result":
            _resolve_key_result(root, index, norm["id"], pending, acc)
        elif kind == "gantt_group":
            _resolve_gantt_group(root, index, norm["id"], pending, acc)
        elif kind == "weekly_review":
            _resolve_weekly_review(root, index, norm["id"], pending, acc)
        else:
            _resolve_report_target(root, index, norm, acc)
    seen_nodes: set[tuple[str, str | None, int | None]] = set()
    for step in acc.chain:
        node_key = (step["kind"], cast("str | None", step.get("id")), cast("int | None", step.get("version")))
        if node_key in seen_nodes:
            raise ContextScopeError("Обнаружен цикл в цепочке принадлежности цели.")
        seen_nodes.add(node_key)
    acc.add({"kind": "vault"}, None, {"kind": "vault"})
    return {"target": norm, "chain": acc.chain, "scopeFingerprint": _scope_fingerprint(acc.structural), "revisions": acc.revisions}


def resolve_target_chain(root: str | Path, target: object, *, use_lock: bool = True) -> dict[str, Any]:
    """Validate target and resolve its unique chain, structural fingerprint, and revisions."""
    try:
        norm = validate_target_dict(target)
    except ValueError as error:
        raise ContextScopeError(str(error)) from error
    vault_root = Path(root).resolve()
    if use_lock:
        with storage.vault_lock(vault_root, write=False):
            return _resolve_chain(vault_root, norm)
    return _resolve_chain(vault_root, norm)


def context_target_chain(root: str | Path, target: object) -> dict[str, Any]:
    """Public vault facade entrypoint for context target chain resolution."""
    return resolve_target_chain(root, target, use_lock=True)

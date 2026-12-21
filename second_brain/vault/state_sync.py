"""Full read-only state and archive pairing diagnostics (Stage 1A.1 state_sync)."""

from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from typing import Any, Collection, Mapping, Sequence
import unicodedata

from . import context_state_sync
from ..core import archive_reader, linked_facts, project_layout, state_store, storage
from ..inbox import api as inbox_api
from ..okr import api as okr_api
from ..people import api as people_api
from ..personalization import api as personalization
from ..planning import api as planning
from ..project_records import api as project_records
from ..projects import api as projects
from ..reports import api as reports

_HEX64 = re.compile(r"[0-9a-f]{64}")
_UNDO_HEX64 = re.compile(r"([0-9a-f]{64})\.undo")
_SYNC_CONFLICT_PATTERNS = (
    re.compile(r"^(?P<base>.+?)\.sync-conflict-[A-Za-z0-9._-]+$", re.IGNORECASE),
    re.compile(r"^(?P<base>.+?)\s+\((?:conflicted copy|conflict|конфликт(?:ующая)? копия|копия с конфликтом)[^)]*\)(?:\s*\(\d+\))?$", re.IGNORECASE),
    re.compile(r"^(?P<base>.+?)(?:\s*[-_]\s*|\s+)(?:copy|копия)(?:\s+\d+|\s*\(\d+\))?$", re.IGNORECASE),
    re.compile(r"^(?P<base>.+?)\s+(?P<num>\d+)$"),
)
_PARENS_NUM = re.compile(r"^(?P<base>.+?)\s+\(\d+\)$")
_PARENS_HOST = re.compile(r"^(?P<base>.+?)\s*\([A-Za-z0-9._' -]{2,64}\)$")
_ARCHIVE_DISALLOWED_BUCKETS = frozenset({"preference", "capture", "receipt", "card_question", "owner"})
_CARD_FIELDS: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(storage.KINDS, ()), "person": (*storage.PERSON_OPTIONAL_SCALARS, "contacts"),
    "team": storage.TEAM_OPTIONAL_SCALARS, "task": planning.TASK_SCALARS, "plan": (planning.CYCLE_SEAL,),
    "objective": ("plan_id",), "key_result": okr_api.KR_FIELDS, "gantt_group": planning.GROUP_FIELDS,
    "report_issue": reports.ISSUE_FIELDS, "report_series": reports.SERIES_FIELDS,
    "weekly_review": ("plan_id",), "report_template": reports.TEMPLATE_FIELDS,
}
_ARCHIVE_SCOPES: dict[str, tuple[str, ...]] = {
    "direction": ("Archive/Directions",), "note": ("Archive/Notes",), "project": ("Archive/Projects",),
    "task": ("Archive/Tasks",), "plan": ("Archive/Plans",), "key_result": ("Archive/Plans/OKR",),
    "objective": ("Archive/Plans/OKR",), "gantt_group": (f"Archive/{planning.GROUP_FOLDER}",),
    "person": ("Archive/People",), "team": ("Archive/People",), "report_issue": ("Archive/Reports",),
}


def emit_finding(
    report: Any, severity: str, code: str, path: Path, line: int, message: str,
    *, group: str | None = None, area: str | None = None,
) -> None:
    """Emit a finding via grouped Findings.emit when available, or standard Report methods."""
    if hasattr(report, "emit"):
        report.emit(severity, code, path, line, message, group=group, area=area)
    elif severity == "warn":
        if hasattr(report, "warn"):
            report.warn(code, path, line, message)
    else:
        (report.unreadable if severity == "unreadable" else report.add)(code, path, line, message)


def _err(report: Any, code: str, path: Path, msg: str, group: str) -> None:
    emit_finding(report, "error", code, path, 0, msg, group=group)


def _unr(report: Any, path: Path, msg: str, group: str, area: str) -> None:
    emit_finding(report, "unreadable", "state.unreadable", path, 0, msg, group=group, area=area)


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _is_ignored(entry: os.DirEntry[str]) -> bool:
    return entry.name == ".DS_Store" and not entry.is_symlink()


def detect_conflict_stem(stem: str, *, allow_parens_num: bool = False) -> tuple[str, bool]:
    """Return (normalized_base_stem, has_conflict_hint)."""
    clean = _nfc(stem)
    patterns = (*_SYNC_CONFLICT_PATTERNS, *((_PARENS_NUM,) if not allow_parens_num else ()), _PARENS_HOST)
    for pattern in patterns:
        if match := pattern.match(clean):
            return match.group("base"), True
    return clean, False


def is_valid_archive_state_name(actual_name: str, entity_id: str) -> bool:
    """Allow `<base>.json` or `<base>-<N>.json` (N >= 2), even if entity_id ends with `-2`."""
    expected_name, actual = _nfc(state_store.filename_for(entity_id)), _nfc(actual_name)
    if actual == expected_name:
        return True
    if not actual.lower().endswith(".json"):
        return False
    prefix = expected_name[:-5] + "-"
    suffix = actual[:-5][len(prefix):] if actual[:-5].startswith(prefix) else ""
    return suffix.isascii() and suffix.isdigit() and int(suffix) >= 2


def _conflict_for_expected_stem(actual_name: str, expected_stem: str, *, allow_archive_numbered: bool = False) -> bool:
    actual = _nfc(actual_name)
    if not actual.lower().endswith(".json"):
        return detect_conflict_stem(Path(actual).stem)[1]
    actual_stem, expected = actual[:-5], _nfc(expected_stem)
    if allow_archive_numbered and is_valid_archive_state_name(actual, expected_stem):
        return False
    base, hinted = detect_conflict_stem(actual_stem)
    if hinted and base.casefold() == expected.casefold():
        return True
    if actual_stem.casefold().startswith(expected.casefold()) and len(actual_stem) > len(expected):
        tail = actual_stem[len(expected):]
        if tail[0] in (" ", "-", ".", "_"):
            return not (allow_archive_numbered and tail.startswith("-") and tail[1:].isascii() and tail[1:].isdigit() and int(tail[1:]) >= 2)
    return False


def _check_dir_chain(root: Path, relative: str) -> tuple[bool, Path | None]:
    cur = root
    for part in Path(relative).parts:
        cur = cur / part
        if os.path.islink(cur):
            return False, cur
    if not os.path.lexists(cur):
        return True, None
    try:
        info = os.lstat(cur)
    except OSError:
        return False, cur
    return (False, cur) if (stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode)) else (True, cur)


def _read_regular_bytes(path: Path) -> bytes:
    if os.path.islink(path):
        raise OSError("symlink")
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise OSError("not regular")
    return path.read_bytes()


def _scan_dir_entries(folder: Path, report: Any, *, area: str, group_prefix: str = "state:unreadable") -> tuple[list[os.DirEntry[str]], bool]:
    try:
        with os.scandir(folder) as stream:
            return sorted(stream, key=lambda item: _nfc(item.name)), True
    except OSError:
        _unr(report, folder, "Не удалось прочитать каталог структурированного состояния.", f"{group_prefix}:{folder.as_posix()}", area)
        return [], False


def _emit_unexpected_state_entry(root: Path, entry_path: Path, report: Any, *, area: str) -> None:
    rel = entry_path.relative_to(root).as_posix()
    if os.path.islink(entry_path):
        _unr(report, entry_path, "Обнаружена символическая ссылка в разделе структурированного состояния.", f"state:unreadable:{rel}", area)
        return
    base, hinted = detect_conflict_stem(entry_path.stem if entry_path.is_file() else entry_path.name)
    if hinted:
        _err(report, "state.sync_conflict", entry_path, f"Обнаружена конфликтная копия файла состояния (основа «{base}»).",
             f"state:conflict:{entry_path.parent.relative_to(root).as_posix()}:{base.casefold()}")
    else:
        _err(report, "state.structure", entry_path, "Неожиданный файл или подкаталог в разделе структурированного состояния.", f"state:unexpected:{rel}")


def _read_json_dir(
    root: Path, folder: Path, report: Any, *, area: str, card_question: bool = False,
) -> tuple[list[tuple[Path, dict[str, Any], bytes]], defaultdict[str, list[Path]], bool]:
    entries, listed = _scan_dir_entries(folder, report, area=area)
    rows: list[tuple[Path, dict[str, Any], bytes]] = []
    folded: defaultdict[str, list[Path]] = defaultdict(list)
    unreadable_seen = not listed
    for entry in entries:
        if _is_ignored(entry):
            continue
        ep = Path(entry.path)
        if entry.is_symlink() or not entry.is_file(follow_symlinks=False) or ep.suffix.lower() != ".json":
            unreadable_seen = unreadable_seen or entry.is_symlink()
            _emit_unexpected_state_entry(root, ep, report, area=area)
            continue
        folded[_nfc(entry.name).casefold()].append(ep)
        try:
            raw = _read_regular_bytes(ep)
        except OSError:
            unreadable_seen = True
            _unr(report, ep, "Не удалось прочитать файл структурированного состояния.", f"state:unreadable:{ep.relative_to(root).as_posix()}", area)
            continue
        try:
            doc = dict(inbox_api.parse_card_question(root, ep, raw)) if card_question else json.loads(raw.decode("utf-8"))
            if not isinstance(doc, dict):
                raise ValueError
            rows.append((ep, doc, raw))
        except (UnicodeDecodeError, ValueError, TypeError, storage.ConflictError):
            rel = ep.relative_to(root).as_posix()
            _err(report, "state.structure", ep, f"Проверьте файл структурированного состояния: {rel}", f"state:structure:{rel}")
    return rows, folded, unreadable_seen


def _parse_archived_card(ep: Path, raw: bytes) -> Mapping[str, Any] | None:
    try:
        if b"\ntype: key_result" in raw or b"\rtype: key_result" in raw:
            rec, _ = okr_api.parse_key_result(ep, raw)
        else:
            rec, _ = storage.parse_record(ep, raw, kinds=_CARD_FIELDS)
            if _CARD_FIELDS[rec["type"]]:
                rec, _ = storage.parse_record(ep, raw, kinds=(rec["type"],), optional_scalars=_CARD_FIELDS[rec["type"]])
    except storage.UnmanagedMarkdown:
        return None
    if not people_api.is_single_line(rec["id"]) or not rec["title"].strip():
        raise ValueError
    return rec


def _scan_archive_cards(
    root: Path, report: Any,
) -> tuple[dict[str, list[tuple[Path, int, str]]], dict[tuple[str, str], list[tuple[Path, Mapping[str, Any]]]], bool]:
    archived_ids: defaultdict[str, list[tuple[Path, int, str]]] = defaultdict(list)
    archived_records: defaultdict[tuple[str, str], list[tuple[Path, Mapping[str, Any]]]] = defaultdict(list)
    ok, archive_dir = _check_dir_chain(root, "Archive")
    if not ok:
        _unr(report, archive_dir or (root / "Archive"), "Раздел архива недоступен или является символической ссылкой.", "state:unreadable:Archive", "archive")
        return archived_ids, archived_records, False
    if archive_dir is None:
        return archived_ids, archived_records, True
    complete, stack = True, [archive_dir]
    while stack:
        entries, listed = _scan_dir_entries(stack.pop(), report, area="archive")
        complete = complete and listed
        for entry in entries:
            ep = Path(entry.path)
            rel = ep.relative_to(root).as_posix()
            if _is_ignored(entry) or (entry.is_dir(follow_symlinks=False) and rel in ("Archive/State", "Archive/ProjectHistory", "Archive/DirectionHistory")):
                continue
            if entry.is_symlink():
                _unr(report, ep, "Символическая ссылка в архиве недоступна для проверки.", f"state:unreadable:{rel}", "archive")
                complete = False
            elif entry.is_dir(follow_symlinks=False):
                stack.append(ep)
            elif entry.is_file(follow_symlinks=False) and not entry.name.startswith(".") and ep.suffix.lower() == ".md":
                try:
                    raw = _read_regular_bytes(ep)
                except OSError:
                    _unr(report, ep, "Не удалось прочитать архивную карточку.", f"state:unreadable:{rel}", "archive")
                    complete = False
                    continue
                try:
                    rec = _parse_archived_card(ep, raw)
                except (ValueError, TypeError, AttributeError):
                    emit_finding(report, "error", "record.header", ep, 1, "Проверьте YAML-шапку архивной карточки.", group=f"archive:header:{rel}")
                    continue
                if rec is not None and rec["type"] != "report_template":
                    scopes = _ARCHIVE_SCOPES.get(rec["type"], ())
                    if not scopes or any(root / s in ep.parents for s in scopes):
                        archived_ids[rec["id"]].append((ep, rec["field_lines"]["id"], rec["type"]))
                        archived_records[(rec["type"], rec["id"])].append((ep, rec))
    return archived_ids, archived_records, complete


def _check_raw_readability(root: Path, folder: Path, report: Any, *, area: str, redact_path: Path | None = None, group: str | None = None, recurse_subdirs: bool = False) -> None:
    target = redact_path or folder
    if os.path.islink(folder):
        _unr(report, target, "Недоступный каталог состояния.", group or f"state:unreadable:{target.relative_to(root).as_posix()}", area)
        return
    entries, listed = _scan_dir_entries(folder, report, area=area, group_prefix=group or "state:unreadable")
    for entry in entries if listed else ():
        if _is_ignored(entry):
            continue
        ep = Path(entry.path)
        if recurse_subdirs and not entry.is_symlink() and entry.is_dir(follow_symlinks=False):
            _check_raw_readability(root, ep, report, area=area, recurse_subdirs=False)
            continue
        try:
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                raise OSError
            _read_regular_bytes(ep)
        except OSError:
            err_target = redact_path or ep
            _unr(report, err_target, "Не удалось прочитать файл служебного состояния.", group or f"state:unreadable:{err_target.relative_to(root).as_posix()}", area)
            if redact_path is not None:
                return


def _check_history_corrections_subtree(root: Path, folder: Path, report: Any) -> None:
    rows, _, unreadable_seen = _read_json_dir(root, folder, report, area="settingsState")
    main_digests: dict[str, str] = {}
    undo_docs: list[tuple[Path, str, dict[str, Any]]] = []
    for ep, doc, raw in rows:
        name = _nfc(ep.name)
        is_undo = bool(_UNDO_HEX64.fullmatch(ep.stem) and name.endswith(".undo.json"))
        is_main = bool(_HEX64.fullmatch(ep.stem) and name.endswith(".json") and not is_undo)
        if not is_undo and not is_main:
            _emit_unexpected_state_entry(root, ep, report, area="settingsState")
            continue
        req, hex_id = doc.get("requestId"), (ep.stem[:-5] if is_undo else ep.stem)
        valid_base = doc.get("schema") == 1 and isinstance(req, str) and sha256(req.encode()).hexdigest() == hex_id and isinstance(doc.get("at"), str) and isinstance(doc.get("actor"), str)
        valid_kind = (isinstance(doc.get("reverses"), str) and bool(_HEX64.fullmatch(doc["reverses"]))) if is_undo else (
            isinstance(doc.get("preview"), str) and isinstance(doc.get("files"), list) and isinstance(doc.get("images"), dict)
        )
        if not valid_base or not valid_kind:
            _err(report, "state.structure", ep, "Повреждена квитанция поправки истории.", f"history_corrections:{ep.stem}")
        elif is_undo:
            undo_docs.append((ep, hex_id, doc))
        else:
            main_digests[hex_id] = sha256(raw).hexdigest()
    for undo_path, hex_id, doc in undo_docs:
        if hex_id not in main_digests and not unreadable_seen:
            _err(report, "state.orphan", undo_path, "Не найдена основная квитанция для отметки отмены поправки.", f"history_corrections:{hex_id}")
        elif hex_id in main_digests and main_digests[hex_id] != doc["reverses"]:
            _err(report, "state.pair_drift", undo_path, "Контрольная сумма отменяемой квитанции не совпадает с отметкой отмены.", f"history_corrections:{hex_id}")


def _validate_history_md_origin(md_raw: bytes, archive_rel: str, origin: Mapping[str, Any]) -> bool:
    try:
        lines = md_raw.decode("utf-8").splitlines(keepends=True)
        if not lines or origin.get("revision") != Path(archive_rel).stem[8:]:
            return False
        if "entries" in origin:
            project_layout.validate_entries(origin["entries"])
        original = archive_reader.original_lines(lines, origin)
        occupied: set[int] = set()
        for span in origin["ranges"]:
            a, b, at = (span[k] for k in ("start", "end", "archiveStart"))
            if any(type(n) is not int for n in (a, b, at)) or a < 1 or b < a or at < 2 or at + b - a > len(lines):
                return False
            seg = range(at, at + b - a + 1)
            if occupied.intersection(seg) or sha256("".join(original[at - 1:at + b - a]).encode()).hexdigest() != span["sha256"]:
                return False
            occupied.update(seg)
    except (UnicodeDecodeError, ValueError, KeyError, TypeError, IndexError):
        return False
    return True


def _collect_owner_pointers(
    root: Path, owner_type: str, owner_id: str,
    live_records: Mapping[tuple[str, str], tuple[Path, Mapping[str, Any]]],
    archived_records: Mapping[tuple[str, str], Sequence[tuple[Path, Mapping[str, Any]]]],
    archived_states: Mapping[tuple[str, str], Sequence[tuple[Path, dict[str, Any]]]],
) -> tuple[bool, dict[str, dict[str, Any]]]:
    if (owner_type, owner_id) in live_records:
        try:
            return True, archive_reader.pointers(live_records[(owner_type, owner_id)][1], root=root)
        except storage.ConflictError:
            return True, {}
    arc_matches = archived_records.get((owner_type, owner_id), ())
    if not arc_matches:
        return False, {}
    merged: dict[str, dict[str, Any]] = {}
    try:
        merged.update(archive_reader.pointers(arc_matches[0][1], root=None))
    except storage.ConflictError:
        pass
    for _, state_doc in archived_states.get((owner_type, owner_id), ()):
        for item in state_doc.get("historyArchives", ()) if isinstance(state_doc.get("historyArchives"), list) else ():
            if isinstance(item, dict) and isinstance(item.get("path"), str):
                merged[item["path"]] = item
    return True, merged


def _check_history_state_subtree(
    root: Path, folder: Path, report: Any, *, area: str,
    live_records: Mapping[tuple[str, str], tuple[Path, Mapping[str, Any]]],
    archived_records: Mapping[tuple[str, str], Sequence[tuple[Path, Mapping[str, Any]]]],
    archived_states: Mapping[tuple[str, str], Sequence[tuple[Path, dict[str, Any]]]],
    cards_complete: bool,
) -> None:
    rows, _, _ = _read_json_dir(root, folder, report, area=area)
    bases_ok = all(_check_dir_chain(root, b)[0] for b in ("Archive/ProjectHistory", "Archive/DirectionHistory"))
    for ep, doc, raw in rows:
        if not (_HEX64.fullmatch(ep.stem) and _nfc(ep.name).lower().endswith(".json")):
            _emit_unexpected_state_entry(root, ep, report, area=area)
            continue
        arc_rel, origin = doc.get("archivePath"), doc.get("origin")
        if (doc.get("schema_version") != state_store.SCHEMA_VERSION or doc.get("kind") != "history" or doc.get("id") != ep.stem
                or not isinstance(arc_rel, str) or not archive_reader.archive_path(arc_rel)
                or archive_reader.archive_state_key(arc_rel) != doc["id"] or not isinstance(origin, dict)
                or not isinstance(origin.get("id"), str) or not origin["id"].strip()):
            _err(report, "state.structure", ep, "Повреждён файл метаданных архива истории.", f"history_state:{ep.stem}")
            continue
        group_key = f"history:{arc_rel}"
        try:
            arc_file = storage.inside_vault(root, arc_rel)
            if os.path.islink(arc_file):
                raise ValueError
        except ValueError:
            _unr(report, ep, "Путь к части архива истории указывает на символическую ссылку.", group_key, "archive")
            continue
        if not arc_file.exists():
            if bases_ok:
                _err(report, "state.orphan", ep, "Отсутствует Markdown-часть для метаданных архива истории.", group_key)
            continue
        try:
            md_raw = _read_regular_bytes(arc_file)
        except OSError:
            _unr(report, arc_file, "Не удалось прочитать Markdown-часть архива истории.", group_key, "archive")
            continue
        if not _validate_history_md_origin(md_raw, arc_rel, origin):
            _err(report, "state.pair_drift", ep, "Содержимое части архива истории расходится с метаданными происхождения.", group_key)
            continue
        owner_type = "direction" if archive_reader.archive_kind(arc_rel) == "direction_history" else "project"
        owner_found, ptrs = _collect_owner_pointers(root, owner_type, origin["id"], live_records, archived_records, archived_states)
        if not owner_found:
            if cards_complete:
                _err(report, "state.orphan", ep, "Не найдена карточка-владелец для архива истории.", group_key)
            continue
        pointer = ptrs.get(arc_rel)
        if pointer is None:
            emit_finding(report, "warn", "state.uncertain", ep, 0, "Пара архива истории не связана указателем карточки владельца; требуется проверка происхождения.", group=group_key)
        elif pointer.get("sha256") != sha256(md_raw).hexdigest() or ("originSha256" in pointer and pointer.get("originSha256") != sha256(raw).hexdigest()):
            _err(report, "state.pair_drift", ep, "Контрольная сумма архива истории расходится с указателем в карточке владельца.", group=group_key)


def _validate_domain_fields(
    root: Path, kind: str, state_path: Path, data: Mapping[str, Any], live_card: tuple[Path, Mapping[str, Any]] | None,
    *, report_evidence_issues: Collection[str], plan_seal_issues: Collection[str], report: Any,
) -> None:
    entity_id, group = str(data["id"]), f"entity:{kind}:{data['id']}"
    try:
        if "linkedFacts" in data:
            linked_facts.validate_bindings(data["linkedFacts"])
        if kind in ("project", "direction"):
            if "entries" in data:
                project_layout.validate_entries(data["entries"])
            if "appliedInboxEvents" in data:
                inbox_api.validate_applied_inbox_events(data["appliedInboxEvents"])
            if "briefHistory" in data:
                project_records.validate_brief_history(data["briefHistory"])
            if kind == "project" and "refreshState" in data:
                projects.validate_state(data["refreshState"])
        elif kind == "report_issue" and "sources" in data and not isinstance(data["sources"], list):
            raise ValueError("invalid report sources")
        elif kind == "task" and data.get("resolution") is not None:
            okr_api.validate_resolution_state(data["resolution"], state_path.relative_to(root).as_posix())
    except (ValueError, TypeError, storage.ConflictError) as error:
        _err(report, "state.structure", state_path, str(error), group)
        return
    if live_card is None:
        return
    _, record = live_card
    if kind == "plan":
        has_seal, has_snap = planning.CYCLE_SEAL in record.get("field_lines", {}), "closedSnapshot" in data
        if has_seal and (entity_id in plan_seal_issues or not has_snap) and planning.SNAPSHOT_META not in record.get("body", ""):
            _err(report, "state.pair_drift", state_path, "Снимок закрытого плана в состоянии расходится с карточкой плана.", group)
        elif has_snap and not has_seal:
            _err(report, "state.pair_drift", state_path, "Файл состояния содержит снимок закрытия, но карточка плана не запечатана.", group)
    elif kind == "report_issue" and entity_id in report_evidence_issues and ("sources" in data or record.get("evidence_hash")):
        _err(report, "state.pair_drift", state_path, "Основания выпуска в файле состояния расходятся с карточкой отчёта.", group)


def _check_bucket_directory(root: Path, folder: Path, kind: str, report: Any, *, archived: bool, area: str) -> list[tuple[Path, dict[str, Any], bytes]]:
    rows, folded_names, _ = _read_json_dir(root, folder, report, area=area, card_question=not archived and kind == "card_question")
    for case_group in folded_names.values():
        if len(case_group) > 1:
            for dup in case_group:
                _err(report, "state.sync_conflict", dup, "Обнаружены файлы состояния, различающиеся только регистром имени.",
                     f"state:case:{folder.relative_to(root).as_posix()}:{_nfc(dup.name).casefold()}")
    if not archived and kind == "card_question":
        return rows
    parsed: list[tuple[Path, dict[str, Any], bytes]] = []
    by_id: defaultdict[str, list[tuple[Path, dict[str, Any], bytes]]] = defaultdict(list)
    for ep, obj, raw in rows:
        rel = ep.relative_to(root).as_posix()
        try:
            if obj.get("schema_version") != state_store.SCHEMA_VERSION or obj.get("kind") != kind or not isinstance(obj.get("id"), str) or not obj["id"].strip():
                raise ValueError
            if not archived and kind == "capture":
                state_store.parse_state(root, ep, raw, expected_kind="capture")
            by_id[obj["id"]].append((ep, obj, raw))
        except (ValueError, TypeError, storage.ConflictError):
            _err(report, "state.structure", ep, f"Проверьте файл структурированного состояния: {rel}", f"state:structure:{rel}")
    for entity_id, docs in by_id.items():
        group = f"entity:{kind}:{entity_id}"
        try:
            expected_name = state_store.filename_for(entity_id)
        except ValueError:
            for ep, _, _ in docs:
                _err(report, "state.structure", ep, f"Некорректный ID в файле структурированного состояния: {ep.relative_to(root).as_posix()}", group)
            continue
        expected_stem, multiple = Path(expected_name).stem, len(docs) > 1
        for ep, obj, raw in docs:
            name_ok = is_valid_archive_state_name(ep.name, entity_id) if archived else _nfc(ep.name) == _nfc(expected_name)
            if not name_ok:
                is_dup = multiple or _conflict_for_expected_stem(ep.name, expected_stem, allow_archive_numbered=archived)
                _err(report, "state.sync_conflict" if is_dup else "state.structure", ep,
                     "Обнаружена конкурирующая копия файла состояния." if is_dup else f"Имя файла состояния не совпадает с ID «{entity_id}».", group)
            elif not archived and multiple:
                _err(report, "state.sync_conflict", ep, "Несколько активных файлов состояния указывают на один ID.", group)
            else:
                parsed.append((ep, obj, raw))
    return parsed


def _iter_state_subdirs(root: Path, base_rel: str, report: Any, *, area: str) -> list[tuple[str, Path]]:
    ok_base, base_dir = _check_dir_chain(root, base_rel)
    if not ok_base:
        _unr(report, base_dir or (root / base_rel), "Раздел структурированного состояния недоступен.", f"state:unreadable:{base_rel}", area)
        return []
    entries, listed = _scan_dir_entries(base_dir, report, area=area) if base_dir else ([], False)
    result: list[tuple[str, Path]] = []
    for entry in entries if listed else ():
        if _is_ignored(entry):
            continue
        ep = Path(entry.path)
        if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
            _emit_unexpected_state_entry(root, ep, report, area=area)
        else:
            result.append((_nfc(entry.name), ep))
    return result


def _check_live_state_tree(
    root: Path, report: Any, identities: Mapping[str, Sequence[tuple[Path, int, str]]], *,
    live_records: Mapping[tuple[str, str], tuple[Path, Mapping[str, Any]]],
    archived_ids: Mapping[str, Sequence[tuple[Path, int, str]]],
    archived_records: Mapping[tuple[str, str], Sequence[tuple[Path, Mapping[str, Any]]]],
    archived_states: Mapping[tuple[str, str], Sequence[tuple[Path, dict[str, Any]]]],
    unreadable_kinds: Collection[str], cards_complete: bool, archive_cards_complete: bool,
    report_evidence_issues: Collection[str], plan_seal_issues: Collection[str],
) -> None:
    receipts_incomplete = bool({"sources", "receipts", "vault_folder:Sources/Processed"}.intersection(getattr(report, "incomplete_areas", set())))
    cards_global_incomplete = "cards" in unreadable_kinds
    for bucket, ep in _iter_state_subdirs(root, state_store.STATE_DIR, report, area="settingsState"):
        if bucket == "preferences":
            context_state_sync.check_preferences_bucket(root, ep, report, raw_checker=_check_raw_readability)
        elif bucket == state_store.OP_RECEIPTS_SUBDIR:
            _check_raw_readability(root, ep, report, area="op_receipts")
        elif bucket == "history_corrections":
            _check_history_corrections_subtree(root, ep, report)
        elif bucket == "history_links":
            for lp, doc, _ in _read_json_dir(root, ep, report, area="settingsState")[0]:
                if not (_HEX64.fullmatch(lp.stem) and _nfc(lp.name).lower().endswith(".json")):
                    _emit_unexpected_state_entry(root, lp, report, area="settingsState")
                elif not isinstance(doc.get("items"), list) or not all(isinstance(r, dict) for r in doc["items"]) or any(type(doc.get(k)) is not int for k in ("needsReview", "facts", "cards")):
                    _err(report, "state.structure", lp, "Повреждён файл связей истории разбора.", f"history_links:{lp.stem}")
        elif bucket == "history":
            _check_history_state_subtree(root, ep, report, area="settingsState", live_records=live_records, archived_records=archived_records, archived_states=archived_states, cards_complete=cards_complete and archive_cards_complete)
        elif (kind := state_store.BUCKET_TO_KIND.get(bucket)) is None:
            _emit_unexpected_state_entry(root, ep, report, area="settingsState")
        else:
            for state_path, data, _ in _check_bucket_directory(root, ep, kind, report, archived=False, area="settingsState"):
                if kind in ("capture", "card_question"):
                    continue
                entity_id, group = str(data["id"]), f"entity:{kind}:{data['id']}"
                if kind in ("owner", "receipt"):
                    rel_target = people_api.OWNER_PROFILE_PATH if kind == "owner" else f"Sources/Processed/{entity_id}.md"
                    skip_orphan = ("owner" in unreadable_kinds) if kind == "owner" else receipts_incomplete
                    try:
                        target_ok = storage.inside_vault(root, rel_target).is_file()
                    except (ValueError, OSError):
                        target_ok = False
                    if (kind == "owner" and entity_id != "profile") or (not target_ok and not skip_orphan):
                        _err(report, "state.orphan", state_path, "Не найдена связанная запись для файла структурированного состояния.", group)
                elif any(m[2] == kind for m in identities.get(entity_id, ())):
                    _validate_domain_fields(root, kind, state_path, data, live_records.get((kind, entity_id)), report_evidence_issues=report_evidence_issues, plan_seal_issues=plan_seal_issues, report=report)
                elif any(m[2] == kind for m in archived_ids.get(entity_id, ())):
                    _err(report, "state.pair_drift", state_path, "Активный файл состояния указывает на карточку, перенесённую в архив.", group)
                elif not cards_global_incomplete and kind not in unreadable_kinds and archive_cards_complete:
                    _err(report, "state.orphan", state_path, "Не найдена карточка для файла структурированного состояния.", group)


def _check_archive_state_tree(
    root: Path, report: Any, identities: Mapping[str, Sequence[tuple[Path, int, str]]], *,
    live_records: Mapping[tuple[str, str], tuple[Path, Mapping[str, Any]]],
    archived_ids: Mapping[str, Sequence[tuple[Path, int, str]]],
    archived_records: Mapping[tuple[str, str], Sequence[tuple[Path, Mapping[str, Any]]]],
    unreadable_kinds: Collection[str], cards_complete: bool, archive_cards_complete: bool,
) -> dict[tuple[str, str], list[tuple[Path, dict[str, Any]]]]:
    archived_states: defaultdict[tuple[str, str], list[tuple[Path, dict[str, Any]]]] = defaultdict(list)
    history_folders: list[Path] = []
    for bucket, ep in _iter_state_subdirs(root, state_store.ARCHIVE_STATE_DIR, report, area="archiveState"):
        if bucket == "history":
            history_folders.append(ep)
        elif (kind := state_store.BUCKET_TO_KIND.get(bucket)) is None or kind in _ARCHIVE_DISALLOWED_BUCKETS:
            _emit_unexpected_state_entry(root, ep, report, area="archiveState")
        else:
            for sp, data, _ in _check_bucket_directory(root, ep, kind, report, archived=True, area="archiveState"):
                archived_states[(kind, str(data["id"]))].append((sp, data))
    for (kind, entity_id), docs in archived_states.items():
        group = f"entity:{kind}:{entity_id}"
        arc_matches = [m for m in archived_ids.get(entity_id, ()) if m[2] == kind]
        live_matches = [m for m in identities.get(entity_id, ()) if m[2] == kind]
        for sp, _ in docs:
            if arc_matches and len(docs) > len(arc_matches):
                emit_finding(report, "warn", "state.uncertain", sp, 0, "Несколько архивных файлов состояния относятся к одной архивной карточке.", group=group)
            if live_matches:
                _err(report, "state.pair_drift", sp, "Архивное состояние конфликтует с активной карточкой.", group)
            elif not arc_matches and archive_cards_complete and "cards" not in unreadable_kinds and kind not in unreadable_kinds:
                _err(report, "state.orphan", sp, "Не найдена архивная карточка для файла архивного состояния.", group)
    for hist_dir in history_folders:
        _check_history_state_subtree(root, hist_dir, report, area="archiveState", live_records=live_records, archived_records=archived_records, archived_states=archived_states, cards_complete=cards_complete and archive_cards_complete)
    return archived_states


def _check_card_sync_conflicts(
    report: Any, identities: Mapping[str, Sequence[tuple[Path, int, str]]], archived_ids: Mapping[str, Sequence[tuple[Path, int, str]]],
) -> None:
    for allow_parens, source_map in ((False, identities), (True, archived_ids)):
        for entity_id, entries in source_map.items():
            if len(entries) >= 2:
                bases = [detect_conflict_stem(path.stem, allow_parens_num=allow_parens) for path, _, _ in entries]
                counts: defaultdict[str, int] = defaultdict(int)
                for base, _ in bases:
                    counts[base.casefold()] += 1
                for (path, line, kind), (base, hinted) in zip(entries, bases):
                    if hinted and counts[base.casefold()] >= 2:
                        emit_finding(report, "error", "state.sync_conflict", path, line, f"Обнаружена конфликтная копия карточки с ID «{entity_id}».", group=f"entity:{kind}:{entity_id}")
    for entity_id, entries in identities.items():
        for arc_path, arc_line, arc_kind in archived_ids.get(entity_id, ()):
            if any(k == arc_kind for _, _, k in entries):
                emit_finding(report, "error", "state.sync_conflict", arc_path, arc_line, f"Карточка с ID «{entity_id}» одновременно в активном разделе и в архиве.", group=f"entity:{arc_kind}:{entity_id}")


def scan_state_sync(
    root: Path, report: Any, identities: Mapping[str, Sequence[tuple[Path, int, str]]], *,
    live_records: Mapping[tuple[str, str], tuple[Path, Mapping[str, Any]]] | None = None,
    unreadable_kinds: Collection[str] = (), report_evidence_issues: Collection[str] = (), plan_seal_issues: Collection[str] = (),
) -> dict[str, Any]:
    """Perform full read-only state & archive synchronization checks across Settings/State and Archive/State."""
    for code in sorted(set(personalization.check(root))):
        if not code.startswith("context."):
            _err(report, f"personalization.{code}", root / "Settings", "Проверьте настройки в разделе «Персонализация».", f"personalization:{code}")
    context_state_sync.check_context_sync(root, report)
    live_map = dict(live_records or {})
    archived_ids, archived_records, archive_cards_complete = _scan_archive_cards(root, report)
    for base_rel in ("Archive/ProjectHistory", "Archive/DirectionHistory"):
        ok_base, base_dir = _check_dir_chain(root, base_rel)
        if not ok_base:
            _unr(report, base_dir or (root / base_rel), "Раздел архивной истории недоступен или является символической ссылкой.", f"state:unreadable:{base_rel}", "archive")
        elif base_dir is not None:
            _check_raw_readability(root, base_dir, report, area="archive", recurse_subdirs=True)
    for (kind, entity_id), (_, record) in live_map.items():
        if kind == "plan" and planning.CYCLE_SEAL in record.get("field_lines", {}) and planning.SNAPSHOT_META not in record.get("body", ""):
            sf = state_store.state_path(root, "plan", entity_id)
            if not os.path.lexists(sf) and entity_id in plan_seal_issues:
                _err(report, "state.pair_drift", sf, "Отсутствует файл состояния закрытого плана.", f"entity:plan:{entity_id}")
        elif kind == "report_issue" and entity_id in report_evidence_issues and record.get("evidence_hash") not in (None, "empty"):
            sf = state_store.state_path(root, "report_issue", entity_id)
            if not os.path.lexists(sf):
                _err(report, "state.pair_drift", sf, "Отсутствует файл состояния оснований выпуска.", f"entity:report_issue:{entity_id}")
    cards_complete = not unreadable_kinds
    _check_card_sync_conflicts(report, identities, archived_ids)
    archived_states = _check_archive_state_tree(root, report, identities, live_records=live_map, archived_ids=archived_ids, archived_records=archived_records, unreadable_kinds=unreadable_kinds, cards_complete=cards_complete, archive_cards_complete=archive_cards_complete)
    _check_live_state_tree(root, report, identities, live_records=live_map, archived_ids=archived_ids, archived_records=archived_records, archived_states=archived_states, unreadable_kinds=unreadable_kinds, cards_complete=cards_complete, archive_cards_complete=archive_cards_complete, report_evidence_issues=report_evidence_issues, plan_seal_issues=plan_seal_issues)
    return {"incompleteFields": sorted(getattr(report, "incomplete_areas", set()))}

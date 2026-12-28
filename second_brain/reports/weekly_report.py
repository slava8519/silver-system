"""Publish a weekly review as one vault note with a citation for each finding."""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, datetime, timezone
import hashlib
import ipaddress
import json
from pathlib import Path
import posixpath
import re
from typing import Any, Mapping, cast
from urllib.parse import quote, unquote, urlencode, urlsplit
import uuid
from zoneinfo import ZoneInfo

from ..core import brief, storage
from ..core.types import PLAN_SCALARS
from ..planning.api import Planning, closed_metadata, frozen_rows
from .report_formats import WEEKLY_COLLECTION
from .weekly_evidence import (
    Snapshot, WeeklyEvidence, WeeklyFact, WeeklySource, WeeklyWarning, build_weekly_evidence, review_period,
)

Issue = dict[str, str]
SnapshotLinks = dict[str, dict[str, dict[str, str]]]


_REPORT_TYPE = "weekly_review"
_REPORT_FIELDS = storage.WEEKLY_REPORT_FIELDS
_FORMAT_PATH = "Settings/Formats/Weekly.md"
_KIND_LABELS = {
    "event": "События недели",
    "change": "С прошлого выпуска",
    "snapshot": "На момент закрытия",
}
_DATE_LABELS = {
    "start": "начало",
    "due": "согласованный срок",
    "forecast": "прогноз",
    "completed": "факт завершения",
}
_MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня",
           "июля", "августа", "сентября", "октября", "ноября", "декабря")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _parse_iso_dt(raw: str) -> datetime:
    if not isinstance(raw, str):
        raise TypeError("Expected ISO datetime string.")
    return datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw)


def _is_loopback_host(hostname: str | None) -> bool:
    if not hostname:
        return False
    host = hostname.strip("[]").lower()
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def issue_catalog(root: str | Path, plan_id: str | None = None) -> tuple[list[Issue], dict[str, set[str]]]:
    """Read report headers; leave free-form reports and owner-edited bodies alone."""
    root = Path(root).resolve()
    issues: list[Issue] = []
    claimed: dict[str, set[str]] = defaultdict(set)
    pending = storage.previous_versions(root)
    for path in storage.versioned_paths(root, ("Reports",), pending):
        raw = storage.read_header(path) if path not in pending else storage.read_version(path, pending)
        # The same report ID stays reserved when its owner renames the note or
        # edits another YAML field into a value the report reader cannot parse.
        for identity in re.findall(rb'''(?m)^id:[ \t]*["']?([a-f0-9-]{36})["']?[ \t]*(?:#.*)?\r?$''', raw):
            claimed[identity.decode("ascii")].add(path.relative_to(root).as_posix())
        if not re.search(rb'''(?m)^type:[ \t]*["']?weekly_review["']?[ \t]*(?:\#.*)?\r?$''', raw):
            continue
        try:
            parsed, _ = storage.parse_record(path, raw, kinds=(_REPORT_TYPE,),
                                              optional_scalars=(*_REPORT_FIELDS, "closed_at"))
            record = cast("Mapping[str, str]", parsed)
            start, end = (date.fromisoformat(record[key]).isoformat() for key in ("period_start", "period_end"))
            if record.get("closed_at"):
                close_time = record["closed_at"]
            else:
                # Earlier issues derive the cutoff from their already closed plan.
                close_time = Planning(root).view(record["plan_id"])["closedAt"]
            closed_at = _parse_iso_dt(close_time)
            if not closed_at.tzinfo or end < start:
                continue
        except (ValueError, TypeError, KeyError, FileNotFoundError):
            continue
        if plan_id is not None and record.get("plan_id") != plan_id:
            continue
        if any(not record.get(key) for key in _REPORT_FIELDS):
            continue
        issues.append({"id": record["id"], "planId": record["plan_id"], "title": record["title"],
                       "path": path.relative_to(root).as_posix(), "start": start,
                       "end": end, "timezone": record["timezone"], "closedAt": closed_at.isoformat()})
    issues.sort(key=lambda item: (item["end"], item["start"], item["path"]), reverse=True)
    return issues, claimed


def published_issues(root: Path | str, plan_id: str | None = None) -> list[Issue]:
    return issue_catalog(root, plan_id)[0]


_LEGACY_ROW_LINK = re.compile(r" · строка ([1-9][0-9]*)\]\(([^()\s]+)#" + quote("Итог цикла") + r"\)")


def legacy_snapshot_links(root: Path, issue: Issue, body: str) -> SnapshotLinks:
    """Locate earlier reports' heading links by the finding's task in the sealed snapshot."""
    plans: SnapshotLinks = {}
    links: SnapshotLinks = {}
    for line in body.splitlines():
        if not line.startswith("- "):
            continue
        for match in _LEGACY_ROW_LINK.finditer(line):
            relative = posixpath.normpath(posixpath.join(posixpath.dirname(issue["path"]), unquote(match[2])))
            if not relative.startswith("Plans/") or not relative.endswith(".md") or "\\" in relative:
                continue
            if relative not in plans:
                plans[relative] = {}
                try:
                    path = storage.inside_vault(root, relative)
                    plan, _ = storage.parse_record(path, path.read_bytes(), kinds=("plan",), optional_scalars=PLAN_SCALARS)
                    meta = closed_metadata(plan)
                    rows = frozen_rows(plan, meta) if meta else []
                except (OSError, ValueError):
                    continue
                titles = defaultdict(list)
                for row in rows:
                    titles[storage.markdown_label(row.get("title") or row["id"])].append(row["id"])
                for title, ids in titles.items():
                    if len(ids) == 1:
                        target = {"plan": plan["id"], "task": ids[0]}
                        plans[relative]["- «" + title + "» — "] = target
                        plans[relative]["- " + title + " — "] = target
            candidates = [target for prefix, target in plans[relative].items() if line.startswith(prefix)]
            if len(candidates) == 1:
                links.setdefault(relative, {})[match[1]] = candidates[0]
    return links


def _format(root: Path) -> dict[str, str]:
    result = {"title": "Недельный обзор", "group_by": "direction"}
    path = storage.inside_vault(root, _FORMAT_PATH)
    if not path.exists():
        return result
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError(f"Добавьте блок свойств в начале {_FORMAT_PATH}.")
    seen = set()
    for line in lines[1:lines.index("---", 1)]:
        key, _, value = line.partition(":")
        if key in result:
            if key in seen:
                raise ValueError(f"Поле {key} повторяется в {_FORMAT_PATH}.")
            result[key] = storage.parse_scalar(value)
            seen.add(key)
    if result["group_by"] not in ("direction", "kind"):
        raise ValueError(f"Для group_by в {_FORMAT_PATH} укажите direction или kind.")
    title = result["title"]
    if not isinstance(title, str) or not title.strip() or len(title) > 150 or len(title.splitlines()) != 1:
        raise ValueError(f"Укажите название до 150 символов в поле title в {_FORMAT_PATH}.")
    return result


def _origin(value: str | None, *, reject_loopback: bool = False) -> str | None:
    if value is None:
        return None
    uri = urlsplit(value)
    if (uri.scheme not in ("http", "https") or not uri.hostname or uri.path not in ("", "/")
            or uri.query or uri.fragment or not re.fullmatch(r"[\w.\-:\[\]]+", uri.netloc)):
        raise ValueError("Для --gantt-url укажите адрес рабочей оболочки, например http://127.0.0.1:8766/.")
    _ = uri.port
    if reject_loopback and _is_loopback_host(uri.hostname):
        raise ValueError("ephemeral_gantt_url_forbidden: локальный --gantt-url нельзя сохранять в черновике выпуска.")
    return f"{uri.scheme}://{uri.netloc}"


def _plan_snapshot(root: Path, identifier: str) -> Snapshot:
    plan = Planning(root).view(identifier)
    return {"status": plan["status"], "id": plan["id"], "path": plan["path"], "items": plan["items"]}


def _prior_issue(root: Path, issues: list[Issue], current: WeeklyEvidence,
                 selection: str | None) -> tuple[Issue | None, Snapshot | None]:
    cutoff = _parse_iso_dt(current["closedAt"])
    earlier = [issue for issue in issues if issue["end"] < current["start"] and issue["timezone"] == current["timezone"]
               and _parse_iso_dt(issue["closedAt"]) < cutoff]
    if selection:
        selected = [issue for issue in earlier if issue["id"] == selection]
        if len(selected) != 1:
            raise ValueError("Укажите предыдущий выпуск с более ранним периодом в том же часовом поясе.")
        return selected[0], _plan_snapshot(root, selected[0]["planId"])
    tasks = {f["taskId"] for f in current["facts"]}
    directions = {f["directionId"] for f in current["facts"] if f["directionId"]}
    matches: list[tuple[Issue, Snapshot]] = []
    for issue in earlier:
        if matches and matches[0][0]["end"] != issue["end"]:
            break
        try:
            old = _plan_snapshot(root, issue["planId"])
        except (ValueError, FileNotFoundError):
            continue
        if old["status"] == "closed" and any(
                row["id"] in tasks or row.get("direction") in directions for row in old["items"]):
            matches.append((issue, old))
    if len(matches) > 1:
        raise ValueError("За предыдущий период несколько выпусков. Выберите --previous ID: " +
                         ", ".join(issue["id"] for issue, old in matches))
    return matches[0] if matches else (None, None)


def _changes(old: Snapshot, facts: list[WeeklyFact]) -> list[WeeklyFact]:
    if old["status"] != "closed":
        raise ValueError("Для сравнения нужен снимок плана предыдущего выпуска.")
    rows = {row["id"]: row for row in old["items"] if not row.get("missing")}
    changes: list[WeeklyFact] = []
    for fact in facts:
        if fact["kind"] != "snapshot" or fact.get("missing") or not fact["taskId"] or fact["taskId"] not in rows:
            continue
        row = rows[fact["taskId"]]
        earlier: Mapping[str, object] = row
        changed = []
        for key, name in _DATE_LABELS.items():
            before, after = earlier[key], fact["dates"][key]
            if before != after:
                changed.append(f"{name} {before or '—'} → {after or '—'}")
        if changed:
            href = "/#plan/" + quote(old["id"], safe="") + "?task=" + quote(row["id"], safe="")
            evidence: WeeklySource = {"kind": "snapshot", "path": old["path"], "line": row["snapshotLine"], "href": href,
                                      "planId": old["id"], "taskId": row["id"]}
            changes.append({**fact, "kind": "change",
                            "text": fact["title"] + " — " + ", ".join(changed) + ".",
                            "sources": [evidence, fact["sources"][0]]})
    return changes


def _display_date(value: str, year: int | None = None) -> str:
    moment = date.fromisoformat(value)
    suffix = "" if moment.year == year else f" {moment.year}"
    return f"{moment.day} {_MONTHS[moment.month - 1]}" + suffix


def _finding(fact: WeeklyFact, year: int) -> str:
    title, text = fact["title"], fact["text"]
    if fact["kind"] == "event":
        prefix = _display_date(fact["date"], year) + " · "
        if title not in text:
            prefix += "**" + storage.markdown_label(title) + ".** "
        return prefix + storage.markdown_label(text)
    prefix = f"«{title}» — " if fact["kind"] == "snapshot" else title + " — "
    description = text[len(prefix):] if text.startswith(prefix) else text
    rendered = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", lambda m: _display_date(m[0], year), description)
    return storage.markdown_label((prefix if text.startswith(prefix) else "") + rendered)


def _sources(root: Path, folder: Path, sources: list[WeeklySource], origin: str | None) -> str:
    links = []
    for item in sources:
        path, line = item["path"], item["line"]
        kind = item["kind"]
        name = f"{Path(path).stem} · строка {line}"
        if origin:
            role = "Гант" if kind == "snapshot" else "Источник"
            links.append(f"[{role} · строка {line}]({origin}{item['href']})")
        if kind == "snapshot":
            if origin:
                query = urlencode({"kind": "snapshot", "member": item["taskId"]})
                target = f"{origin}/source/{quote(item['planId'], safe='')}?{query}#cited-line"
            else:
                target = "obsidian://second-brain-snapshot?" + urlencode({"vault": root.name, "plan": item["planId"],
                                                                          "task": item["taskId"]})
            links.append(f"[Снимок · строка {line}]({target})")
            local = storage.markdown_link("Файл плана · Итог цикла", root / path, folder)
            local = local[:-1] + "#" + quote("Итог цикла") + ")"
        else:
            local = storage.markdown_link(name, root / path, folder)
        links.append(local)
    return " · ".join(links)


def _render(root: Path, folder: Path, title: str, data: WeeklyEvidence, format_: dict[str, str],
            previous: Issue | None, origin: str | None) -> str:
    zone = timezone.utc if data["timezone"] == "UTC" else ZoneInfo(data["timezone"])
    local_time = _parse_iso_dt(data["closedAt"]).astimezone(zone)
    lines = ["# " + storage.markdown_label(title), "",
             f"События с {_display_date(data['start'], local_time.year)} по {_display_date(data['end'])} ({data['timezone']}).",
             "План " + storage.markdown_link(data["planTitle"], root / data["planPath"], folder)
             + " закрыт " + local_time.strftime("%d.%m.%Y в %H:%M") + ".", ""]
    if data["eventCount"]:
        distinct = data["distinctFactCount"]
        count = "не установлено" if distinct is None else str(distinct)
        lines += [f'Записей о событиях — {data["eventCount"]}. Число отдельных фактов — {count}.', ""]
    if previous:
        lines += ["Предыдущий выпуск — " + storage.markdown_link(previous["title"], root / previous["path"], folder), ""]
    by_direction = format_["group_by"] == "direction"
    groups: defaultdict[tuple[str | None, str], defaultdict[str, list[WeeklyFact]]] = defaultdict(lambda: defaultdict(list))
    for fact in data["facts"]:
        direction = (fact.get("directionId"), fact.get("directionTitle") or "Без направления")
        groups[direction][fact["kind"]].append(fact)
    directions = list(groups)
    if by_direction:
        sections = [(d[1], [(_KIND_LABELS[k], groups[d][k]) for k in _KIND_LABELS]) for d in directions]
    else:
        sections = [(_KIND_LABELS[k], [(d[1], groups[d][k]) for d in directions]) for k in _KIND_LABELS]
    for name, subgroups in sections:
        if not any(facts for _, facts in subgroups):
            continue
        lines += ["## " + storage.markdown_label(name), ""]
        for label, facts in subgroups:
            if facts:
                lines += ["### " + storage.markdown_label(label), ""]
                for fact in facts:
                    links = _sources(root, folder, fact["sources"], origin)
                    lines.append("- " + _finding(fact, local_time.year) + " " + links)
                lines.append("")
    if not data["facts"]:
        lines.extend(["В снимке нет работ.", ""])
    if data.get("warnings"):
        lines += ["## Источники для сверки", ""]
        for warning in data["warnings"]:
            links = _sources(root, folder, warning["sources"], origin)
            lines.append("- " + storage.markdown_label(warning["text"]) + " " + links)
        lines.append("")
    return "\n".join(lines)


def _preview_item(item: WeeklyWarning, origin: str | None) -> dict[str, object]:
    sources = [source.copy() for source in item["sources"]]
    view: dict[str, object] = {**item, "sources": sources}
    brief.clip_fields(view, (field for field in ("text", "title", "directionTitle") if field in view))
    if origin:
        for source in sources:
            source["href"] = origin + source["href"]
    return view


def _collect_draft_guards(
    root: Path,
    *,
    plan_id: str,
    data: WeeklyEvidence,
    previous_issue: Issue | None,
    old_snapshot: Snapshot | None,
    rel_path: str,
    issue_id: str,
    title: str,
    group_by: str,
    previous_arg: str | None,
    origin: str | None,
) -> tuple[list[dict[str, Any]], dict[str, str | None], list[dict[str, Any]]]:
    base_versions: dict[str, str | None] = {rel_path: None}
    guards: list[dict[str, Any]] = []

    plan_path = storage.inside_vault(root, data["planPath"])
    plan_bytes = plan_path.read_bytes()
    plan_sha = _sha256_bytes(plan_bytes)
    plan_rec, _ = storage.parse_record(plan_path, plan_bytes, kinds=("plan",), optional_scalars=PLAN_SCALARS)
    base_versions[data["planPath"]] = plan_sha
    guards.append({
        "guard_type": "plan_closed",
        "target_kind": "plan",
        "target_id": plan_id,
        "rel_path": data["planPath"],
        "expected": {
            "id": plan_id, "path": data["planPath"], "sha256": plan_sha,
            "closedAt": data["closedAt"], "revision": plan_rec["revision"],
        },
    })

    fmt_path = storage.inside_vault(root, _FORMAT_PATH)
    fmt_sha = _sha256_bytes(fmt_path.read_bytes()) if fmt_path.is_file() else None
    base_versions[_FORMAT_PATH] = fmt_sha
    guards.append({
        "guard_type": "template_format",
        "target_kind": "format",
        "target_id": None,
        "rel_path": _FORMAT_PATH,
        "expected": {"path": _FORMAT_PATH, "sha256": fmt_sha},
    })

    if previous_issue is not None:
        prev_rel = previous_issue["path"]
        prev_sha = _sha256_bytes(storage.inside_vault(root, prev_rel).read_bytes())
        base_versions[prev_rel] = prev_sha
        old_rel = old_snapshot["path"] if old_snapshot else None
        old_sha = _sha256_bytes(storage.inside_vault(root, old_rel).read_bytes()) if old_rel else None
        if old_rel is not None:
            base_versions[old_rel] = old_sha
        guards.append({
            "guard_type": "previous_issue",
            "target_kind": "weekly_review",
            "target_id": previous_issue["id"],
            "rel_path": prev_rel,
            "expected": {
                "id": previous_issue["id"], "path": prev_rel, "sha256": prev_sha,
                "planId": previous_issue["planId"], "planPath": old_rel, "planSha256": old_sha,
            },
        })

    source_refs: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for item in [*data["facts"], *data["warnings"]]:
        for src in item.get("sources") or ():
            src_rel = src.get("path")
            if not isinstance(src_rel, str) or not src_rel:
                continue
            source_refs.append(dict(src))
            if src_rel in seen_paths or src_rel == data["planPath"]:
                continue
            seen_paths.add(src_rel)
            src_path = storage.inside_vault(root, src_rel)
            if src_path.is_file() and not src_path.is_symlink():
                src_sha = _sha256_bytes(src_path.read_bytes())
                base_versions[src_rel] = src_sha
                guards.append({
                    "guard_type": "source_revision",
                    "target_kind": "source",
                    "target_id": None,
                    "rel_path": src_rel,
                    "expected": {"path": src_rel, "sha256": src_sha},
                })

    guards.append({
        "guard_type": "selection_params",
        "target_kind": "plan",
        "target_id": plan_id,
        "rel_path": None,
        "expected": {
            "planId": plan_id, "start": data["start"], "end": data["end"],
            "timezone": data["timezone"], "previous": previous_arg,
            "ganttUrl": origin, "groupBy": group_by,
            "title": title, "issueId": issue_id, "relPath": rel_path,
        },
    })
    return guards, base_versions, source_refs


def prepare_weekly_review_plan(
    root: Path | str,
    plan_id: str,
    *,
    start: str | None = None,
    end: str | None = None,
    timezone_name: str = "UTC",
    gantt_url: str | None = None,
    previous: str | None = None,
    for_draft: bool = True,
) -> dict[str, Any]:
    """Pure read-only weekly review calculation returning deterministic bytes, guards, or replay match."""
    vault_root = Path(root).resolve()
    origin = _origin(gantt_url, reject_loopback=for_draft)
    with storage.vault_lock(vault_root, write=False):
        issues, claimed = issue_catalog(vault_root)
        data = build_weekly_evidence(vault_root, plan_id, start=start, end=end, timezone_name=timezone_name)
        key = "/".join([plan_id, data["start"], data["end"], data["timezone"]])
        issue_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "second-brain/weekly-review/" + key))
        existing = [issue for issue in issues if issue["id"] == issue_id]
        if len(existing) > 1 or len(claimed.get(issue_id, ())) > 1:
            raise storage.ConflictError("Один ID недельного обзора найден в нескольких файлах.")
        if len(existing) == 1 and claimed.get(issue_id) == {existing[0]["path"]}:
            return {
                "replayed": True, "saved": True, "staged": False,
                "issueId": issue_id, "issue": existing[0],
            }
        if claimed.get(issue_id):
            names = ", ".join(sorted(claimed[issue_id]))
            raise storage.ConflictError(f"ID этого выпуска уже записан. Проверьте свойства обзора в {names}.")
        format_ = _format(vault_root)
        title = f"{format_['title']} · {data['start']} — {data['end']}"
        previous_issue, old_snapshot = _prior_issue(vault_root, issues, data, previous)
        if previous_issue and old_snapshot:
            data["facts"] += _changes(old_snapshot, data["facts"])
        if not storage.inside_vault(vault_root, "Reports").is_dir():
            raise ValueError("Для обзора нужна папка Reports в выбранном хранилище.")
        folder = storage.inside_vault(vault_root, Path("Reports/Collections") / WEEKLY_COLLECTION)
        rel_path = (Path("Reports/Collections") / WEEKLY_COLLECTION / (storage.safe_filename(title) + ".md")).as_posix()
        fields = {
            "type": _REPORT_TYPE, "schema_version": 1, "id": issue_id, "title": title,
            "plan_id": plan_id, "period_start": data["start"], "period_end": data["end"],
            "timezone": data["timezone"], "closed_at": data["closedAt"],
        }
        body = _render(vault_root, folder, title, data, format_, previous_issue, origin)
        header = "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in fields.items())
        content_bytes = ("---\n" + header + "---\n" + body).encode("utf-8")
        guards, base_versions, source_refs = _collect_draft_guards(
            vault_root, plan_id=plan_id, data=data, previous_issue=previous_issue,
            old_snapshot=old_snapshot, rel_path=rel_path, issue_id=issue_id,
            title=title, group_by=format_["group_by"], previous_arg=previous, origin=origin,
        )
        warnings = [_preview_item(item, origin) for item in data["warnings"]]
        detail = {
            "id": issue_id, "planId": plan_id, "title": title,
            "start": data["start"], "end": data["end"], "timezone": data["timezone"],
            "closedAt": data["closedAt"], "eventCount": data["eventCount"],
            "distinctFactCount": data["distinctFactCount"], "previous": previous_issue,
            "warningTotal": len(data["warnings"]), "groupBy": format_["group_by"],
        }
        return {
            "replayed": False, "saved": False, "staged": False,
            "issueId": issue_id, "relPath": rel_path, "claimedIds": [issue_id, rel_path],
            "contentBytes": content_bytes, "detail": detail,
            "guards": guards, "baseVersions": base_versions,
            "warnings": warnings, "sourceRefs": source_refs,
            "factCount": len(data["facts"]),
        }


def weekly_review(root: Path | str, plan_id: str, *, start: str | None = None, end: str | None = None,
                  timezone_name: str = "UTC", gantt_url: str | None = None, previous: str | None = None,
                  save: bool = False, warnings_only: bool = False, limit: int = brief.DEFAULT_LIMIT,
                  offset: int = 0) -> dict[str, object]:
    root = Path(root).resolve()
    origin = _origin(gantt_url)
    lock = storage.write_lock(root) if save else storage.vault_lock(root, write=False)
    with lock:
        issues, claimed = issue_catalog(root)
        if save:
            # A published issue stays readable even if its task or source was removed.
            for issue in issues:
                if issue["planId"] != plan_id or issue["timezone"] != timezone_name:
                    continue
                period = review_period(_parse_iso_dt(issue["closedAt"]), start, end, timezone_name)
                if period == (issue["start"], issue["end"]):
                    if len(claimed[issue["id"]]) > 1:
                        raise storage.ConflictError("Один ID недельного обзора найден в нескольких файлах.")
                    return {**issue, "saved": True, "replayed": True}
        data = build_weekly_evidence(root, plan_id, start=start, end=end, timezone_name=timezone_name)
        key = "/".join([plan_id, data["start"], data["end"], data["timezone"]])
        issue_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "second-brain/weekly-review/" + key))
        existing = [issue for issue in issues if issue["id"] == issue_id]
        if len(existing) > 1:
            raise storage.ConflictError("Один ID недельного обзора найден в нескольких файлах.")
        if save and claimed.get(issue_id):
            names = ", ".join(sorted(claimed[issue_id]))
            raise storage.ConflictError(f"ID этого выпуска уже записан. Проверьте свойства обзора в {names}.")
        format_ = _format(root)
        title = f"{format_['title']} · {data['start']} — {data['end']}"
        previous_issue, old = _prior_issue(root, issues, data, previous)
        if previous_issue and old:
            data["facts"] += _changes(old, data["facts"])
        if not storage.inside_vault(root, "Reports").is_dir():
            raise ValueError("Для обзора нужна папка Reports в выбранном хранилище.")
        folder = storage.inside_vault(root, Path("Reports/Collections") / WEEKLY_COLLECTION)
        warnings = brief.page(data["warnings"], limit, offset if warnings_only else 0)
        detail = {"id": issue_id, "planId": plan_id, "title": title, "start": data["start"],
                  "end": data["end"], "timezone": data["timezone"], "closedAt": data["closedAt"],
                  "eventCount": data["eventCount"], "distinctFactCount": data["distinctFactCount"],
                  "previous": previous_issue, "warningTotal": warnings["total"], "groupBy": format_["group_by"]}
        shown_warnings = [_preview_item(item, origin) for item in warnings["items"]]
        if warnings_only:
            return {**detail, **warnings, "items": shown_warnings}
        detail["warnings"] = shown_warnings
        if save:
            fields = {"type": _REPORT_TYPE, "schema_version": 1, "id": issue_id, "title": title,
                      "plan_id": plan_id, "period_start": data["start"], "period_end": data["end"],
                      "timezone": data["timezone"], "closed_at": data["closedAt"]}
            body = _render(root, folder, title, data, format_, previous_issue, origin)
            folder.mkdir(parents=True, exist_ok=True)
            path = storage.publish_record(root, fields, body, kinds={_REPORT_TYPE: folder.relative_to(root).as_posix()})
            return {**detail, "path": path.relative_to(root).as_posix(), "total": len(data["facts"]),
                    "saved": True, "replayed": False}
        path = folder / (storage.safe_filename(title) + ".md")
        if path.exists():
            path = path.with_name(f"{path.stem} ({issue_id}).md")
        page = brief.page(data["facts"], limit, offset)
        page["items"] = [_preview_item(item, origin) for item in page["items"]]
        return {**detail, **page, "path": existing[0]["path"] if existing else path.relative_to(root).as_posix(),
                "published": bool(existing)}


def add_command(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = commands.add_parser("weekly-review", help="подготовить обзор закрытой недели со ссылками")
    parser.add_argument("plan_id")
    parser.add_argument("--start", help="первый день событий, YYYY-MM-DD")
    parser.add_argument("--end", help="последний день событий включительно, YYYY-MM-DD")
    parser.add_argument("--timezone", default="UTC", help="часовой пояс для дат периода и момента закрытия")
    parser.add_argument("--gantt-url", help="адрес рабочей оболочки этого хранилища")
    parser.add_argument("--previous", help="ID предыдущего выпуска при нескольких параллельных обзорах")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--save", action="store_true", help="сохранить все выводы в Reports")
    action.add_argument("--warnings", action="store_true", help="показать страницу источников для сверки")
    parser.add_argument("--limit", type=brief.result_limit, default=brief.DEFAULT_LIMIT)
    parser.add_argument("--offset", type=brief.offset, default=0)


def run(root: Path, args: argparse.Namespace) -> dict[str, object]:
    return weekly_review(root, args.plan_id, start=args.start, end=args.end, timezone_name=args.timezone,
                         gantt_url=args.gantt_url, previous=args.previous, save=args.save,
                         warnings_only=args.warnings, limit=args.limit, offset=args.offset)

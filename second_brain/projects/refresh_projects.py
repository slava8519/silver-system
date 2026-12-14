"""Refresh project events and summaries from verified, explicitly attributed vault records."""

from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from typing import Any, Iterator, Mapping, Sequence, TypedDict
from urllib.parse import unquote, urlsplit

from ..core import archive_reader, evidence, state_store, storage
from . import project_updates as updates
from ..inbox.api import Batch, Routing, receipt_routes
from ..core.markdown_sections import fenced_lines, prose_lines, section_fingerprint, section_index


_DECISION = re.compile(r"^(?:[-*] )?(?:(\d{4}-\d{2}-\d{2})[. ·:—-]+)?"
                       r"(?:Решили\b|Согласовали\b|Утвердили\b|(?P<label>Решение\s*[:—]))(?!\s+(?:бы|ли)\b)", re.I)
_PASSIVE = re.compile(r"^(?:[-*] )?(?:(\d{4}-\d{2}-\d{2})[. ·:—-]+)?"
                      r"(?:(?:для|к|по|на|в) (?:[\w-]+ ){1,6}|"
                      r"(?:порядок|сроки?|дата|формат|критерии|условия|решение) (?:[\w-]+ ){0,5})"
                      r"(?:согласован[аоы]?|утвержд[её]н[аоы]?|принят[аоы]?)\b", re.I)
_UNCERTAIN = re.compile(r"\b(?:не|ни|ли|бы|если|может|мог\w*|буд\w*|якобы|возможно|вероятно|"
                        r"пример\w*|предполож\w*|чернов\w*|ожида\w*)\b", re.I)
_HEADING = re.compile(r"^ {0,3}(#{1,6})(?:\s+|$)(.*)$")
_LINK = re.compile(r"(?<!!)\[([^\]\n]+)\]\((?:<([^>\n]+)>|([^()\s]+))\)")
_WIKI = re.compile(r"(?<!!)\[\[([^|#\[\]\n]+)(?:\|([^\[\]\n]+))?\]\]")
_TENTATIVE = re.compile(r"\b(?:предлож|пример|вариант|образец|образц|шаблон|гипотез|иде[яию]|вопрос|"
                        r"чернов|предполож|обсужд|возможн|кандидат|proposa|example|draft|template)", re.I)
_LABELS = {"status": "Статус", "next_step": "Следующий шаг", "due": "Срок"}
_STATE = "<!-- brain-project-refresh: "
_LEGACY_MARK = re.compile(rb"(?:^|  )# project-refresh-(event|brief) ([a-f0-9]{64})(?=\s|$)")


class RefreshState(TypedDict, total=False):
    events: list[str]
    brief: str


class _RefreshTotals(TypedDict):
    examined: int
    changed: int
    eventsAdded: int
    summariesUpdated: int
    manualPreserved: int
    issues: list[dict[str, str]]


class RefreshCounts(_RefreshTotals, total=False):
    example: dict[str, str]


def _state_line(body: str) -> tuple[int | None, str | None]:
    rows = [(i, s) for i, s in prose_lines(body.splitlines(), keep_markers=(_STATE,)) if s.startswith(_STATE)]
    if len(rows) > 1:
        raise ValueError("В проекте повторяется отметка обновления истории.")
    return next(iter(rows), (None, None))


def validate_state(state: object) -> RefreshState:
    if (not isinstance(state, dict) or not isinstance(state.get("events"), list)
            or not all(isinstance(s, str) and re.fullmatch("[0-9a-f]{64}", s)
                       for s in state["events"] + ([state["brief"]] if "brief" in state else []))):
        raise ValueError("Проверьте отметку обновления истории проекта.")
    result: RefreshState = {"events": list(state["events"])}
    if "brief" in state:
        result["brief"] = state["brief"]
    return result


def _legacy_refresh_state(header: bytes, record: Mapping[str, Any]) -> tuple[RefreshState, str | None]:
    _, line = _state_line(record["body"])
    if line is not None:
        if not line.endswith(" -->"):
            raise ValueError("Проверьте отметку обновления истории проекта.")
        state = validate_state(json.loads(line[len(_STATE):-4]))
        return state, "comment"
    state = {"events": []}
    for i, row in enumerate(header.splitlines(), 1):
        if i != record["field_lines"]["schema_version"] and not row.startswith(b"# project-refresh-"):
            continue
        for kind, digest in _LEGACY_MARK.findall(row):
            if kind == b"brief":
                state["brief"] = digest.decode()
            else:
                state["events"].append(digest.decode())
    return state, ("yaml" if (state["events"] or "brief" in state) else None)


def _refresh_state(root: Path, header: bytes, record: Mapping[str, Any]) -> tuple[RefreshState, bool]:
    present, raw = state_store.get_domain(root, "project", record.get("id"), "refreshState")
    if present:
        return validate_state(raw), False
    state, source_kind = _legacy_refresh_state(header, record)
    return state, source_kind == "yaml"


def _hash(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def _receipts(root: Path, issues: list[dict[str, str]]) -> defaultdict[str, list[dict[str, Any]]]:
    grouped: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    folder = storage.inside_vault(root, "Sources/Processed")
    if not folder.is_dir():
        return grouped
    for digest, jobs, questions, _ in Batch(root).receipts():
        if any(q.get("status") == "damaged" for q in questions.values()):
            issues.append({"path": f"Sources/Processed/{digest}.md", "reason": "Повреждена квитанция разбора."})
            continue
        try:
            routes = receipt_routes(root, digest)
        except (ValueError, OSError) as error:
            issues.append({"path": f"Sources/Processed/{digest}.md", "reason": str(error)})
            continue
        for job in jobs.values():
            if not job["done"]:
                continue
            for index, result in job["steps"].items():
                kind = result["kind"]
                if kind not in ("project", "project_event"):
                    continue
                action = job["actions"][index]
                if (action["kind"] != kind or action.get("project") != result["project"]
                        or action.get("visibility", "shared") != "shared"):
                    continue
                source = {"id": digest, "path": job["source_path"], "line": action["line"], "quote": action["quote"]}
                if kind == "project_event":
                    identity = [digest, action["line"], action["quote"], result["project"]]
                    if "fact_key" in action:
                        identity.append(action["fact_key"])
                    key = _hash(json.dumps(identity))
                    if result["eventId"] != key or key in routes:
                        continue
                    item = {"source": source, "text": action.get("text") or action["quote"],
                            "date": action.get("date"), "inboxMarker": "# inbox-event " + key + " ",
                            "inboxEventKey": key,
                            "summary": action.get("summary") if result.get("summaryStatus") == "updated" else None}
                else:
                    field, value = result["field"], result["value"]
                    if (field not in _LABELS or field != action.get("field") or value != action.get("value")
                            or not value or value not in action["quote"]):
                        continue
                    # The field value was published; the rest of the source line may be personal.
                    source["quote"] = value
                    key = _hash(json.dumps([digest, action["line"], action.get("direction"), result["project"], field]))
                    item = {"source": source, "text": f"{_LABELS[field]} — {value}", "date": None,
                            "fieldMarker": f"# inbox-change {key} {_hash(value)} ",
                            "fieldChangeKey": key, "fieldChangeSig": _hash(value)}
                grouped[result["project"]].append({**item, "direction": action.get("direction"), "kind": kind})
    return grouped


def _decisions(record: Mapping[str, Any], path: Path, root: Path) -> Iterator[dict[str, Any]]:
    managed = set()
    archive_plan = None
    if record["type"] == "project":
        archive_plan = archive_reader.latest_plan(record, root=root)
        _, rows, hidden = updates.parse_layout(record, strict=True, root=root)
        managed.update(hidden)
        for row, _, _ in rows:
            managed.update(range(row["line"], row["end"] + 1))
    lines = record["body"].splitlines()
    sections = section_index(lines, start=0) if record["type"] == "project" else None
    tentative_level = None
    for i, text in prose_lines(lines):
        heading = _HEADING.match(text)
        if heading:
            level = len(heading[1])
            if tentative_level and level <= tentative_level:
                tentative_level = None
            if not tentative_level and _TENTATIVE.search(heading[2]):
                tentative_level = level
            continue
        line = record["body_start"] + i
        plain = _LINK.sub(lambda m: m[1], text)
        plain = _WIKI.sub(lambda m: m[2] or Path(m[1]).name.removesuffix(".md"), plain)
        match = _DECISION.match(plain)
        if match and match["label"] and _UNCERTAIN.search(plain):
            continue
        if not match and not _UNCERTAIN.search(plain):
            match = _PASSIVE.match(plain)
        if tentative_level or not match or line in managed or "?" in plain or len(text) > 600 or "`" in text:
            continue
        quote = text.strip()
        if quote not in lines[i]:
            continue  # An event needs a contiguous quotation in the original Markdown.
        source = {"id": record["id"], "path": path.relative_to(root).as_posix(),
                  "line": line, "quote": quote, "ref": _hash(lines[i])}
        if sections is not None:
            # Earlier writes in this pass can move this line below a different heading.
            source["section"] = section_fingerprint(sections, i + 1)
        if archive_plan:
            source["archivePlan"] = archive_plan
        # Keep an independent line in this same file uniquely attributable after a move.
        yield {"source": source, "text": f"«{plain.strip()}»", "date": match[1]}


def _linked_notes(
    root: Path, projects: Mapping[str, list[tuple[Path, str | None, str]]], note_paths: Sequence[Path],
    issues: list[dict[str, str]],
) -> defaultdict[str, list[dict[str, Any]]]:
    by_path = {p: key for key, copies in projects.items() for p, _, _ in copies}
    project_stems = {p.stem.casefold() for p in by_path}
    filenames = None
    grouped: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    for path in note_paths:
        try:
            record = storage.read_record(path)
            if record["type"] != "note":
                continue
            for item in _decisions(record, path, root):
                source = item["source"]
                targets: set[str | None] = set()
                for link in _LINK.finditer(source["quote"]):
                    url = urlsplit(link[2] or link[3])
                    relative = Path(unquote(url.path))
                    if url.scheme or url.netloc or relative.is_absolute() or not url.path:
                        continue
                    target = (path.parent / relative).resolve()
                    if target in by_path:
                        targets.add(by_path[target])
                    elif "Projects" in relative.parts:
                        targets.add(None)
                for link in _WIKI.finditer(source["quote"]):
                    name = link[1].strip().removesuffix(".md")
                    if "/" in name:
                        target = (root / (name + ".md")).resolve()
                        if target in by_path or name.startswith("Projects/"):
                            targets.add(by_path.get(target))
                    elif name.casefold() in project_stems:
                        if filenames is None:
                            # A bare Obsidian link can also name a note, plan or attachment.
                            filenames = defaultdict(list)
                            for folder, dirs, files in os.walk(root):
                                dirs[:] = [d for d in dirs if not d.startswith(".") and not (Path(folder) / d).is_symlink()]
                                for file in files:
                                    if not file.startswith("."):
                                        filenames[Path(file).stem.casefold()].append(Path(folder) / file)
                        matches = filenames[name.casefold()]
                        targets.add(by_path.get(matches[0]) if len(matches) == 1 else None)
                key = next(iter(targets), None)
                if len(targets) == 1 and key is not None:
                    item["stableKey"] = [record["id"], item["text"], item["date"]]
                    grouped[key].append(item)
                elif targets:
                    issues.append({"path": source["path"], "reason": f"Сверьте адресата решения в строке {source['line']}."})
        except storage.UnmanagedMarkdown:
            continue
        except (OSError, ValueError) as error:
            issues.append({"path": path.relative_to(root).as_posix(), "reason": str(error)})
    return grouped


def _field_summary(
    record: Mapping[str, Any], path: Path, root: Path, raw: bytes,
) -> tuple[str, list[dict[str, Any]]]:
    parts, sources = [], []
    lines = raw.splitlines()
    for field, label in _LABELS.items():
        value = record.get(field)
        if not value:
            continue
        line = record["field_lines"][field]
        literal = lines[line - 1].partition(b":")[2]
        comment = storage.extract_comment(literal)
        if comment:
            literal = literal[:-len(comment)]
        quote = literal.decode().strip()
        sources.append({"path": path.relative_to(root).as_posix(), "line": line, "quote": quote})
        parts.append(f"{label} — {value}")
    return ". ".join(parts), sources


def _key(source: Mapping[str, Any]) -> tuple[str | None, str | int, str]:
    return source.get("id"), source.get("ref") or source["line"], source["quote"]


def _receipt_candidates(
    receipt_rows: list[dict[str, Any]], direction: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows = [row for row in receipt_rows if row["direction"] == direction]
    # Existing reviewed events cover legacy field changes from the same source fragment.
    reviewed = [r for r in rows if r["kind"] == "project_event"]
    candidates = reviewed.copy()
    event_quotes = defaultdict(list)
    for event in reviewed:
        src = event["source"]
        event_quotes[(src["id"], src["line"])].append(src["quote"])
    for row in rows:
        src = row["source"]
        if row["kind"] == "project" and not any(src["quote"] in q for q in event_quotes[(src["id"], src["line"])]):
            candidates.append(row)
    return reviewed, candidates


def _apply_card(
    root: Path, path: Path, expected_revision: str, permissions: set[str], receipt_rows: list[dict[str, Any]],
    notes: list[dict[str, Any]], counts: RefreshCounts,
) -> None:
    before = path.read_bytes()
    record, header = storage.parse_record(path, before)
    state_store.apply_revision(root, record)
    first_revision = record["revision"]
    if first_revision != expected_revision:
        raise storage.ConflictError("Проект изменился после чтения. Повторите обновление.")
    present_applied, raw_applied = state_store.get_domain(root, "project", record["id"], "appliedInboxEvents")
    applied_inbox = raw_applied if present_applied and isinstance(raw_applied, dict) else {}
    reviewed, candidates = _receipt_candidates(receipt_rows, record.get("direction"))
    candidates.extend(_decisions(record, path, root))
    candidates.extend(notes)

    state, migrate_state = _refresh_state(root, header, record)
    card_changed = False

    def save(
        body: str, *, brief_change: dict[str, Any] | None = None, entries_state: dict[str, Any] | None = None,
    ) -> None:
        nonlocal before, record, header, card_changed
        newline = storage.header_newline(header)
        updated = header if header.endswith((b"\r", b"\n")) else header + newline.encode()
        after = updated + body.encode("utf-8")
        state_updates: dict[str, object] = {"refreshState": state}
        if entries_state is not None:
            state_updates["entries"] = entries_state
        if brief_change is not None:
            state_updates["briefHistory"] = updates.next_brief_history(root, record, brief_change)
        s_path, s_before, s_after = state_store.prepare_domains(root, "project", record["id"], state_updates)
        tx_changes: list[tuple[Path, bytes | None, bytes] | tuple[Path, bytes | None, bytes, Path]] = []
        parsed = new_header = None
        if after != before:
            parsed, new_header = storage.parse_record(path, after)
            updates.parse_layout(parsed, strict=True, root=root, state_entries=entries_state)
            tx_changes.append((path, before, after))
            if s_before != s_after:
                tx_changes.append((s_path, s_before, s_after, path))
        elif s_before != s_after:
            tx_changes.append((s_path, s_before, s_after))
        if tx_changes:
            storage.publish_transaction(root, tx_changes)
        if parsed is not None and new_header is not None:
            before, record, header = after, parsed, new_header
        state_store.apply_revision(root, record, state_bytes=s_after)
        if not card_changed:
            card_changed = True
            counts["changed"] += 1
            counts.setdefault("example", {"id": record["id"], "path": path.relative_to(root).as_posix()})

    if migrate_state:
        lines = record["body"].splitlines(keepends=True)
        migration_entries = updates.load_entries_state(root, record)
        state_changed = updates.update_source_labels(
            root, path, record, lines, {}, storage.header_newline(header), entries_state=migration_entries
        )
        save("".join(lines), entries_state=(migration_entries if state_changed else None))

    for item in candidates:
        source = item["source"]
        marker = _hash(json.dumps(item.get("stableKey") or _key(source), ensure_ascii=False))
        event_already = (
            (item.get("inboxEventKey") and f"event:{item['inboxEventKey']}" in applied_inbox)
            or (item.get("inboxMarker") and item["inboxMarker"].encode() in header)
        )
        if marker in state["events"] or event_already:
            continue
        if item.get("fieldMarker") or item.get("fieldChangeKey"):
            change_entry = applied_inbox.get(f"change:{item['fieldChangeKey']}") if item.get("fieldChangeKey") else None
            field_applied = (
                (isinstance(change_entry, dict) and change_entry.get("signature") == item.get("fieldChangeSig"))
                or (item.get("fieldMarker") and item["fieldMarker"].encode() in header)
            )
            if not field_applied:
                continue
        try:
            if source["id"] == record["id"]:
                source = evidence.resolve_source(root, source)
            verified = updates.verify_source(root, source)
        except (OSError, ValueError) as error:
            counts["issues"].append({"path": path.relative_to(root).as_posix(),
                                    "reason": f"Основание {source['path']} · {source['line']}: {error}"})
            continue
        _, entries, _ = updates.parse_layout(record, root=root)
        event_rows = [entry for entry, _, _ in entries if entry["field"] == "event"]
        event_rows.extend(updates.archived_events(root, path, record))
        if any((any(_key(s) == _key(verified) for s in e["sources"])
               or (e["manual"] and e["text"] == item["text"] and e["date"] == item["date"]))
               for e in event_rows):
            continue
        try:
            body, _, _, entries_state = updates.prepare_inbox_update(
                root, path, record, source=verified, date=item["date"], text=item["text"]
            )
        except ValueError as error:
            counts["issues"].append({"path": source["path"], "reason": f"Строка {source['line']}: {error}"})
            continue
        if body != record["body"]:
            state["events"].append(marker)
            save(body, entries_state=entries_state)
            counts["eventsAdded"] += 1

    if "summary" not in permissions:
        return
    _, entries, hidden = updates.parse_layout(record, root=root)
    current = updates.current_brief(entries)
    deleted = not current and updates.has_brief_history(
        root, record, lines=record["body"].splitlines(), hidden=hidden
    )
    if deleted or (current and (current["manual"] or current.get("protected"))):
        counts["manualPreserved"] += 1
        return
    events = [e for e, _, _ in entries if e["field"] == "event" and e["sources"]]
    newest = max((e["date"] for e in events if e["date"]), default=None)
    latest = [e for e in events if e["date"] == newest] if newest else events
    curated = current and _hash(current["text"]) != state.get("brief")
    if current and curated and not (current["date"] and newest and newest > current["date"] and len(latest) == 1):
        return
    # A dated new event takes priority over a previously dated brief. Other
    # updates use the current, explicitly recorded project fields first.
    use_event = curated or (current and current["date"] and newest and newest >= current["date"] and len(latest) == 1)
    sources: Sequence[Mapping[str, Any]]
    text, sources = ("", []) if use_event else _field_summary(record, path, root, before)
    summary_date = None
    if not sources:
        if len(latest) != 1:
            return
        event = latest[0]
        sources = [updates.verify_source(root, s, resolve=True) for s in event["sources"]]
        summary_date = event["date"]
        # A header or corroborating quote can be shared by otherwise unrelated decisions.
        text = next((r["summary"] for r in reviewed if r.get("summary") and r["text"] == event["text"]
                     and all(r["source"][k] == sources[0][k] for k in ("id", "line", "quote"))), event["text"])
    body, status, brief_change, entries_state = updates.apply_changes(
        root, path, record, actor="ai", sources=sources, date=summary_date, summary=text
    )
    if status == "updated":
        state["brief"] = _hash(text)
        save(body, brief_change=brief_change, entries_state=entries_state)
        counts["summariesUpdated"] += 1


def refresh_projects(root: Path | str) -> RefreshCounts:
    """Called under the vault write lock. Each replacement checks the project revision."""
    root = Path(root).resolve()
    counts: RefreshCounts = {"examined": 0, "changed": 0, "eventsAdded": 0, "summariesUpdated": 0,
              "manualPreserved": 0, "issues": []}
    receipts = _receipts(root, counts["issues"])
    routing = Routing(root)
    projects: defaultdict[str, list[tuple[Path, str | None, str]]] = defaultdict(list)
    note_paths = []
    for path in storage.iter_markdown_paths(root):
        try:
            record, _ = storage.parse_record(path, storage.read_header(path))
            if record["type"] == "project":
                record = storage.read_record(path)
                state_store.apply_revision(root, record)
                counts["examined"] += 1
                projects[record["id"]].append((path, record.get("direction"), record["revision"]))
            elif record["type"] == "note":
                note_paths.append(path)
        except storage.UnmanagedMarkdown:
            continue
        except (OSError, ValueError) as error:
            counts["issues"].append({"path": path.relative_to(root).as_posix(), "reason": str(error)})
    notes = _linked_notes(root, projects, note_paths, counts["issues"])
    for key, copies in projects.items():
        if len(copies) > 1:
            counts["issues"].extend({"path": p.relative_to(root).as_posix(), "reason": "ID проекта повторяется."}
                                    for p, _, _ in copies)
            continue
        path, direction, revision = copies[0]
        try:
            permissions = {"event", "summary"}
            if direction:
                rule = routing.rule(routing.direction(direction))
                if rule.get("error"):
                    raise ValueError(rule["error"])
                permissions = set(rule["project_fields"])
            if "event" in permissions:
                _apply_card(root, path, revision, permissions, receipts[key], notes[key], counts)
        except (OSError, ValueError) as error:
            counts["issues"].append({"path": path.relative_to(root).as_posix(), "reason": str(error)})
    return counts

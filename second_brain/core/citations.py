"""Line-level citation helpers and card citation resolution shared by evidence and query."""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
from typing import Any, Collection, Iterator, Literal, Mapping, cast, overload
from urllib.parse import quote

from . import archive_reader, primitives, storage
from .markdown_sections import same_section, section_fingerprint, section_index
from .source_lines import visible_body_lines
from .types import Citation, CitationLine, UnlinkedCitation

_SECTION_FP_RE = re.compile(r"[0-9a-f]{64}(?:\.[0-9a-f]{64})?")


def validate_citation_shape(data: Mapping[str, Any]) -> tuple[str, int, str, str | None, str | None]:
    """Validate citation payload fields and return (record_id, line_number, ref, archive_plan, section)."""
    record_id, number, ref = data.get("id"), data.get("line"), data.get("ref")
    plan = data.get("archivePlan")
    section = data.get("section")
    if (
        not isinstance(record_id, str)
        or not record_id
        or type(number) is not int
        or number < 1
        or not isinstance(ref, str)
        or not primitives.is_hex64(ref)
        or (plan is not None and (not isinstance(plan, str) or not primitives.is_hex64(plan)))
        or (section is not None and (not isinstance(section, str) or _SECTION_FP_RE.fullmatch(section) is None))
    ):
        raise ValueError("Ссылка на строку источника неполна.")
    return record_id, number, ref, plan, section


def line_ref(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def source_link(
    record: Mapping[str, Any], number: int, ref: str, archive_plan: str | None = None, *,
    section: str | None = None,
) -> str:
    plan = archive_plan or record.get("archivePlan")
    suffix = "&archivePlan=" + quote(plan, safe="") if plan else ""
    if section:
        suffix += "&section=" + quote(section, safe="")
    return f"/source/{quote(record['id'], safe='')}?line={number}&ref={ref}{suffix}#cited-line"


def state_sources(root: Path, path: Path, record: Mapping[str, Any]) -> Iterator[tuple[str, Citation]]:
    """Expose just the YAML line of each public project or direction state field."""
    if record["type"] == "project":
        fields: tuple[str, ...] = storage.PROJECT_EVIDENCE_FIELDS
        tag = "project-field"
    elif record["type"] == "direction":
        fields = ("next_step",)
        tag = "direction-field"
    else:
        return
    raw = record["raw"].splitlines()
    for field in fields:
        if not record.get(field):
            continue
        number = record["field_lines"][field]
        line = raw[number - 1]
        # A cleared field must never reattach to matching prose in the body.
        ref = line_ref(f"{tag}\0{field}\0{line}")
        yield field, {"path": path.relative_to(root).as_posix(), "start": number, "end": number,
                      "lines": [{"n": number, "text": line}], "ref": ref, "href": source_link(record, number, ref)}


@overload
def source_fragment(
    root: Path,
    path: Path,
    record: Mapping[str, Any],
    number: int,
    *,
    linked: Literal[True] = ...,
    visible: Mapping[int, str] | None = ...,
    cited_ref: str | None = ...,
    bind_section: bool = ...,
) -> Citation: ...


@overload
def source_fragment(
    root: Path,
    path: Path,
    record: Mapping[str, Any],
    number: int,
    *,
    linked: Literal[False],
    visible: Mapping[int, str] | None = ...,
    cited_ref: str | None = ...,
    bind_section: bool = ...,
) -> UnlinkedCitation: ...


@overload
def source_fragment(
    root: Path,
    path: Path,
    record: Mapping[str, Any],
    number: int,
    *,
    linked: bool = ...,
    visible: Mapping[int, str] | None = ...,
    cited_ref: str | None = ...,
    bind_section: bool = ...,
) -> Citation | UnlinkedCitation: ...


def source_fragment(
    root: Path,
    path: Path,
    record: Mapping[str, Any],
    number: int,
    *,
    linked: bool = True,
    visible: Mapping[int, str] | None = None,
    cited_ref: str | None = None,
    bind_section: bool = True,
) -> Citation | UnlinkedCitation:
    """Build a citation from a single file revision, including its nearby lines."""
    first = record["body_start"]
    lines = record["body"].splitlines()
    index = number - first
    if not 0 <= index < len(lines):
        raise storage.ConflictError("Строка источника изменилась. Повторите вопрос.")
    is_stream = record["type"] in ("project", "direction")
    is_archive = record["type"] in archive_reader.ARCHIVE_TYPES
    if visible is None and (is_stream or is_archive):
        visible = dict(visible_body_lines(record, root=root))
    if visible is not None and number not in visible:
        raise storage.ConflictError("Строка источника изменилась. Повторите вопрос.")
    context = range(max(0, index - 2), min(len(lines), index + 3))
    rows: list[CitationLine] = [
        {"n": first + i, "text": visible[first + i] if isinstance(visible, Mapping) else lines[i]}
        for i in context
        if visible is None or first + i in visible
    ]
    source: dict[str, Any] = {"path": path.relative_to(root).as_posix(), "start": number, "end": number, "lines": rows}
    cited_text = archive_reader.original_citation(record, number, cited_ref)
    if cited_text is not None:
        next(row for row in rows if row["n"] == number)["text"] = cited_text
    if linked:
        ref = cited_ref if cited_text is not None and cited_ref is not None else line_ref(lines[index])
        plan = archive_reader.latest_plan(record, root=root) if is_stream else None
        section = None
        if bind_section and (is_stream or record["type"] == "note"):
            section = section_fingerprint(section_index(lines, start=0), index + 1,
                                          unique=lines.count(lines[index]) == 1, project=is_stream)
            source["section"] = section
        source.update(ref=ref, href=source_link(record, number, ref, plan, section=section))
        if is_archive:
            source["id"] = record["id"]
        if plan:
            source["archivePlan"] = plan
        if "evidence" in record:
            evidence = record["evidence"]
            source["evidence"] = evidence
            source["evidenceHref"] = f"/evidence/{quote(evidence['personId'], safe='')}/{quote(evidence['factId'], safe='')}"
        return cast(Citation, source)
    return cast(UnlinkedCitation, source)


def open_card_citation(
    root: Path, data: Mapping[str, Any], *, direction_ids: Collection[str] | None = None
) -> tuple[Mapping[str, Any], Citation]:
    """Resolve a project, direction, note, or history-archive citation after renames or rotations."""
    record_id, number, ref, plan, section = validate_citation_shape(data)
    record: Mapping[str, Any]
    if archive_reader.is_archive_id(record_id):
        record = archive_reader.by_id(root, record_id)
        path = root / record["path"]
        allowed = direction_ids is None or record["direction"] in direction_ids
    else:
        path = storage.find_record(root, record_id)
        record = storage.read_record(path, include_raw=True)
        allowed = record["type"] in ("project", "direction", "note") and (
            direction_ids is None
            or (record["id"] if record["type"] == "direction" else record["direction"]) in direction_ids
        )
    if record["id"] != record_id or not allowed:
        raise ValueError("Запись находится за пределами выбранной области поиска.")
    for _, source in state_sources(root, path, record):
        if source["ref"] == ref:
            return record, source
    available = dict(visible_body_lines(record, root=root))
    lines = record["body"].splitlines()
    first = record["body_start"]
    is_stream = record["type"] in ("project", "direction")
    sections = section_index(lines, start=0) if (is_stream or record["type"] == "note") else None
    prior_rotation = is_stream and archive_reader.latest_plan(record, root=root) != plan
    if sections is not None and section is None and not prior_rotation:
        if len(sections.numbers) > 1 and not first <= number < first + len(lines):
            raise storage.ConflictError("Не удалось подтвердить исходный раздел ссылки.")
        section = section_fingerprint(sections, max(1, number - first + 1))

    def matches(n: int) -> bool:
        line = lines[n - first]
        if line_ref(line) != ref:
            return False
        if sections is None or section is None:
            return True
        current = section_fingerprint(sections, n - first + 1, unique="." in section and lines.count(line) == 1,
                                      project=is_stream)
        return same_section(section, current)

    original = archive_reader.original_citation(record, number, ref)
    if prior_rotation or number not in available or (original is None and not matches(number)):
        candidates = [n for n in available if matches(n)]
        if prior_rotation:
            path, record, number = archive_reader.citation_line(root, path, record, number, ref, candidates, plan)
            if record["type"] in archive_reader.ARCHIVE_TYPES:
                available = archive_reader.visible_lines(record)
        elif len(candidates) == 1:
            number = candidates[0]
        else:
            raise storage.ConflictError("Строка источника изменилась. Задайте вопрос ещё раз.")
    return record, source_fragment(root, path, record, number, visible=available, cited_ref=ref)

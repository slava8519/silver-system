"""Read and edit report prose and evidence without rewriting unrelated Markdown."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json
import re

from ..core import state_store, storage
from ..core.markdown_sections import fenced_lines
from . import report_sources
from .report_formats import Row, Sources, checked_id, content_hash, template_record, version_number

FOOTER = "<!-- second-brain:report-evidence -->"
END = "<!-- /second-brain:report-evidence -->"
SOURCE = "<!-- report-source "
TEMPLATE_LINK = {"ru": "Шаблон выпуска — ", "en": "Report template — "}
_EVIDENCE_HEADING = {"ru": "## Основания выпуска", "en": "## Supporting evidence"}


def _infer_root(record: Row, root: Path | None = None) -> Path | None:
    if root is not None:
        return Path(root).resolve()
    raw_path = record.get("_path") if isinstance(record, dict) else None
    if raw_path:
        cpath = Path(raw_path).resolve()
        for parent in cpath.parents:
            if parent.name == "Reports":
                return parent.parent
    return None


def _state_sources(root: Path | None, record: Row) -> Sources:
    resolved = _infer_root(record, root)
    if resolved is None or not isinstance(record, dict) or not record.get("id"):
        return []
    present, raw = state_store.get_domain(resolved, "report_issue", record["id"], "sources")
    if not present:
        return []
    return _validate_sources(raw)


def _validate_sources(raw: object) -> Sources:
    if not isinstance(raw, list):
        raise ValueError("Повреждён список оснований выпуска в структурированном состоянии.")
    validated = []
    for item in raw:
        report_sources.validate_saved(item)
        validated.append(dict(item))
    return validated


def approval_hash(row: Row, body: str) -> str:
    fields = ("id", "title", "template_id", "template_version", "template_revision", "series_id",
              "period_start", "period_end", "as_of", "release_date")
    values = [str(row.get(key) or "") for key in fields]
    return content_hash([*values, body.replace("\r\n", "\n").replace("\r", "\n")])


def approval_hash_v2(row: Row, body: str, sources: Sources) -> str:
    fields = ("id", "title", "template_id", "template_version", "template_revision", "series_id",
              "period_start", "period_end", "as_of", "release_date")
    values = [str(row.get(key) or "") for key in fields]
    return content_hash(["v2", *values, body.replace("\r\n", "\n").replace("\r", "\n"), sources])


def approval_state(row: Row, *, root: Path | None = None) -> str | None:
    if row.get("editorial_status") != "final" or row.get("publication_status") == "posted":
        return None
    if not row.get("finalized_hash"):
        return "legacy"
    if approval_hash(row, row["body"]) == row["finalized_hash"]:
        return "verified"
    if row.get("evidence_hash") or (FOOTER not in row["body"] and SOURCE not in row["body"]):
        try:
            saved = _state_sources(root, row)
        except ValueError:
            return "changed"
        if approval_hash_v2(row, row["body"], saved) == row["finalized_hash"]:
            return "verified"
    return "changed"


def editorial_status(row: Row, *, root: Path | None = None) -> str | None:
    if row.get("publication_status") == "posted":
        return "posted"
    if "editorial_status" in row["field_lines"]:
        if approval_state(row, root=root) == "changed":
            return "draft"
        status = row.get("editorial_status")
        return status if status in ("draft", "final") else None
    if "publication_status" in row["field_lines"]:
        return "draft" if row.get("publication_status") == "draft" else None
    if (row.get("draft") or "").lower() == "true":
        return "draft"
    return None


_TEMPLATE_LINK_LINE = re.compile(
    r"^(?:Шаблон выпуска — |Report template — )\[(?:\\.|[^\]\\])*\]\([^)]+\)\s*$"
)


def _value_at(message: str, line: int) -> ValueError:
    err = ValueError(message)
    setattr(err, "line", line)
    return err


def issue_parts(record: Row, *, root: Path | None = None, prepared: Sources | None = None) -> tuple[str, str, str, Sources]:
    """Separate authored text from the exact stored Markdown of the evidence appendix."""
    lines = record["body"].splitlines(keepends=True)
    first = record["body_start"]
    code, unclosed = fenced_lines(lines)
    # Legacy mode: explicit <!-- second-brain:report-evidence --> / <!-- /second-brain:report-evidence --> markers
    # outside fenced code, OR (after an unclosed fence) a real legacy appendix at the end of the file.
    last_tpl = next(
        (i for i in range(len(lines) - 1, -1, -1)
         if (i not in code or i > unclosed) and _TEMPLATE_LINK_LINE.fullmatch(lines[i].rstrip("\r\n"))),
        None,
    )
    tail_is_legacy = (
        last_tpl is not None and last_tpl >= 2
        and lines[last_tpl - 2].rstrip("\r\n") == FOOTER
        and not lines[last_tpl - 1].strip()
    )
    has_legacy = tail_is_legacy or any(
        lines[i].rstrip("\r\n") in (FOOTER, END) or lines[i].rstrip("\r\n").startswith(SOURCE)
        for i in range(len(lines))
        if i not in code
    )
    if has_legacy:
        appendix = next((i for i in range(len(lines) - 3, unclosed, -1)
                         if lines[i].rstrip("\r\n") == FOOTER and not lines[i+1].strip()
                         and any(lines[i+2].startswith(prefix + "[") for prefix in TEMPLATE_LINK.values())), len(lines))
        start = end = None
        saved = []
        for index, raw in enumerate(lines):
            if index in code and not (start is None and index == appendix or start == appendix and end is None):
                continue
            line = raw.rstrip("\r\n")
            if line == FOOTER:
                if start is not None:
                    raise _value_at(f"Раздел оснований выпуска открыт повторно, строка {first + index}.", first + index)
                start = index
            elif line == END:
                if start is None or end is not None:
                    raise _value_at(f"Лишняя закрывающая отметка раздела оснований, строка {first + index}.", first + index)
                end = index
            elif start is not None and end is None and line.startswith(SOURCE):
                try:
                    if not line.endswith(" -->"):
                        raise ValueError
                    source = json.loads(line[len(SOURCE):-4])
                    report_sources.validate_saved(source)
                except ValueError as error:
                    raise _value_at(f"Повреждена запись основания выпуска, строка {first + index}.", first + index) from error
                saved.append(source)
        if start is None:
            return record["body"], "", "", saved
        if end is None:
            raise _value_at(f"В выпуске не закрыт раздел оснований, строка {first + start}.", first + start)
        return "".join(lines[:start]), "".join(lines[start:end + 1]), "".join(lines[end + 1:]), saved

    # Pure CommonMark mode: detect managed template link + optional ## Основания выпуска / ## Supporting evidence.
    saved = _state_sources(root, record) if prepared is None else prepared
    start = None
    for index in range(len(lines) - 1, -1, -1):
        if index in code and index <= unclosed:
            continue
        if _TEMPLATE_LINK_LINE.fullmatch(lines[index].rstrip("\r\n")):
            start = index
            break
    if start is None:
        return record["body"], "", "", saved
    end = start
    lang = "en" if lines[start].startswith(TEMPLATE_LINK["en"]) else "ru"
    cursor = start + 1
    while cursor < len(lines) and not lines[cursor].strip():
        cursor += 1
    if cursor < len(lines) and lines[cursor].rstrip("\r\n") == _EVIDENCE_HEADING[lang]:
        end = cursor
        cursor += 1
        while cursor < len(lines) and not lines[cursor].strip():
            cursor += 1
        while cursor < len(lines) and lines[cursor].startswith("- "):
            end = cursor
            cursor += 1
    return "".join(lines[:start]), "".join(lines[start:end + 1]), "".join(lines[end + 1:]), saved


def issue_content(record: Row, *, root: Path | None = None) -> tuple[str, Sources]:
    before, _, after, saved = issue_parts(record, root=root)
    return (before + after).strip("\r\n"), saved


def _source_rows(root: Path, sources: Sources, language: str, folder: Path) -> list[str]:
    lines = [_EVIDENCE_HEADING[language], ""] if sources else []
    line_label = "line" if language == "en" else "строка"
    quotes = ("“", "”") if language == "en" else ("«", "»")
    for item in sources:
        label = f"{item['path']} · {line_label} {item['line']}"
        link = storage.markdown_link(label, root / item["path"], folder)
        claim = storage.markdown_label(item["claim"]) + " — " if item.get("claim") else ""
        lines.append(f"- {claim}{quotes[0]}{storage.markdown_label(item['quote'])}{quotes[1]} · {link}")
    return lines


def render_issue(root: Path, body: str, template: Row, sources: Sources, language: str, *, folder: Path) -> str:
    link = storage.markdown_link(template["title"] + f" · v{template['version']}", root / template["path"], folder)
    parts = [body, "", TEMPLATE_LINK[language] + link]
    rows = _source_rows(root, sources, language, folder)
    if rows:
        parts.extend(["", *rows])
    parts.append("")
    return "\n".join(parts)


def edited_sources(root: Path, record: Row, requested: Sources, newline: str) -> tuple[str, Sources | None]:
    folder = Path(record["_path"]).parent
    before, appendix, after, saved = issue_parts(record, root=root)
    if not isinstance(requested, list) or len(requested) > 60:
        raise ValueError("Укажите до 60 ссылок на строки источников.")
    kept = {content_hash(item): item for item in saved}
    sources = []
    for item in requested:
        if isinstance(item, dict) and item.keys() == {"keep"}:
            old = kept.get(item["keep"]) if isinstance(item["keep"], str) else None
            if old is None:
                raise storage.ConflictError("Список оснований изменился. Перечитайте выпуск.")
            checked = old
        else:
            checked, = report_sources.verify(root, [item])
        if checked not in sources:
            sources.append(checked)
    if sources == saved:
        return record["body"], None
    if not appendix:
        template, _ = template_record(root, record["template_id"], version_number(record["template_version"]))
        rendered = render_issue(root, "", template, sources, storage.vault_language(root), folder=folder).lstrip("\n").replace("\n", newline)
        return before.rstrip("\r\n") + newline * 2 + rendered, sources
    lines = appendix.splitlines(keepends=True)
    is_legacy = any(raw.rstrip("\r\n") in (FOOTER, END) for raw in lines)
    # Replace just the managed source list. Separate notes around the list and the
    # exact link to the chosen template edition stay where the owner put them.
    language = "en" if any(line.startswith(TEMPLATE_LINK["en"] + "[") for line in lines) else "ru"
    if is_legacy:
        visible_rows = _source_rows(root, saved, language, folder)
        expected = (
            [*visible_rows[:2], *[
                line
                for row, item in zip(visible_rows[2:], saved)
                for line in (row, SOURCE + storage.comment_json(item) + " -->")
            ]]
            if saved else []
        )
        legacy_start = next((i for i, raw in enumerate(lines) if raw.rstrip("\r\n") == _EVIDENCE_HEADING[language]), len(lines) - 1)
        if [line.rstrip("\r\n") for line in lines[legacy_start:legacy_start+len(expected)]] != expected:
            raise storage.ConflictError("Раздел оснований изменён вручную. Сверьте его Markdown перед заменой источников.")
        # Upgrade legacy appendix to pure CommonMark cleanly when editing sources!
        lines[legacy_start:legacy_start+len(expected)] = [line + newline for line in _source_rows(root, sources, language, folder)]
        cleaned = []
        for raw in lines:
            if raw.rstrip("\r\n") in (FOOTER, END):
                continue
            cleaned.append(raw)
        while cleaned and not cleaned[0].strip():
            cleaned.pop(0)
        while cleaned and not cleaned[-1].strip():
            cleaned.pop()
        return before + "".join(cleaned) + after, sources

    expected = _source_rows(root, saved, language, folder)
    new_rows = _source_rows(root, sources, language, folder)
    if not saved:
        if new_rows:
            if lines and not lines[-1].endswith(("\r", "\n")):
                lines[-1] += newline
            lines.extend([newline, *(line + newline for line in new_rows)])
        return before + "".join(lines) + after, sources
    start = next((i for i, raw in enumerate(lines) if raw.rstrip("\r\n") == _EVIDENCE_HEADING[language]), None)
    if start is None or [line.rstrip("\r\n") for line in lines[start:start+len(expected)]] != expected:
        raise storage.ConflictError("Раздел оснований изменён вручную. Сверьте его Markdown перед заменой источников.")
    if new_rows:
        lines[start:start+len(expected)] = [line + newline for line in new_rows]
    else:
        cut_start = start - 1 if start > 0 and not lines[start - 1].strip() else start
        del lines[cut_start:start + len(expected)]
    return before + "".join(lines) + after, sources


def validate_issue_prose(body: str) -> None:
    body_lines = body.splitlines()
    code, _ = fenced_lines(body_lines)
    if any(n not in code and (FOOTER in line or END in line) for n, line in enumerate(body_lines)):
        raise ValueError("В текст выпуска попала служебная разметка источников.")
    if not any(line.strip() and not re.match(r"^\s*#{1,6}(?:\s|$)", line) for line in body_lines):
        raise ValueError("Добавьте текст выпуска под заголовками.")


def require_filled_template(body: str, template: Row) -> None:
    if body.strip().replace("\r\n", "\n") == template["body"].strip().replace("\r\n", "\n"):
        raise ValueError("Заполните шаблон текстом выпуска.")


def check_final_text(root: Path, record: Row, prose: str) -> None:
    template, _ = template_record(root, checked_id(record["template_id"]), version_number(record["template_version"]))
    if record.get("template_revision") and template["revision"] != record["template_revision"]:
        raise storage.ConflictError("Файл использованной версии шаблона изменился. Сверьте его перед сохранением выпуска.")
    validate_issue_prose(prose)
    require_filled_template(prose, template)


def edited_issue_body(record: Row, prose: str, newline: str, *, root: Path | None = None) -> str:
    before, appendix, after = record["body"], "", ""
    authored = record["type"] == "report_issue"
    if authored:
        before, appendix, after, _ = issue_parts(record, root=root)
    previous = (before + after).strip("\r\n").replace("\r\n", "\n").replace("\r", "\n")
    if previous == prose:
        return str(record["body"])
    prose = prose.replace("\n", newline)
    result = prose + (newline if record["body"].endswith(("\n", "\r")) else "")
    if not authored:
        return result
    validate_issue_prose(prose)
    # A manual addition can follow the managed appendix. Keep its position
    # if either side is still identifiable in the edited text.
    suffix = after.rstrip("\r\n")
    prefix = before.lstrip("\r\n")
    if appendix and suffix and prose.endswith(suffix) and (prose == suffix or prose[:-len(suffix)].endswith(newline)):
        result = prose[:-len(suffix)] + appendix + after
    elif after.strip() and prefix and prose.startswith(prefix):
        result = prefix + appendix + prose[len(prefix):] + newline
    elif appendix:
        result = prose + newline * 2 + appendix
    visible, kept, tail, _ = issue_parts({**record, "body": result}, root=root)
    if kept != appendix or (visible + tail).strip("\r\n") != prose:
        raise ValueError("Проверьте границы блоков кода возле раздела оснований выпуска.")
    return result



@dataclass(frozen=True)
class EvidenceReview:
    """One read of the Markdown appendix and its associated structured state."""

    prose: str
    sources: Sources
    raw_state: bytes | None
    category: str
    warning: str | None

    def require_consistent(self) -> None:
        if self.warning:
            raise storage.ConflictError(self.warning)


def evidence_marker(sources: Sources) -> str:
    """The literal empty marker means the report intentionally requires no JSON."""
    return "sha256-" + content_hash(sources) if sources else "empty"


def review_evidence(root: Path, record: Row) -> EvidenceReview:
    """Inspect, never migrate, a legacy or current report. Do not equate loss with no citations."""
    identifier = record["id"]
    path = state_store.state_path(root, "report_issue", identifier)
    raw = state_store.read_bytes(root, "report_issue", identifier)
    stored: Sources = []
    warning = None
    if raw is not None:
        state = state_store.parse_state(root, path, raw, expected_kind="report_issue", expected_id=identifier)
        if "sources" not in state:
            warning = "В файле состояния отсутствует список оснований выпуска."
        else:
            stored = _validate_sources(state["sources"])
    before, appendix, after, sources = issue_parts(record, root=root, prepared=stored)
    marker = record.get("evidence_hash")
    if appendix.startswith(FOOTER):
        category = "reportInline"
        if marker is not None or raw is not None:
            warning = "Одновременно найдены встроенные и отдельные основания. Сверьте обе версии."
    else:
        category = ("reportLegacy" if marker is None else "reportLinked" if sources else "reportEmpty")
        if "evidence_hash" in record["field_lines"] and marker != evidence_marker(sources):
            warning = "Основания выпуска изменились или отсутствуют. Сверьте Markdown и файл состояния."
        rows = appendix.splitlines()
        language = "en" if appendix.startswith(TEMPLATE_LINK["en"]) else "ru"
        heading = _EVIDENCE_HEADING[language]
        listed = rows[rows.index(heading):] if heading in rows else []
        folder = Path(record["_path"]).parent
        if marker is not None and listed != _source_rows(root, sources, language, folder):
            warning = "Список оснований в Markdown расходится с файлом состояния. Сверьте обе версии."
        elif marker is None and bool(listed) != bool(sources):
            warning = "Не удалось подтвердить полный список оснований прежнего выпуска. Сверьте обе версии."
    return EvidenceReview((before + after).strip("\r\n"), sources, raw, category, warning)

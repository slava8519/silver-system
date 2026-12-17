"""Line-level evidence for reports, including plain Markdown in older vaults."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Iterable, Mapping
import re

from ..core import archive_reader, evidence, storage
from ..core import citations
from ..core.markdown_sections import (
    quote_is_visible,
    section_at as _section_at,
    section_index as _section_index,
)
from ..search.api import PRIVATE_MARKER, ProjectEntrySources, document_text, private_source_lines


_PROJECT_FIELD_PREFIXES = tuple(key + ":" for key in storage.PROJECT_EVIDENCE_FIELDS)


def relative_source_path(value: object) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value or any(ord(c) < 32 for c in value):
        raise ValueError("Укажите путь к Markdown-файлу внутри хранилища.")
    path = PurePosixPath(value)
    if evidence.is_original_path(value):
        return path
    if (path.is_absolute() or PureWindowsPath(value).drive or path.as_posix() != value
            or any(part.startswith(".") or ":" in part for part in path.parts) or path.suffix.lower() != ".md"):
        raise ValueError("Укажите относительный путь к Markdown-файлу хранилища без скрытых папок.")
    if storage.is_personalization_path(path):
        raise ValueError("Настройки персонализации нельзя использовать как источник отчёта.")
    return path


def _identity(lines: Iterable[str]) -> str | None:
    rows = iter(lines)
    if next(rows, "").rstrip("\r\n") != "---":
        return None
    for row in rows:
        if row.rstrip("\r\n") in ("---", "..."):
            break
        if row.startswith("id:"):
            value = storage.parse_scalar(row[3:])
            return value if isinstance(value, str) and value else None
    return None


def _private(path: PurePosixPath) -> bool:
    return any(part.casefold() == "people" for part in path.parts) or path.as_posix().casefold() == "settings/owner.md"


class _PrivateEvidence(ValueError):
    """Do not echo a formerly shared quote if it is now marked personal."""


def _protected_lines(root: Path, digest: str, originals: dict[Path, Any] | None) -> set[int]:
    key = root / (digest + "\0privacy")
    protected = originals.get(key) if originals is not None else None
    if protected is None:
        try:
            protected = private_source_lines(root, digest, cache=originals)
        except (ValueError, OSError) as exc:
            raise _PrivateEvidence("Не удалось проверить видимость источника выпуска.") from exc
        if originals is not None:
            originals[key] = protected
    return protected


def _shared_lines(
    root: Path, relative: PurePosixPath, digest: str, lines: list[str], number: int | None,
    originals: dict[Path, Any] | None,
) -> list[str]:
    # Keep the evidence cache intact. It contains the exact original for integrity checks.
    if originals is not None:
        originals[root / (relative.as_posix() + "\0sourceDigest")] = digest
    protected = _protected_lines(root, digest, originals)
    if not protected:
        return lines
    if number is None or type(number) is not int or number in protected:
        raise _PrivateEvidence("Личная строка не может быть основанием общего выпуска.")
    return ["" if n in protected else text for n, text in enumerate(lines, 1)]


def _managed_lines(
    root: Path, relative: PurePosixPath, number: int | None, originals: dict[Path, Any] | None,
) -> list[str]:
    try:
        raw, visible = document_text(root, relative.as_posix(), records=originals)
    except storage.UnmanagedMarkdown:
        raise
    except (ValueError, OSError) as exc:
        raise _PrivateEvidence("Нельзя проверить доступ к исходной записи.") from exc
    lines = visible.splitlines()
    if raw != visible:
        if number is None or not 1 <= number <= len(lines) or lines[number-1] != raw.splitlines()[number-1]:
            raise _PrivateEvidence("Основание записи недоступно.")
    return lines


def _read(
    root: Path, relative: object, *, number: int | None = None, originals: dict[Path, Any] | None = None,
) -> list[str]:
    relative = relative_source_path(relative)
    if _private(relative):
        raise _PrivateEvidence("Для личных карточек используйте профильный просмотр.")
    if re.fullmatch(r"Sources/Processed/[a-f0-9]{64}\.md", relative.as_posix(), re.I):
        raise _PrivateEvidence("Выберите цитату из оригинала вместо квитанции разбора.")
    if archive_reader.archive_path(relative):
        return _managed_lines(root, relative, number, originals)
    if evidence.is_original_path(relative.as_posix()):
        digest, lines = evidence.original_identity_lines(root, relative, cache=originals)
        return _shared_lines(root, relative, digest, lines, number, originals)
    path = storage.inside_vault(root, relative)
    if not path.is_file():
        raise FileNotFoundError(f"Источник недоступен: {relative}")
    folded = tuple(part.casefold() for part in relative.parts)
    if folded[0] in ("projects", "directions", "tasks", "reports") or folded[:2] == ("archive", "tasks"):
        return _managed_lines(root, relative, number, originals)
    if folded[0] == "inbox" or folded[:2] in (("archive", "inbox"), ("sources", "originals"), ("sources", "extracted")):
        raw = path.read_bytes()
        return _shared_lines(root, relative, sha256(raw).hexdigest(), raw.decode("utf-8-sig").splitlines(), number, originals)
    return path.read_text(encoding="utf-8-sig").splitlines()


def publication_lines(root: Path, path: PurePosixPath) -> list[str]:
    """Only a wholly public original can serve as the full published edition."""
    if path.parts[:2] != ("Sources", "Originals"):
        raise ValueError("Укажите сохранённый текст в Sources/Originals/ или Sources/Extracted/.")
    return _read(root, path.as_posix())


def _project_field_refs(root: Path, relative: str, lines: list[str]) -> dict[int, str] | None:
    """Use the same public field lines and fingerprints as a project-state citation."""
    if not lines or lines[0] != "---":
        return None
    end = next((n for n in range(1, len(lines)) if lines[n] in ("---", "...")), None)
    if end is None:
        return None
    header = "\n".join(lines[:end + 1]) + "\n"
    path = root / relative
    try:
        record, _ = storage.parse_record(path, header.encode(), kinds=("project",))
    except ValueError:
        # Free-form, unmanaged Markdown is a supported report source.
        return None
    record["raw"] = header
    return {source["start"]: source["ref"] for _, source in citations.state_sources(root, path, record)}


def _is_stream_card(root: Path, relative: str, lines: list[str]) -> bool:
    """Return True if the Markdown frontmatter declares a project or direction card."""
    if not lines or lines[0] != "---":
        return False
    end = next((n for n in range(1, len(lines)) if lines[n] in ("---", "...")), None)
    if end is None:
        return False
    header = "\n".join(lines[:end + 1]) + "\n"
    try:
        storage.parse_record(root / relative, header.encode(), kinds=("project", "direction"))
        return True
    except ValueError:
        return False


def _supports_quote(root: Path, path: str, lines: list[str], number: int, quote: str, *,
                    archived: Mapping[str, Any] | None = None) -> bool:
    """A visible quotation from generated project or direction prose also depends on its primary evidence."""
    if PurePosixPath(path).suffix.lower() != ".md":
        return True
    if not quote_is_visible(lines, number, quote):
        return False
    if archived is None and not archive_reader.archive_path(path) and not _is_stream_card(root, path, lines):
        return True
    if archived is not None:
        record = archived
    elif archive_reader.archive_path(path):
        record = archive_reader.read_path(root, path)
    else:
        try:
            record, _ = storage.parse_record(root / path, "\n".join(lines).encode(), kinds=("project", "direction"))
        except storage.UnmanagedMarkdown:
            return True
    return bool(ProjectEntrySources(root, require_originals=True).accepts_line(record, number))


def validate_saved(item: object) -> None:
    if not isinstance(item, dict):
        raise ValueError("Повреждён раздел оснований выпуска.")
    relative_source_path(item.get("path"))
    if (type(item.get("line")) is not int or item["line"] < 1
            or not isinstance(item.get("ref"), str) or not re.fullmatch("[0-9a-f]{64}", item["ref"])
            or not isinstance(item.get("quote"), str) or not 0 < len(item["quote"]) <= 600
            or "claim" in item and not isinstance(item["claim"], str)
            or "id" in item and not isinstance(item["id"], str)
            or "sourceDigest" in item and not (isinstance(item["sourceDigest"], str)
                                                and re.fullmatch("[0-9a-f]{64}", item["sourceDigest"]))
            or "scope" in item and item["scope"] not in ("field", "text")
            or "sectionRef" in item and not (isinstance(item["sectionRef"], str) and re.fullmatch("[0-9a-f]{64}", item["sectionRef"]))
            or "sectionTitle" in item and not isinstance(item["sectionTitle"], str)
            or "sectionSlot" in item and not (isinstance(item["sectionSlot"], str)
                                               and re.fullmatch(r"(?:[1-9][0-9]*/[1-9][0-9]*(?:\.[1-9][0-9]*/[1-9][0-9]*){0,5})?", item["sectionSlot"]))):
        raise ValueError("Проверьте ссылку и цитату в разделе оснований выпуска.")


def verify(root: Path, provided: object) -> list[dict[str, Any]]:
    if provided is None:
        return []
    if not isinstance(provided, list) or len(provided) > 60:
        raise ValueError("Укажите до 60 ссылок на строки источников.")
    result = []
    originals: dict[Path, Any] = {}
    for item in provided:
        if not isinstance(item, dict):
            raise ValueError("Для основания укажите путь и номер строки.")
        relative = relative_source_path(item.get("path")).as_posix()
        try:
            lines = _read(root, relative, number=item.get("line"), originals=originals)
        except FileNotFoundError as error:
            raise ValueError(f"Не удалось найти источник «{relative}». Проверьте путь от корня хранилища.") from error
        number = item.get("line")
        if (type(number) is int and number > 0 and item.get("id") and item.get("ref") and item.get("quote")
                and _is_stream_card(root, relative, lines)):
            stream_card = storage.read_record(root / relative)
            latest = archive_reader.latest_plan(stream_card, root=root)
            if (latest and item["id"] == stream_card["id"] and number >= stream_card["body_start"]
                    and item.get("archivePlan") != latest):
                checked = resolve(root, item, "")
                if not checked["available"]:
                    raise storage.ConflictError("Строка источника изменилась. Перечитайте основание.")
                relative, number = checked["path"], checked["line"]
                if archive_reader.archive_path(relative):
                    item = {**item, "id": archive_reader.read_path(root, relative)["id"]}
                lines = _read(root, relative, number=number, originals=originals)
        if type(number) is not int or not 1 <= number <= len(lines):
            raise ValueError(f"Строка источника не найдена: {relative}.")
        text = lines[number - 1]
        original = evidence.is_original_path(relative)
        identity = PurePosixPath(relative).stem if original else _identity(lines)
        archived = None
        if archive_reader.archive_path(relative):
            archived = archive_reader.read_path(root, relative)
            if number not in archive_reader.visible_lines(archived):
                raise ValueError("Укажите строку записи в архиве истории.")
            identity = archived["id"]
            original_text = archive_reader.original_citation(archived, number, item.get("ref"))
            if original_text is not None:
                text = original_text
                lines[number - 1] = text
        quote = item.get("quote", text.strip())
        if not isinstance(quote, str) or not quote.strip() or len(quote) > 600 or quote not in text:
            raise ValueError(f"Нужна точная цитата до 600 символов: {relative}, строка {number}.")
        if not _supports_quote(root, relative, lines, number, quote, archived=archived):
            raise storage.ConflictError(f"Сверьте видимый текст и первоисточник цитаты: {relative}, строка {number}.")
        line_ref = citations.line_ref(text)
        supplied_id = item.get("id", identity)
        if supplied_id != identity and not (original and supplied_id and supplied_id == _identity(lines)):
            raise storage.ConflictError("Карточка источника изменилась. Перечитайте основание.")
        field_ref = scope = None
        if text.startswith(_PROJECT_FIELD_PREFIXES):
            fields = _project_field_refs(root, relative, lines)
            if fields is not None:
                field_ref = fields.get(number)
            scope = "field" if field_ref else "text"
        ref = field_ref or line_ref
        if item.get("ref", ref) not in (ref, line_ref) or item.get("scope", scope) != scope:
            raise storage.ConflictError("Строка источника изменилась. Перечитайте основание.")
        source = {"path": relative, "line": number, "quote": quote, "ref": ref}
        digest = originals.get(root / (relative + "\0sourceDigest"))
        if digest and digest != identity:
            source["sourceDigest"] = digest
        if identity and scope != "field" and _is_stream_card(root, relative, lines):
            stream_card = storage.read_record(root / relative)
            if number >= stream_card["body_start"]:
                plan = archive_reader.latest_plan(stream_card, root=root)
                if plan:
                    source["archivePlan"] = plan
        if not original and scope != "field" and not archive_reader.archive_path(relative):
            section, slot = _section_at(_section_index(lines), number)
            source.update(sectionRef=citations.line_ref(section), sectionSlot=slot)
            if item.get("sectionRef", source["sectionRef"]) != source["sectionRef"] or item.get("sectionSlot", slot) != slot:
                raise storage.ConflictError("Раздел источника изменился. Перечитайте основание.")
            if section:
                source["sectionTitle"] = section.replace("\n", " › ")[:300]
        if scope:
            source["scope"] = scope
        if identity:
            source["id"] = identity
        claim = item.get("claim", "")
        if not isinstance(claim, str) or len(claim) > 600:
            raise ValueError("Связь источника с тезисом опишите текстом до 600 символов.")
        if claim.strip():
            source["claim"] = claim.strip()
        if source not in result:
            result.append(source)
    return result


def _locate(root: Path, saved: Mapping[str, Any], originals: dict[Path, Any] | None) -> tuple[str, list[str]]:
    relative = relative_source_path(saved["path"])
    if archive_reader.archive_path(relative):
        part = archive_reader.read_path(root, relative)
        if saved.get("id") and saved["id"] != part["id"]:
            raise storage.ConflictError("ID квартального архива изменился.")
        number = saved["line"]
        lines = _managed_lines(root, relative, number, originals)
        original = archive_reader.original_citation(part, number, saved["ref"])
        if original is not None and number in archive_reader.visible_lines(part):
            lines[number-1] = original
        return saved["path"], lines
    if evidence.is_original_path(saved["path"]):
        lines = _read(root, saved["path"], number=saved["line"], originals=originals)
        # Earlier Markdown reports used the original's embedded card ID, if present.
        if saved.get("id") and saved["id"] != relative.stem and saved["id"] != _identity(lines):
            raise storage.ConflictError("ID источника не соответствует сохранённому оригиналу.")
        return saved["path"], lines
    try:
        lines = _read(root, relative.as_posix(), number=saved["line"], originals=originals)
        if not saved.get("id") or _identity(lines) == saved["id"]:
            return relative.as_posix(), lines
    except FileNotFoundError:
        pass
    # An unmanaged Markdown file has no portable identity after a rename.
    if not saved.get("id") or len(relative.parts) < 2:
        raise FileNotFoundError(relative)
    matches = []
    folder = relative.parts[0]
    folders = storage.KINDS.values() if folder in storage.KINDS.values() else (folder,)
    for candidate in storage.iter_markdown_paths(root, folders=folders):
        name = candidate.relative_to(root)
        if any(part.startswith(".") for part in name.parts) or _private(PurePosixPath(name.as_posix())):
            continue
        try:
            with candidate.open(encoding="utf-8-sig") as stream:
                identifier = _identity(stream)
            if identifier == saved["id"]:
                matches.append(name.as_posix())
                if len(matches) > 1:
                    break
        except (ValueError, OSError):
            continue
    if len(matches) != 1:
        raise FileNotFoundError(relative)
    path = matches[0]
    lines = _read(root, path, number=saved["line"], originals=originals)
    if _identity(lines) != saved["id"]:
        raise FileNotFoundError(relative)
    return path, lines


def resolve(root: Path, saved: Mapping[str, Any], href: str, *, context: bool = False,
            originals: dict[Path, Any] | None = None) -> dict[str, Any]:
    """Keep the original quote on a missing, edited or ambiguously moved line."""
    result = {**saved, "available": False, "href": href}
    if context:
        result["lines"] = []
    try:
        if originals is None:
            originals = {}
        # A receipt survives the deletion or replacement of its original. Respect
        # its current visibility even when only the report's stored excerpt remains.
        address = re.fullmatch(r"Sources/Originals/([0-9a-f]{64})\.(?:md|txt)", saved["path"], re.I)
        digest = address[1].lower() if address else saved.get("sourceDigest")
        if digest:
            protected = _protected_lines(root, digest, originals)
            if saved["line"] in protected:
                raise _PrivateEvidence("Личная строка не может быть основанием общего выпуска.")
            if protected:
                result.pop("sectionTitle", None)
        path, lines = _locate(root, saved, originals)
        scope = saved.get("scope")
        fields = _project_field_refs(root, path, lines)
        sections = _section_index(lines) if "sectionRef" in saved else None
        legacy_project = scope is None and saved.get("id") and saved["path"].startswith("Projects/")
        def matches_line(n: int) -> bool:
            text = lines[n - 1]
            if sections is not None:
                section, slot = _section_at(sections, n)
                if citations.line_ref(section) != saved["sectionRef"] or saved.get("sectionSlot", slot) != slot:
                    return False
            if scope == "field":
                return fields is not None and fields.get(n) == saved["ref"]
            if text.startswith(_PROJECT_FIELD_PREFIXES) and (fields is not None or legacy_project):
                # Old issues stored a plain hash for fields and prose alike. A line
                # resembling project state can only confirm such a field in its header.
                if scope == "text" and fields is not None and n in fields:
                    return False
                if scope is None and (fields is None or n not in fields):
                    return False
            return bool(citations.line_ref(text) == saved["ref"])

        number = saved["line"]
        stream_card = None
        latest_plan = None
        if scope != "field" and saved.get("id") and _is_stream_card(root, path, lines):
            stream_card = storage.read_record(root / path, include_raw=True)
            latest_plan = archive_reader.latest_plan(stream_card, root=root)
        prior_rotation = (stream_card is not None and latest_plan is not None
                          and number >= stream_card["body_start"]
                          and latest_plan != saved.get("archivePlan"))
        if prior_rotation and stream_card is not None:
            matches = [n for n in range(stream_card["body_start"], len(lines) + 1) if matches_line(n)]
            selected, selected_record, number = archive_reader.citation_line(
                root, root / path, stream_card, number, saved["ref"], matches, saved.get("archivePlan"))
            if selected_record["type"] in archive_reader.ARCHIVE_TYPES:
                visible = archive_reader.visible_lines(selected_record)
                original = archive_reader.original_citation(selected_record, number, saved["ref"])
                if original is not None:
                    visible[number] = original
                text = visible[number]
                if saved["quote"] not in text or (scope is None and text.startswith(_PROJECT_FIELD_PREFIXES)):
                    return result
                archive_lines = _managed_lines(root, PurePosixPath(selected.relative_to(root)), number, originals)
                archive_lines[number-1] = text
                if not _supports_quote(root, selected.relative_to(root).as_posix(), archive_lines, number,
                                       saved["quote"], archived=selected_record):
                    return result
                result.update(path=selected.relative_to(root).as_posix(), line=number, available=True)
                if context:
                    result["lines"] = [{"n": n, "text": archive_lines[n-1]} for n in range(number-2, number+3) if n in visible]
                return result
        elif not 1 <= number <= len(lines) or not matches_line(number):
            matches = [n for n in range(1, len(lines) + 1) if matches_line(n)]
            if len(matches) != 1:
                return result
            if ("sectionSlot" not in saved and scope != "field" and not (fields and matches[0] in fields)
                    and not evidence.is_original_path(path) and not archive_reader.archive_path(path)):
                # For earlier reports the old location is the only section hint.
                current_sections = sections or _section_index(lines)
                if (number > len(lines)
                        or _section_at(current_sections, number) != _section_at(current_sections, matches[0])):
                    return result
            number = matches[0]
        if saved["quote"] not in lines[number - 1] or not _supports_quote(root, path, lines, number, saved["quote"]):
            return result
        result.update(path=path, line=number, available=True)
        if context:
            result["lines"] = [{"n": i + 1, "text": lines[i]}
                               for i in range(max(0, number - 3), min(len(lines), number + 2))]
    except _PrivateEvidence:
        result.update(quote=PRIVATE_MARKER)
        for field in ("claim", "sectionTitle"):
            result.pop(field, None)
    except (ValueError, TypeError, OSError):
        pass
    return result

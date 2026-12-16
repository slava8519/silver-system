"""Local text extraction (macOS Vision/PDFKit + zero-dependency Office/Keynote) into searchable Markdown sidecars."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any
from urllib.parse import quote
from xml.etree.ElementTree import ParseError
import zipfile
import zlib

from . import capture
from .extract_common import DEFAULT_MAX_PAGES as DEFAULT_MAX_PAGES, MAX_PAGES_LIMIT as MAX_PAGES_LIMIT, Extraction, Extractor
from .extract_keynote import extract_keynote
from .extract_macos import run_macos_extractor as run_macos_extractor
from .extract_office import extract_docx, extract_pptx, extract_xlsx
from ..core import storage

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".heic", ".heif", ".tif", ".tiff", ".bmp", ".gif"})
PDF_EXTENSIONS = frozenset({".pdf"})
OFFICE_EXTENSIONS = frozenset({".xlsx", ".docx", ".pptx"})
KEYNOTE_EXTENSIONS = frozenset({".key"})
SUPPORTED_EXTENSIONS = IMAGE_EXTENSIONS | PDF_EXTENSIONS | OFFICE_EXTENSIONS | KEYNOTE_EXTENSIONS
_OCR_SUFFIX = ".ocr.md"
_EXTRACTED_SUFFIX = ".extracted.md"
_SOURCE_SHA_RE = re.compile(r'^source_sha256:\s*"?([0-9a-f]{64})"?\s*$', re.M)


def is_extractable(path: str | Path) -> bool:
    return Path(path).suffix.lower() in SUPPORTED_EXTENSIONS


def run_extractor(file_path: Path, *, max_pages: int = DEFAULT_MAX_PAGES) -> Extraction:
    """Dispatch text extraction to pure-Python Office/Keynote extractors or macOS Vision/PDFKit."""
    suffix = file_path.suffix.lower()
    if suffix == ".xlsx":
        return extract_xlsx(file_path, max_pages=max_pages)
    if suffix == ".docx":
        return extract_docx(file_path, max_pages=max_pages)
    if suffix == ".pptx":
        return extract_pptx(file_path, max_pages=max_pages)
    if suffix == ".key":
        return extract_keynote(file_path, preview=run_macos_extractor, max_pages=max_pages)
    return run_macos_extractor(file_path, max_pages=max_pages)


def _source_digest(target: Path) -> str:
    if target.is_file():
        return hashlib.sha256(target.read_bytes()).hexdigest()
    # Deterministic digest for a macOS .key bundle directory
    h = hashlib.sha256()
    total = 0
    for current, dirs, files in os.walk(target):
        parent = Path(current)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (parent / d).is_symlink())
        for name in sorted(files):
            if name.startswith("."):
                continue
            p = parent / name
            if p.is_symlink() or not p.is_file():
                continue
            if p.stat().st_size > capture.MAX_FILE_BYTES - total:
                raise ValueError("Файл превышает допустимый размер 32 МиБ.")
            data = p.read_bytes()
            total += len(data)
            if total > capture.MAX_FILE_BYTES:
                raise ValueError("Файл превышает допустимый размер 32 МиБ.")
            h.update(p.relative_to(target).as_posix().encode("utf-8") + b"\0")
            h.update(data)
    return h.hexdigest()


def _resolve_attachment(root: Path, relative_path: str) -> tuple[Path, str]:
    if not isinstance(relative_path, str) or not relative_path.strip() or "\\" in relative_path:
        raise ValueError("Укажите относительный путь к файлу в Inbox/, Sources/Originals/ или Sources/Attachments/.")
    rel = Path(relative_path)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts or any(part.startswith(".") for part in rel.parts):
        raise ValueError("Укажите безопасный относительный путь внутри хранилища.")
    allowed_root = (
        rel.parts[0] == "Inbox"
        or rel.parts[:2] in (("Sources", "Originals"), ("Sources", "Attachments"))
    )
    if not allowed_root:
        raise ValueError("Извлечение текста поддерживается только для файлов в Inbox/, Sources/Originals/ и Sources/Attachments/.")
    suffix = rel.suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise ValueError("Поддерживаются изображения (PNG, JPG, WEBP, HEIC, TIFF), PDF, XLSX, DOCX, PPTX и Keynote (.key).")
    target = storage.inside_vault(root, rel)
    if not target.exists():
        raise FileNotFoundError(f"Файл не найден: {rel.as_posix()}")
    if suffix == ".key" and target.is_dir():
        return target, rel.as_posix()
    if not target.is_file():
        raise ValueError(f"Ожидался обычный файл: {rel.as_posix()}")
    if target.stat().st_size > capture.MAX_FILE_BYTES:
        raise ValueError("Файл превышает допустимый размер 32 МиБ.")
    return target, rel.as_posix()


def _find_existing_sidecar(root: Path, source_sha256: str) -> Path | None:
    for folder_rel, suffix in (("Inbox", _OCR_SUFFIX), ("Sources/Extracted", _EXTRACTED_SUFFIX)):
        base_dir = storage.inside_vault(root, folder_rel)
        if not base_dir.is_dir():
            continue
        for current, dirs, files in os.walk(base_dir):
            current_path = Path(current)
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (current_path / d).is_symlink())
            for name in sorted(files):
                if not name.endswith(suffix):
                    continue
                candidate = current_path / name
                if candidate.is_symlink() or not candidate.is_file():
                    continue
                try:
                    head = storage.read_header(candidate).decode("utf-8-sig")
                except (OSError, UnicodeDecodeError):
                    continue
                if (_SOURCE_SHA_RE.findall(head) == [source_sha256]
                        and all(f"\n{key}:" in head for key in ("source_attachment", "extractor", "extracted_at"))
                        and head.splitlines()[-1] in ("---", "...")):
                    return candidate
    return None


def _sidecar_path(root: Path, source_rel: str, source_sha256: str) -> Path:
    rel = Path(source_rel)
    if rel.parts[0] == "Inbox":
        folder = storage.inside_vault(root, rel.parent)
        stem = storage.safe_filename(rel.stem)
        candidate = folder / f"{stem}{_OCR_SUFFIX}"
        if not candidate.exists() and not candidate.is_symlink():
            return candidate
        suffix = _OCR_SUFFIX
    else:
        folder = storage.inside_vault(root, Path("Sources") / "Extracted")
        stem = re.sub(r"[^\w.\- ]+", "_", rel.stem, flags=re.UNICODE).strip(" ._")[:60] or source_sha256[:12]
        stem = storage.safe_filename(stem)
        suffix = _EXTRACTED_SUFFIX
    version = 1
    while True:
        label = "" if version == 1 else f" ({version})"
        candidate = folder / f"{stem}-{source_sha256[:8]}{label}{suffix}"
        if not candidate.exists() and not candidate.is_symlink():
            return candidate
        version += 1


def _reused(vault: Path, existing: Path, source_rel: str, source_sha: str) -> dict[str, Any]:
    text = existing.read_text(encoding="utf-8")
    return {
        "path": existing.relative_to(vault).as_posix(),
        "sourcePath": source_rel,
        "sourceSha256": source_sha,
        "reused": True,
        "characters": len(text),
        "lines": len(text.splitlines()),
    }


def _render_sidecar(
    source_rel: str, source_path: Path, sidecar_path: Path, source_sha256: str, extracted: Extraction,
    language: str,
) -> str:
    is_en = language == "en"
    now = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    pages = extracted.get("pages") or []
    extractor = str(extracted.get("extractor") or "macos-vision")
    total_pages = int(extracted.get("totalPages") or len(pages) or 1)
    truncated = bool(extracted.get("truncated"))

    rel_link = Path(os.path.relpath(source_path, start=sidecar_path.parent)).as_posix()
    link_md = f"[{storage.markdown_label(source_path.name)}]({quote(rel_link)})"
    heading = f"# Extracted text from {source_path.name}" if is_en else f"# Текст из {source_path.name}"
    source_line = f"Source: {link_md}" if is_en else f"Источник: {link_md}"

    lines = [
        "---",
        f'source_attachment: {json.dumps(source_rel, ensure_ascii=False)}',
        f'source_sha256: "{source_sha256}"',
        f'extractor: {json.dumps(extractor, ensure_ascii=False)}',
        f'extracted_at: "{now}"',
        f"pages: {total_pages}",
        "---",
        "",
        heading,
        "",
        source_line,
        "",
    ]

    non_empty_pages = [p for p in pages if str(p.get("text") or "").strip()]
    if not non_empty_pages:
        lines.append("_No readable text was detected in this file._" if is_en else "_Читаемый текст в файле не обнаружен._")
    elif len(pages) == 1 and not pages[0].get("title"):
        lines.append(str(pages[0].get("text") or "").strip())
    else:
        for page in pages:
            page_num = page.get("page", 1)
            text = str(page.get("text") or "").strip()
            if not text:
                continue
            title = str(page.get("title") or "").strip()
            if title:
                page_head = f"## {title}"
            else:
                page_head = f"## Page {page_num}" if is_en else f"## Страница {page_num}"
            lines.extend([page_head, "", text, ""])

    if truncated:
        note = (
            f"_Only the first {len(pages)} of {total_pages} pages were extracted._"
            if is_en
            else f"_Извлечены только первые {len(pages)} из {total_pages} страниц._"
        )
        lines.extend(["", note])

    return "\n".join(lines).rstrip() + "\n"


def extract_inbox_text(
    root: Path,
    relative_path: str,
    *,
    force: bool = False,
    max_pages: int = DEFAULT_MAX_PAGES,
    language: str | None = None,
    extractor_fn: Extractor | None = None,
) -> dict[str, Any]:
    """Extract text from an Inbox/Originals/Attachments image, PDF, Office, or Keynote file into an indexed Markdown sidecar."""
    vault = Path(root).expanduser().resolve()
    if not vault.is_dir():
        raise FileNotFoundError(f"Хранилище не найдено: {vault}")
    if type(max_pages) is not int or not 1 <= max_pages <= MAX_PAGES_LIMIT:
        raise ValueError(f"Количество страниц должно быть от 1 до {MAX_PAGES_LIMIT}.")
    if language not in (None, "ru", "en"):
        raise ValueError("Choose English (en) or Russian (ru).")

    locale = language or storage.vault_language(vault)

    with storage.write_lock(vault):
        source_path, source_rel = _resolve_attachment(vault, relative_path)
        source_sha = _source_digest(source_path)
        existing = _find_existing_sidecar(vault, source_sha)
        if existing is not None and not force:
            return _reused(vault, existing, source_rel, source_sha)
        before = existing.read_bytes() if existing is not None else None

    runner = extractor_fn or run_extractor
    try:
        extracted = runner(source_path, max_pages=max_pages)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Text extraction timed out." if locale == "en" else
                         "Истекло время извлечения текста.") from exc
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ParseError, zlib.error, KeyError, EOFError, RuntimeError) as exc:
        raise ValueError("The document is damaged or unsupported." if locale == "en" else
                         "Документ повреждён или его формат не поддерживается.") from exc

    with storage.write_lock(vault):
        current, _ = _resolve_attachment(vault, source_rel)
        if _source_digest(current) != source_sha:
            raise storage.ConflictError("Файл изменился. Перечитайте его.")
        published = _find_existing_sidecar(vault, source_sha)
        if existing is None and published is not None and not force:
            return _reused(vault, published, source_rel, source_sha)
        if published != existing:
            raise storage.ConflictError("Файл изменился. Перечитайте его.")
        target = existing or _sidecar_path(vault, source_rel, source_sha)
        if before is not None and target.read_bytes() != before:
            raise storage.ConflictError("Файл изменился. Перечитайте его.")
        rendered = _render_sidecar(source_rel, source_path, target, source_sha, extracted, locale)
        target.parent.mkdir(parents=True, exist_ok=True)
        storage.replace_bytes(target, before, rendered.encode("utf-8"))
        all_text = "\n".join(str(p.get("text") or "").strip() for p in (extracted.get("pages") or []) if str(p.get("text") or "").strip())
        return {
            "path": target.relative_to(vault).as_posix(),
            "sourcePath": source_rel,
            "sourceSha256": source_sha,
            "extractor": str(extracted.get("extractor") or "macos-vision"),
            "pages": int(extracted.get("totalPages") or len(extracted.get("pages") or []) or 1),
            "truncated": bool(extracted.get("truncated")),
            "reused": False,
            "empty": not bool(all_text),
            "characters": len(all_text),
            "lines": len(rendered.splitlines()),
        }

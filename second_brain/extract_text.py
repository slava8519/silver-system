"""Local macOS Vision OCR and PDF text extraction into searchable Inbox Markdown sidecars."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import quote

from . import capture, storage


IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".heic", ".heif", ".tif", ".tiff", ".bmp", ".gif"})
PDF_EXTENSIONS = frozenset({".pdf"})
SUPPORTED_EXTENSIONS = IMAGE_EXTENSIONS | PDF_EXTENSIONS
DEFAULT_MAX_PAGES = 50
MAX_PAGES_LIMIT = 200
_OCR_SUFFIX = ".ocr.md"
_SOURCE_SHA_RE = re.compile(r'^source_sha256:\s*"?([0-9a-f]{64})"?\s*$', re.M)

_SWIFT_SOURCE = r"""
import Foundation
import CoreGraphics
import ImageIO
import PDFKit
import Vision

struct PageOut: Encodable {
    let page: Int
    let method: String
    let text: String
}

struct ExtractOut: Encodable {
    let extractor: String
    let totalPages: Int
    let truncated: Bool
    let pages: [PageOut]
}

func recognizeCGImage(_ cgImage: CGImage) throws -> String {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = true
    request.recognitionLanguages = ["ru-RU", "en-US"]
    let handler = VNImageRequestHandler(cgImage: cgImage, options: [:])
    try handler.perform([request])
    let observations = request.results ?? []
    let sorted = observations.sorted { a, b in
        let ay = a.boundingBox.origin.y
        let by = b.boundingBox.origin.y
        if abs(ay - by) > 0.015 {
            return ay > by
        }
        return a.boundingBox.origin.x < b.boundingBox.origin.x
    }
    var lines: [String] = []
    for obs in sorted {
        if let candidate = obs.topCandidates(1).first {
            let trimmed = candidate.string.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty {
                lines.append(trimmed)
            }
        }
    }
    return lines.joined(separator: "\n")
}

func renderPDFPage(_ page: PDFPage) -> CGImage? {
    let bounds = page.bounds(for: .mediaBox)
    guard bounds.width > 0, bounds.height > 0 else { return nil }
    let maxDim: CGFloat = 2200.0
    let scale = min(2.0, maxDim / max(bounds.width, bounds.height))
    let width = max(1, Int((bounds.width * scale).rounded()))
    let height = max(1, Int((bounds.height * scale).rounded()))
    let colorSpace = CGColorSpaceCreateDeviceRGB()
    guard let ctx = CGContext(
        data: nil,
        width: width,
        height: height,
        bitsPerComponent: 8,
        bytesPerRow: 0,
        space: colorSpace,
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
    ) else {
        return nil
    }
    ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: width, height: height))
    ctx.scaleBy(x: scale, y: scale)
    ctx.translateBy(x: -bounds.origin.x, y: -bounds.origin.y)
    page.draw(with: .mediaBox, to: ctx)
    return ctx.makeImage()
}

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(2)
}

guard CommandLine.arguments.count >= 2 else {
    fail("Usage: macos-ocr <path> [max_pages]")
}

let filePath = CommandLine.arguments[1]
let maxPages = CommandLine.arguments.count >= 3 ? max(1, min(200, Int(CommandLine.arguments[2]) ?? 50)) : 50
let url = URL(fileURLWithPath: filePath)
let ext = url.pathExtension.lowercased()

do {
    var pages: [PageOut] = []
    var totalPages = 1
    var truncated = false
    var usedPdfKit = false
    var usedVision = false

    if ext == "pdf" {
        guard let doc = PDFDocument(url: url) else {
            fail("Failed to open PDF document.")
        }
        totalPages = doc.pageCount
        let limit = min(totalPages, maxPages)
        truncated = totalPages > limit
        for idx in 0..<limit {
            guard let page = doc.page(at: idx) else { continue }
            let nativeText = (page.string ?? "")
                .replacingOccurrences(of: "\r\n", with: "\n")
                .replacingOccurrences(of: "\r", with: "\n")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if nativeText.count >= 12 {
                usedPdfKit = true
                pages.append(PageOut(page: idx + 1, method: "pdfkit", text: nativeText))
            } else if let cg = renderPDFPage(page) {
                usedVision = true
                let ocr = try recognizeCGImage(cg)
                pages.append(PageOut(page: idx + 1, method: "vision", text: ocr))
            } else {
                pages.append(PageOut(page: idx + 1, method: "pdfkit", text: nativeText))
            }
        }
    } else {
        guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),
              let cg = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
            fail("Failed to decode image file.")
        }
        usedVision = true
        let text = try recognizeCGImage(cg)
        pages.append(PageOut(page: 1, method: "vision", text: text))
    }

    let extractor: String
    if usedPdfKit && usedVision {
        extractor = "macos-pdfkit+vision"
    } else if usedPdfKit {
        extractor = "macos-pdfkit"
    } else {
        extractor = "macos-vision"
    }

    let out = ExtractOut(extractor: extractor, totalPages: totalPages, truncated: truncated, pages: pages)
    let encoded = try JSONEncoder().encode(out)
    FileHandle.standardOutput.write(encoded)
} catch {
    fail("OCR extraction failed: \(error.localizedDescription)")
}
"""


def is_extractable(path: str | Path) -> bool:
    return Path(path).suffix.lower() in SUPPORTED_EXTENSIONS


def _cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME")
    candidates = [
        (Path(base) / "second-brain") if base else (Path.home() / ".cache" / "second-brain"),
        Path(tempfile.gettempdir()) / "second-brain-cache",
    ]
    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            if os.access(candidate, os.W_OK | os.X_OK):
                return candidate
        except OSError:
            continue
    raise OSError("Нет доступного каталога кеша для локального OCR-помощника.")


def _ensure_macos_helper() -> Path:
    if sys.platform != "darwin":
        raise ValueError("Локальное распознавание Vision/PDFKit доступно только на macOS.")
    swiftc = shutil.which("swiftc") or ("/usr/bin/swiftc" if Path("/usr/bin/swiftc").is_file() else None)
    if not swiftc:
        raise ValueError("Не найден компилятор swiftc (Xcode Command Line Tools) для локального OCR.")
    digest = hashlib.sha256(_SWIFT_SOURCE.encode("utf-8")).hexdigest()[:12]
    cache = _cache_dir()
    binary = cache / f"macos-ocr-{digest}"
    if binary.is_file() and os.access(binary, os.X_OK):
        return binary
    with tempfile.TemporaryDirectory(dir=cache, prefix=".ocr-build-") as tmp:
        src = Path(tmp) / "ocr.swift"
        out = Path(tmp) / "macos-ocr"
        src.write_text(_SWIFT_SOURCE, encoding="utf-8")
        proc = subprocess.run(
            [swiftc, "-O", str(src), "-o", str(out)],
            capture_output=True,
            text=True,
            timeout=90,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip().splitlines()[:3]
            raise ValueError("Не удалось собрать локальный macOS OCR-помощник: " + " ".join(detail))
        os.chmod(out, 0o755)
        try:
            os.replace(out, binary)
        except OSError:
            if not binary.is_file():
                raise
    return binary


def run_macos_extractor(file_path: Path, *, max_pages: int = DEFAULT_MAX_PAGES) -> dict:
    """Run local Apple Vision / PDFKit text extraction without leaving the machine."""
    binary = _ensure_macos_helper()
    proc = subprocess.run(
        [str(binary), str(file_path), str(max_pages)],
        capture_output=True,
        text=True,
        timeout=90,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip() or f"exit {proc.returncode}"
        raise ValueError(f"Не удалось извлечь текст из файла: {detail}")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError("Локальный OCR вернул некорректный ответ.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("pages"), list):
        raise ValueError("Локальный OCR вернул неполный результат.")
    return data


def _resolve_attachment(root: Path, relative_path: str) -> tuple[Path, str]:
    if not isinstance(relative_path, str) or not relative_path.strip() or "\\" in relative_path:
        raise ValueError("Укажите относительный путь к изображению или PDF в Inbox/ или Sources/Originals/.")
    rel = Path(relative_path)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts or any(part.startswith(".") for part in rel.parts):
        raise ValueError("Укажите безопасный относительный путь внутри хранилища.")
    allowed_root = rel.parts[0] == "Inbox" or rel.parts[:2] == ("Sources", "Originals")
    if not allowed_root:
        raise ValueError("Извлечение текста поддерживается только для файлов в Inbox/ и Sources/Originals/.")
    if rel.suffix.lower() not in SUPPORTED_EXTENSIONS:
        raise ValueError("Поддерживаются изображения (PNG, JPG, WEBP, HEIC, TIFF) и PDF.")
    target = storage._inside(root, rel)
    if not target.exists():
        raise FileNotFoundError(f"Файл не найден: {rel.as_posix()}")
    if not target.is_file():
        raise ValueError(f"Ожидался обычный файл: {rel.as_posix()}")
    if target.stat().st_size > capture.MAX_FILE_BYTES:
        raise ValueError("Файл превышает допустимый размер 32 МиБ.")
    return target, rel.as_posix()


def _find_existing_sidecar(root: Path, source_sha256: str) -> Path | None:
    inbox_dir = storage._inside(root, "Inbox")
    if not inbox_dir.is_dir():
        return None
    for current, dirs, files in os.walk(inbox_dir):
        current_path = Path(current)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (current_path / d).is_symlink())
        for name in sorted(files):
            if not name.endswith(_OCR_SUFFIX):
                continue
            candidate = current_path / name
            if candidate.is_symlink() or not candidate.is_file():
                continue
            try:
                head = candidate.read_bytes()[:1024].decode("utf-8", errors="ignore")
            except OSError:
                continue
            match = _SOURCE_SHA_RE.search(head)
            if match and match.group(1) == source_sha256:
                return candidate
    return None


def _sidecar_path(root: Path, source_rel: str, source_sha256: str) -> Path:
    rel = Path(source_rel)
    if rel.parts[0] == "Inbox":
        folder = storage._inside(root, rel.parent)
        stem = rel.stem
    else:
        folder = storage._inside(root, "Inbox")
        stem = f"{rel.stem[:16]}"
    candidate = folder / f"{stem}{_OCR_SUFFIX}"
    if not candidate.exists():
        return candidate
    return folder / f"{stem}-{source_sha256[:8]}{_OCR_SUFFIX}"


def _render_sidecar(source_rel: str, source_path: Path, sidecar_path: Path, source_sha256: str, extracted: dict, language: str) -> str:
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
    elif len(pages) == 1:
        lines.append(str(pages[0].get("text") or "").strip())
    else:
        for page in pages:
            page_num = page.get("page", 1)
            text = str(page.get("text") or "").strip()
            if not text:
                continue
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
    extractor_fn=None,
) -> dict:
    """Extract text from an Inbox/Originals image or PDF into an indexed Markdown sidecar in Inbox/."""
    vault = Path(root).expanduser().resolve()
    if not vault.is_dir():
        raise FileNotFoundError(f"Хранилище не найдено: {vault}")
    if type(max_pages) is not int or not 1 <= max_pages <= MAX_PAGES_LIMIT:
        raise ValueError(f"Количество страниц должно быть от 1 до {MAX_PAGES_LIMIT}.")
    if language not in (None, "ru", "en"):
        raise ValueError("Choose English (en) or Russian (ru).")

    source_path, source_rel = _resolve_attachment(vault, relative_path)
    source_bytes = source_path.read_bytes()
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    locale = language or storage.vault_language(vault)

    with storage._write_lock(vault):
        existing = _find_existing_sidecar(vault, source_sha)
        if existing is not None and not force:
            text = existing.read_text(encoding="utf-8")
            return {
                "path": existing.relative_to(vault).as_posix(),
                "sourcePath": source_rel,
                "sourceSha256": source_sha,
                "reused": True,
                "characters": len(text),
                "lines": len(text.splitlines()),
            }

    runner = extractor_fn or run_macos_extractor
    extracted = runner(source_path, max_pages=max_pages)

    with storage._write_lock(vault):
        target = existing if (existing is not None and force) else _sidecar_path(vault, source_rel, source_sha)
        before = target.read_bytes() if target.is_file() else None
        rendered = _render_sidecar(source_rel, source_path, target, source_sha, extracted, locale)
        target.parent.mkdir(parents=True, exist_ok=True)
        storage.replace_bytes(target, before, rendered.encode("utf-8"))
        # Also record arrival for the new Markdown sidecar so arrivals timeline stays consistent.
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

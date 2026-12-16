"""Local macOS Vision and PDFKit extraction via a cached Swift helper."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import cast

from .extract_common import DEFAULT_MAX_PAGES, Extraction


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


def _private(path: Path, *, executable: bool = False) -> bool:
    info = path.lstat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        return False
    if executable:
        return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and os.access(path, os.X_OK)
    return stat.S_ISDIR(info.st_mode) and os.access(path, os.W_OK | os.X_OK)


def _cache_dir() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    for parent in (base / "second-brain", Path(tempfile.gettempdir())):
        try:
            if not parent.is_absolute():
                continue
            parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # A private subdirectory may sit in a shared sticky temporary folder.
            info = parent.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid())
                    or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)):
                continue
            candidate = parent / f"second-brain-ocr-{os.getuid()}"
            candidate.mkdir(mode=0o700, exist_ok=True)
            if _private(candidate):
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
    try:
        if _private(binary, executable=True):
            return binary
    except FileNotFoundError:
        pass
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
        os.chmod(out, 0o700)
        try:
            os.replace(out, binary)
        except OSError:
            if not _private(binary, executable=True):
                raise
    if not _private(binary, executable=True):
        raise OSError("Небезопасный кеш OCR.")
    return binary


def run_macos_extractor(file_path: Path, *, max_pages: int = DEFAULT_MAX_PAGES) -> Extraction:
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
    return cast(Extraction, data)

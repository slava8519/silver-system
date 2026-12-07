"""Local text extraction (macOS Vision/PDFKit + zero-dependency Office/Keynote) into searchable Markdown sidecars."""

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
import xml.etree.ElementTree as ET
import zipfile

from . import capture
from ..core import storage

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".heic", ".heif", ".tif", ".tiff", ".bmp", ".gif"})
PDF_EXTENSIONS = frozenset({".pdf"})
OFFICE_EXTENSIONS = frozenset({".xlsx", ".docx", ".pptx"})
KEYNOTE_EXTENSIONS = frozenset({".key"})
SUPPORTED_EXTENSIONS = IMAGE_EXTENSIONS | PDF_EXTENSIONS | OFFICE_EXTENSIONS | KEYNOTE_EXTENSIONS
DEFAULT_MAX_PAGES = 50
MAX_PAGES_LIMIT = 200
_OCR_SUFFIX = ".ocr.md"
_EXTRACTED_SUFFIX = ".extracted.md"
_MAX_ZIP_MEMBER_BYTES = 16 * 1024 * 1024
_MAX_ZIP_TOTAL_BYTES = 48 * 1024 * 1024
_MAX_XLSX_ROWS_PER_SHEET = 2000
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


def _safe_zip_read(zf: zipfile.ZipFile, name: str, budget: list[int], max_member: int = _MAX_ZIP_MEMBER_BYTES) -> bytes:
    info = zf.getinfo(name)
    if info.file_size > max_member:
        raise ValueError(f"Внутренний файл архива слишком большой: {name}")
    if budget[0] + info.file_size > _MAX_ZIP_TOTAL_BYTES:
        raise ValueError("Суммарный распакованный объём архива превышает допустимый предел.")
    with zf.open(info, "r") as stream:
        data = stream.read(max_member + 1)
    if len(data) > max_member:
        raise ValueError(f"Внутренний файл архива слишком большой: {name}")
    budget[0] += len(data)
    if budget[0] > _MAX_ZIP_TOTAL_BYTES:
        raise ValueError("Суммарный распакованный объём архива превышает допустимый предел.")
    return data


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _col_index(cell_ref: str) -> int:
    col = 0
    for ch in cell_ref:
        if "A" <= ch <= "Z":
            col = col * 26 + (ord(ch) - ord("A") + 1)
        elif "a" <= ch <= "z":
            col = col * 26 + (ord(ch) - ord("a") + 1)
        else:
            break
    return max(0, col - 1)


def _md_table(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    width = min(width, 40)
    cleaned = []
    for r in rows:
        cells = [
            " ".join(str(c).replace("|", "\\|").split())
            for c in r[:width]
        ]
        while len(cells) < width:
            cells.append("")
        if any(cells):
            cleaned.append(cells)
    if not cleaned:
        return ""
    header = cleaned[0]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    for row in cleaned[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _extract_xlsx(file_path: Path, *, max_pages: int = DEFAULT_MAX_PAGES) -> dict:
    """Zero-dependency pure-Python .xlsx extractor (shared strings + workbook sheet order)."""
    if not zipfile.is_zipfile(file_path):
        raise ValueError("Файл XLSX не является корректным ZIP-архивом.")
    budget = [0]
    with zipfile.ZipFile(file_path, "r") as zf:
        names = set(zf.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root_ss = ET.fromstring(_safe_zip_read(zf, "xl/sharedStrings.xml", budget))
            for si in root_ss:
                if _local_tag(si.tag) != "si":
                    continue
                parts = [el.text for el in si.iter() if _local_tag(el.tag) == "t" and el.text]
                shared.append("".join(parts))

        rels: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            root_rels = ET.fromstring(_safe_zip_read(zf, "xl/_rels/workbook.xml.rels", budget))
            for rel in root_rels:
                if _local_tag(rel.tag) != "Relationship":
                    continue
                rid = rel.attrib.get("Id")
                target = rel.attrib.get("Target", "")
                if rid and target:
                    norm = target.lstrip("/")
                    if not norm.startswith("xl/"):
                        norm = "xl/" + norm
                    rels[rid] = norm

        sheets: list[tuple[str, str]] = []
        if "xl/workbook.xml" in names:
            root_wb = ET.fromstring(_safe_zip_read(zf, "xl/workbook.xml", budget))
            for el in root_wb.iter():
                if _local_tag(el.tag) != "sheet":
                    continue
                title = el.attrib.get("name") or f"Sheet {len(sheets) + 1}"
                rid = next((v for k, v in el.attrib.items() if _local_tag(k) == "id"), None)
                sheet_target = rels.get(rid or "")
                if sheet_target and sheet_target in names:
                    sheets.append((title, sheet_target))
        if not sheets:
            ws_files = sorted(
                (n for n in names if n.startswith("xl/worksheets/") and n.endswith(".xml")),
                key=lambda s: [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", s)],
            )
            sheets = [(Path(n).stem, n) for n in ws_files]

        total_pages = len(sheets)
        selected = sheets[:max_pages]
        pages = []
        for idx, (sheet_name, xml_path) in enumerate(selected, 1):
            ws_root = ET.fromstring(_safe_zip_read(zf, xml_path, budget))
            rows: list[list[str]] = []
            row_truncated = False
            for row_el in ws_root.iter():
                if _local_tag(row_el.tag) != "row":
                    continue
                if len(rows) >= _MAX_XLSX_ROWS_PER_SHEET:
                    row_truncated = True
                    break
                row_vals: dict[int, str] = {}
                max_c = -1
                seq_c = 0
                for cell in row_el:
                    if _local_tag(cell.tag) != "c":
                        continue
                    ref = cell.attrib.get("r")
                    c_idx = _col_index(ref) if ref else seq_c
                    seq_c = c_idx + 1
                    ctype = cell.attrib.get("t", "")
                    val = ""
                    if ctype == "inlineStr":
                        val = "".join(el.text for el in cell.iter() if _local_tag(el.tag) == "t" and el.text)
                    else:
                        v_el = next((ch for ch in cell if _local_tag(ch.tag) == "v"), None)
                        raw_v = v_el.text if (v_el is not None and v_el.text is not None) else ""
                        if ctype == "s" and raw_v.isdigit():
                            s_idx = int(raw_v)
                            val = shared[s_idx] if 0 <= s_idx < len(shared) else raw_v
                        elif ctype == "b":
                            val = "TRUE" if raw_v == "1" else "FALSE"
                        else:
                            val = raw_v
                    val = val.strip()
                    if val:
                        row_vals[c_idx] = val
                        if c_idx > max_c:
                            max_c = c_idx
                if max_c >= 0:
                    rows.append([row_vals.get(i, "") for i in range(min(max_c + 1, 40))])
            table_md = _md_table(rows)
            if row_truncated and table_md:
                table_md += f"\n\n_(Показаны первые {_MAX_XLSX_ROWS_PER_SHEET} строк листа.)_"
            pages.append({"page": idx, "title": sheet_name, "method": "xlsx", "text": table_md})
        return {
            "extractor": "python-xlsx",
            "totalPages": max(1, total_pages),
            "truncated": total_pages > len(selected),
            "pages": pages,
        }


def _extract_docx(file_path: Path, *, max_pages: int = DEFAULT_MAX_PAGES) -> dict:
    """Zero-dependency pure-Python .docx extractor (paragraphs, headings, and tables)."""
    if not zipfile.is_zipfile(file_path):
        raise ValueError("Файл DOCX не является корректным ZIP-архивом.")
    budget = [0]
    with zipfile.ZipFile(file_path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("В файле DOCX отсутствует word/document.xml.")
        root_doc = ET.fromstring(_safe_zip_read(zf, "word/document.xml", budget))

    def _para_text(p_el) -> str:
        parts = []
        for node in p_el.iter():
            tag = _local_tag(node.tag)
            if tag == "t" and node.text:
                parts.append(node.text)
            elif tag == "tab":
                parts.append("\t")
            elif tag in ("br", "cr"):
                parts.append("\n")
        return "".join(parts).strip()

    body = next((ch for ch in root_doc if _local_tag(ch.tag) == "body"), root_doc)
    blocks: list[str] = []
    for child in body:
        tag = _local_tag(child.tag)
        if tag == "p":
            txt = _para_text(child)
            if not txt:
                continue
            style = ""
            for ppr in child:
                if _local_tag(ppr.tag) == "pPr":
                    for st in ppr:
                        if _local_tag(st.tag) == "pStyle":
                            style = next((v for k, v in st.attrib.items() if _local_tag(k) == "val"), "")
            m = re.match(r"(?:Heading|Заголовок)\s*(\d)", style, re.I)
            if m:
                level = min(6, max(2, int(m.group(1)) + 1))
                blocks.append(f"{'#' * level} {txt}")
            else:
                blocks.append(txt)
        elif tag == "tbl":
            t_rows: list[list[str]] = []
            for tr in child:
                if _local_tag(tr.tag) != "tr":
                    continue
                row = []
                for tc in tr:
                    if _local_tag(tc.tag) != "tc":
                        continue
                    cell_parts = [_para_text(p) for p in tc if _local_tag(p.tag) == "p"]
                    row.append(" ".join(p for p in cell_parts if p))
                if any(row):
                    t_rows.append(row)
            tbl_md = _md_table(t_rows)
            if tbl_md:
                blocks.append(tbl_md)
    text = "\n\n".join(blocks).strip()
    return {
        "extractor": "python-docx",
        "totalPages": 1,
        "truncated": False,
        "pages": [{"page": 1, "method": "docx", "text": text}],
    }


def _extract_pptx(file_path: Path, *, max_pages: int = DEFAULT_MAX_PAGES) -> dict:
    """Zero-dependency pure-Python .pptx extractor (slides + speaker notes)."""
    if not zipfile.is_zipfile(file_path):
        raise ValueError("Файл PPTX не является корректным ZIP-архивом.")
    budget = [0]

    def _slide_text(xml_bytes: bytes) -> str:
        s_root = ET.fromstring(xml_bytes)
        lines: list[str] = []
        for elem in s_root.iter():
            tag = _local_tag(elem.tag)
            if tag == "tbl":
                t_rows = []
                for tr in elem:
                    if _local_tag(tr.tag) != "tr":
                        continue
                    row = []
                    for tc in tr:
                        if _local_tag(tc.tag) != "tc":
                            continue
                        row.append(" ".join(t.text.strip() for t in tc.iter() if _local_tag(t.tag) == "t" and t.text and t.text.strip()))
                    if any(row):
                        t_rows.append(row)
                md = _md_table(t_rows)
                if md:
                    lines.append(md)
        # Collect paragraphs outside tables (avoid duplicating table cells)
        table_paras = {id(p) for tbl in s_root.iter() if _local_tag(tbl.tag) == "tbl" for p in tbl.iter() if _local_tag(p.tag) == "p"}
        para_lines: list[str] = []
        for p in s_root.iter():
            if _local_tag(p.tag) != "p" or id(p) in table_paras:
                continue
            txt = "".join(t.text for t in p.iter() if _local_tag(t.tag) == "t" and t.text).strip()
            if txt:
                para_lines.append(txt)
        parts = para_lines + lines
        return "\n".join(parts).strip()

    with zipfile.ZipFile(file_path, "r") as zf:
        names = set(zf.namelist())
        slides = sorted(
            (n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
            key=lambda s: int(re.sub(r"\D+", "", Path(s).stem) or 0),
        )
        total_pages = len(slides)
        selected = slides[:max_pages]
        pages = []
        for idx, slide_xml in enumerate(selected, 1):
            slide_match = re.search(r"(\d+)", Path(slide_xml).stem); slide_num = slide_match.group(1) if slide_match else ""
            body = _slide_text(_safe_zip_read(zf, slide_xml, budget))
            notes_path = f"ppt/notesSlides/notesSlide{slide_num}.xml"
            if notes_path in names:
                notes_txt = _slide_text(_safe_zip_read(zf, notes_path, budget))
                # Drop lone slide-number footer in notes
                notes_lines = [ln for ln in notes_txt.splitlines() if ln.strip() and ln.strip() != slide_num]
                if notes_lines:
                    note_block = "\n".join(f"> {ln}" for ln in notes_lines)
                    body = f"{body}\n\n{note_block}".strip() if body else note_block
            pages.append({"page": idx, "title": f"Slide {idx}", "method": "pptx", "text": body})
        return {
            "extractor": "python-pptx",
            "totalPages": max(1, total_pages),
            "truncated": total_pages > len(selected),
            "pages": pages,
        }


def _snappy_decompress(block: bytes, max_out: int = 8 * 1024 * 1024) -> bytes:
    """Pure-Python Snappy raw block decompressor with output size cap."""
    pos = 0
    n = len(block)
    uncomp_len = 0
    shift = 0
    while pos < n:
        b = block[pos]
        pos += 1
        uncomp_len |= (b & 0x7F) << shift
        if not (b & 0x80):
            break
        shift += 7
        if shift > 35:
            raise ValueError("Некорректный заголовок Snappy.")
    if uncomp_len > max_out:
        raise ValueError("Распакованный блок IWA превышает допустимый размер.")
    out = bytearray()
    while pos < n:
        tag = block[pos]
        pos += 1
        kind = tag & 0x03
        if kind == 0:
            lit_len = tag >> 2
            if lit_len < 60:
                length = lit_len + 1
            else:
                extra = lit_len - 59
                if pos + extra > n:
                    raise ValueError("Обрезанный литерал Snappy.")
                length = int.from_bytes(block[pos : pos + extra], "little") + 1
                pos += extra
            if pos + length > n or len(out) + length > max_out:
                raise ValueError("Некорректная длина литерала Snappy.")
            out.extend(block[pos : pos + length])
            pos += length
        else:
            if kind == 1:
                length = ((tag >> 2) & 0x07) + 4
                if pos >= n:
                    raise ValueError("Обрезанное смещение Snappy.")
                offset = ((tag & 0xE0) << 3) | block[pos]
                pos += 1
            elif kind == 2:
                length = (tag >> 2) + 1
                if pos + 2 > n:
                    raise ValueError("Обрезанное смещение Snappy.")
                offset = int.from_bytes(block[pos : pos + 2], "little")
                pos += 2
            else:
                length = (tag >> 2) + 1
                if pos + 4 > n:
                    raise ValueError("Обрезанное смещение Snappy.")
                offset = int.from_bytes(block[pos : pos + 4], "little")
                pos += 4
            if offset == 0 or offset > len(out) or len(out) + length > max_out:
                raise ValueError("Некорректная ссылка копирования Snappy.")
            if offset >= length:
                start = len(out) - offset
                out.extend(out[start : start + length])
            else:
                for _ in range(length):
                    out.append(out[-offset])
    return bytes(out)


def _decompress_iwa(data: bytes) -> bytes:
    """Decompress Apple iWork .iwa stream (0x00 + 3-byte LE length Snappy frames)."""
    pos = 0
    n = len(data)
    out = bytearray()
    while pos + 4 <= n:
        frame_type = data[pos]
        frame_len = data[pos + 1] | (data[pos + 2] << 8) | (data[pos + 3] << 16)
        pos += 4
        if pos + frame_len > n:
            break
        chunk = data[pos : pos + frame_len]
        pos += frame_len
        if frame_type == 0x00:
            out.extend(_snappy_decompress(chunk))
        elif frame_type == 0x01:
            out.extend(chunk)
        if len(out) > _MAX_ZIP_MEMBER_BYTES:
            raise ValueError("Распакованный IWA-файл превышает допустимый размер.")
    return bytes(out)


_IWA_NOISE_RE = re.compile(
    r"^(?:"
    r"\$?[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}"
    r"|\$\d+"
    r"|(?:Transition|none|decimal|default|automatic|linear|easeIn|easeOut|easeInOut)"
    r"|(?:Заголовок|Подзаголовок|Объект|Таблица|Диаграмма|Текст)\s+\d+"
    r"|[A-Za-z][A-Za-z0-9._-]{0,40}(?:Style|Font|Regular|Bold|Italic|Medium|Light|SemiBold|Black|Condensed|Neue|Pro|Sans|Serif|Mono|Helvetica|Arial|Times|Courier|Calibri|Verdana|Georgia|Tahoma|PT|SF|Menlo|Monaco|Avenir|Futura|Gill|Impact|Trebuchet)[A-Za-z0-9._-]*"
    r"|(?:paragraph|character|list|table|shape|cell|chart|slide|master|theme|layout|title|body|caption|footnote|header|footer|bullet|number|default|normal|freeform|custom|placeholder|presentation|document)[A-Za-z0-9._ -]{0,40}"
    r"|[A-Za-z0-9_./:-]+\.(?:png|jpg|jpeg|pdf|svg|tiff|gif|mov|mp4|m4a|key|iwa|plist|xml|json)"
    r"|#[0-9a-fA-F]{3,8}"
    r"|[0-9a-fA-F]{16,}"
    r"|https?://schemas\.[^\s]+"
    r")$",
    re.I,
)


def _is_human_iwa_text(text: str) -> bool:
    s = text.strip()
    if len(s) < 2 or len(s) > 4000:
        return False
    if any(ord(c) < 32 and c not in ("\n", "\r", "\t") for c in s):
        return False
    if _IWA_NOISE_RE.match(s):
        return False
    if not any(c.isalnum() for c in s):
        return False
    # Reject internal camelCase/dotted identifiers with no spaces and only ASCII letters
    if " " not in s and "\n" not in s and s.isascii():
        if "." in s and not re.search(r"\d+\.\d+", s):
            return False
        if re.match(r"^[a-z]+[A-Z][A-Za-z0-9]*$", s):
            return False
        if re.match(r"^[a-z]+(?:-[a-z0-9]+){2,}$", s):
            return False
        if len(s) <= 3 and not any(c.isdigit() for c in s):
            return False
    return True


def _read_varint(buf: bytes, pos: int) -> tuple[int, int] | None:
    val = 0
    shift = 0
    n = len(buf)
    while pos < n and shift <= 63:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    return None


def _extract_protobuf_strings(buf: bytes, out: list[str], *, depth: int = 0) -> None:
    if depth > 6 or not buf:
        return
    pos = 0
    n = len(buf)
    while pos < n:
        rv = _read_varint(buf, pos)
        if rv is None:
            return
        tag, pos = rv
        wire = tag & 0x07
        field_num = tag >> 3
        if field_num == 0 or field_num > 100000:
            return
        if wire == 0:
            rv2 = _read_varint(buf, pos)
            if rv2 is None:
                return
            _, pos = rv2
        elif wire == 1:
            if pos + 8 > n:
                return
            pos += 8
        elif wire == 2:
            rv2 = _read_varint(buf, pos)
            if rv2 is None:
                return
            length, pos = rv2
            if length < 0 or pos + length > n:
                return
            payload = buf[pos : pos + length]
            pos += length
            # Try decoding as clean UTF-8 text first, else descend as nested protobuf
            decoded = None
            try:
                cand = payload.decode("utf-8")
                if not any(ord(c) < 32 and c not in ("\n", "\r", "\t") for c in cand):
                    decoded = cand
            except UnicodeDecodeError:
                pass
            if decoded is not None and _is_human_iwa_text(decoded):
                out.append(decoded)
            elif len(payload) >= 4:
                _extract_protobuf_strings(payload, out, depth=depth + 1)
        elif wire == 5:
            if pos + 4 > n:
                return
            pos += 4
        else:
            return


def _iwa_slide_strings(iwa_bytes: bytes) -> list[str]:
    raw = _decompress_iwa(iwa_bytes)
    pos = 0
    n = len(raw)
    found: list[str] = []
    # Parse framed [varint header_len][ArchiveInfo][payloads...]
    while pos < n:
        rv = _read_varint(raw, pos)
        if rv is None:
            break
        hdr_len, next_pos = rv
        if hdr_len <= 0 or next_pos + hdr_len > n:
            break
        hdr = raw[next_pos : next_pos + hdr_len]
        pos = next_pos + hdr_len
        # Extract message payload lengths from ArchiveInfo.message_infos (field 2 -> field 3 = length)
        msg_lengths: list[int] = []
        hpos = 0
        while hpos < len(hdr):
            hrv = _read_varint(hdr, hpos)
            if hrv is None:
                break
            htag, hpos = hrv
            hwire, hfield = htag & 0x07, htag >> 3
            if hwire == 0:
                hrv2 = _read_varint(hdr, hpos)
                if hrv2 is None:
                    break
                _, hpos = hrv2
            elif hwire == 1:
                hpos += 8
            elif hwire == 5:
                hpos += 4
            elif hwire == 2:
                hrv2 = _read_varint(hdr, hpos)
                if hrv2 is None:
                    break
                mlen, hpos = hrv2
                mbytes = hdr[hpos : hpos + mlen]
                hpos += mlen
                if hfield == 2:
                    # Parse MessageInfo to get field 3 (length)
                    mpos = 0
                    while mpos < len(mbytes):
                        mrv = _read_varint(mbytes, mpos)
                        if mrv is None:
                            break
                        mtag, mpos = mrv
                        mwire, mfield = mtag & 0x07, mtag >> 3
                        if mwire == 0:
                            mrv2 = _read_varint(mbytes, mpos)
                            if mrv2 is None:
                                break
                            mval, mpos = mrv2
                            if mfield == 3:
                                msg_lengths.append(mval)
                        elif mwire == 1:
                            mpos += 8
                        elif mwire == 5:
                            mpos += 4
                        elif mwire == 2:
                            mrv2 = _read_varint(mbytes, mpos)
                            if mrv2 is None:
                                break
                            sublen, mpos = mrv2
                            mpos += sublen
                        else:
                            break
            else:
                break
        for plen in msg_lengths:
            if pos + plen > n:
                pos = n
                break
            _extract_protobuf_strings(raw[pos : pos + plen], found)
            pos += plen
    # Deduplicate while preserving reading order and splitting multi-line strings cleanly
    seen = set()
    lines = []
    for chunk in found:
        for ln in chunk.replace("\r\n", "\n").replace("\r", "\n").splitlines():
            clean = " ".join(ln.split())
            if clean and _is_human_iwa_text(clean) and clean not in seen:
                seen.add(clean)
                lines.append(clean)
    return lines


def _extract_keynote(file_path: Path, *, max_pages: int = DEFAULT_MAX_PAGES) -> dict:
    """Zero-dependency Apple Keynote (.key) extractor supporting ZIP archives and macOS bundles."""
    slide_blobs: list[tuple[str, bytes]] = []
    preview_pdf: bytes | None = None
    budget = [0]

    def _slide_sort_key(name: str):
        base = Path(name).name
        if base == "Slide.iwa":
            return (0, 0, base)
        nums = [int(p) for p in re.findall(r"\d+", base)]
        return (1, nums[0] if nums else 0, base)

    if file_path.is_dir():
        idx_dir = file_path / "Index"
        if idx_dir.is_dir():
            for child in sorted(idx_dir.iterdir(), key=lambda p: _slide_sort_key(p.name)):
                if child.is_symlink() or not child.is_file():
                    continue
                if re.fullmatch(r"Slide(?:-[^/]+)?\.iwa", child.name):
                    data = child.read_bytes()
                    budget[0] += len(data)
                    if budget[0] > _MAX_ZIP_TOTAL_BYTES:
                        raise ValueError("Объём презентации Keynote превышает допустимый предел.")
                    slide_blobs.append((child.name, data))
        for cand in (file_path / "QuickLook" / "Preview.pdf", file_path / "preview.pdf"):
            if cand.is_file() and not cand.is_symlink():
                preview_pdf = cand.read_bytes()
                break
    elif zipfile.is_zipfile(file_path):
        with zipfile.ZipFile(file_path, "r") as zf:
            names = zf.namelist()
            slide_names = sorted(
                (n for n in names if re.fullmatch(r"(?:.*/)?Index/Slide(?:-[^/]+)?\.iwa", n)),
                key=_slide_sort_key,
            )
            for name in slide_names:
                slide_blobs.append((Path(name).name, _safe_zip_read(zf, name, budget)))
            if not slide_blobs:
                for pdf_cand in ("QuickLook/Preview.pdf", "preview.pdf"):
                    if pdf_cand in names:
                        preview_pdf = _safe_zip_read(zf, pdf_cand, budget)
                        break
    else:
        raise ValueError("Файл Keynote (.key) должен быть ZIP-архивом или пакетом презентации.")

    if slide_blobs:
        total_pages = len(slide_blobs)
        selected = slide_blobs[:max_pages]
        pages = []
        for idx, (_, blob) in enumerate(selected, 1):
            lines = _iwa_slide_strings(blob)
            pages.append({"page": idx, "title": f"Slide {idx}", "method": "keynote-iwa", "text": "\n".join(lines)})
        return {
            "extractor": "python-keynote",
            "totalPages": max(1, total_pages),
            "truncated": total_pages > len(selected),
            "pages": pages,
        }
    if preview_pdf is not None and sys.platform == "darwin":
        with tempfile.TemporaryDirectory(prefix="second-brain-key-") as tmp:
            tmp_pdf = Path(tmp) / "preview.pdf"
            tmp_pdf.write_bytes(preview_pdf)
            res = run_macos_extractor(tmp_pdf, max_pages=max_pages)
            res["extractor"] = "keynote-preview-" + str(res.get("extractor") or "pdf")
            return res
    return {
        "extractor": "python-keynote",
        "totalPages": 1,
        "truncated": False,
        "pages": [{"page": 1, "method": "keynote-iwa", "text": ""}],
    }


def run_extractor(file_path: Path, *, max_pages: int = DEFAULT_MAX_PAGES) -> dict:
    """Dispatch text extraction to pure-Python Office/Keynote extractors or macOS Vision/PDFKit."""
    suffix = file_path.suffix.lower()
    if suffix == ".xlsx":
        return _extract_xlsx(file_path, max_pages=max_pages)
    if suffix == ".docx":
        return _extract_docx(file_path, max_pages=max_pages)
    if suffix == ".pptx":
        return _extract_pptx(file_path, max_pages=max_pages)
    if suffix == ".key":
        return _extract_keynote(file_path, max_pages=max_pages)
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
        folder = storage.inside_vault(root, rel.parent)
        stem = rel.stem
        candidate = folder / f"{stem}{_OCR_SUFFIX}"
        if not candidate.exists():
            return candidate
        return folder / f"{stem}-{source_sha256[:8]}{_OCR_SUFFIX}"
    folder = storage.inside_vault(root, Path("Sources") / "Extracted")
    safe_stem = re.sub(r"[^\w.\- ]+", "_", rel.stem, flags=re.UNICODE).strip(" ._")[:60] or source_sha256[:12]
    return folder / f"{safe_stem}-{source_sha256[:8]}{_EXTRACTED_SUFFIX}"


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
    extractor_fn=None,
) -> dict:
    """Extract text from an Inbox/Originals/Attachments image, PDF, Office, or Keynote file into an indexed Markdown sidecar."""
    vault = Path(root).expanduser().resolve()
    if not vault.is_dir():
        raise FileNotFoundError(f"Хранилище не найдено: {vault}")
    if type(max_pages) is not int or not 1 <= max_pages <= MAX_PAGES_LIMIT:
        raise ValueError(f"Количество страниц должно быть от 1 до {MAX_PAGES_LIMIT}.")
    if language not in (None, "ru", "en"):
        raise ValueError("Choose English (en) or Russian (ru).")

    source_path, source_rel = _resolve_attachment(vault, relative_path)
    source_sha = _source_digest(source_path)
    locale = language or storage.vault_language(vault)

    with storage.write_lock(vault):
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

    runner = extractor_fn or run_extractor
    extracted = runner(source_path, max_pages=max_pages)

    with storage.write_lock(vault):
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

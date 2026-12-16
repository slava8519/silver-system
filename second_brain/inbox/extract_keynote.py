"""Read text from Keynote IWA objects, with optional local PDF preview extraction."""

from __future__ import annotations

from pathlib import Path
import re
import sys
import tempfile
import zipfile

from .extract_common import (
    DEFAULT_MAX_PAGES, MAX_ZIP_MEMBER_BYTES, MAX_ZIP_TOTAL_BYTES,
    ExtractedPage, Extraction, Extractor, safe_zip_read,
)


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
        if len(out) > MAX_ZIP_MEMBER_BYTES:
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


def extract_keynote(file_path: Path, *, preview: Extractor, max_pages: int = DEFAULT_MAX_PAGES) -> Extraction:
    """Zero-dependency Apple Keynote (.key) extractor supporting ZIP archives and macOS bundles."""
    slide_blobs: list[tuple[str, bytes]] = []
    preview_pdf: bytes | None = None
    budget = [0]

    def _slide_sort_key(name: str) -> tuple[int, int, str]:
        base = Path(name).name
        if base == "Slide.iwa":
            return (0, 0, base)
        nums = [int(p) for p in re.findall(r"\d+", base)]
        return (1, nums[0] if nums else 0, base)

    if file_path.is_dir():
        idx_dir = file_path / "Index"
        if idx_dir.is_symlink() or (file_path / "QuickLook").is_symlink():
            raise ValueError("Каталоги внутри пакета Keynote не должны быть символическими ссылками.")
        if idx_dir.is_dir():
            for child in sorted(idx_dir.iterdir(), key=lambda p: _slide_sort_key(p.name)):
                if child.is_symlink() or not child.is_file():
                    continue
                if re.fullmatch(r"Slide(?:-[^/]+)?\.iwa", child.name):
                    data = child.read_bytes()
                    budget[0] += len(data)
                    if budget[0] > MAX_ZIP_TOTAL_BYTES:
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
                slide_blobs.append((Path(name).name, safe_zip_read(zf, name, budget)))
            if not slide_blobs:
                for pdf_cand in ("QuickLook/Preview.pdf", "preview.pdf"):
                    if pdf_cand in names:
                        preview_pdf = safe_zip_read(zf, pdf_cand, budget)
                        break
    else:
        raise ValueError("Файл Keynote (.key) должен быть ZIP-архивом или пакетом презентации.")

    if slide_blobs:
        total_pages = len(slide_blobs)
        selected = slide_blobs[:max_pages]
        pages: list[ExtractedPage] = []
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
            res = preview(tmp_pdf, max_pages=max_pages)
            res["extractor"] = "keynote-preview-" + str(res.get("extractor") or "pdf")
            return res
    return {
        "extractor": "python-keynote",
        "totalPages": 1,
        "truncated": False,
        "pages": [{"page": 1, "method": "keynote-iwa", "text": ""}],
    }

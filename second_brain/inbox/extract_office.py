"""Zero-dependency text readers for OOXML workbooks, documents and presentations."""

from __future__ import annotations

from pathlib import Path
import re
import xml.etree.ElementTree as ET
import zipfile

from .extract_common import DEFAULT_MAX_PAGES, ExtractedPage, Extraction, safe_zip_read


_MAX_XLSX_ROWS_PER_SHEET = 2000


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


def extract_xlsx(file_path: Path, *, max_pages: int = DEFAULT_MAX_PAGES) -> Extraction:
    """Zero-dependency pure-Python .xlsx extractor (shared strings + workbook sheet order)."""
    if not zipfile.is_zipfile(file_path):
        raise ValueError("Файл XLSX не является корректным ZIP-архивом.")
    budget = [0]
    with zipfile.ZipFile(file_path, "r") as zf:
        names = set(zf.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root_ss = ET.fromstring(safe_zip_read(zf, "xl/sharedStrings.xml", budget))
            for si in root_ss:
                if _local_tag(si.tag) != "si":
                    continue
                parts = [el.text for el in si.iter() if _local_tag(el.tag) == "t" and el.text]
                shared.append("".join(parts))

        rels: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            root_rels = ET.fromstring(safe_zip_read(zf, "xl/_rels/workbook.xml.rels", budget))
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
            root_wb = ET.fromstring(safe_zip_read(zf, "xl/workbook.xml", budget))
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
        pages: list[ExtractedPage] = []
        for idx, (sheet_name, xml_path) in enumerate(selected, 1):
            ws_root = ET.fromstring(safe_zip_read(zf, xml_path, budget))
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


def extract_docx(file_path: Path, *, max_pages: int = DEFAULT_MAX_PAGES) -> Extraction:
    """Zero-dependency pure-Python .docx extractor (paragraphs, headings, and tables)."""
    if not zipfile.is_zipfile(file_path):
        raise ValueError("Файл DOCX не является корректным ZIP-архивом.")
    budget = [0]
    with zipfile.ZipFile(file_path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("В файле DOCX отсутствует word/document.xml.")
        root_doc = ET.fromstring(safe_zip_read(zf, "word/document.xml", budget))

    def _para_text(p_el: ET.Element) -> str:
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


def extract_pptx(file_path: Path, *, max_pages: int = DEFAULT_MAX_PAGES) -> Extraction:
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
        pages: list[ExtractedPage] = []
        for idx, slide_xml in enumerate(selected, 1):
            slide_match = re.search(r"(\d+)", Path(slide_xml).stem); slide_num = slide_match.group(1) if slide_match else ""
            body = _slide_text(safe_zip_read(zf, slide_xml, budget))
            notes_path = f"ppt/notesSlides/notesSlide{slide_num}.xml"
            if notes_path in names:
                notes_txt = _slide_text(safe_zip_read(zf, notes_path, budget))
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

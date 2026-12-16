import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

from second_brain import mcp_server
from second_brain.interfaces.web import webserver
from second_brain.core import storage
from second_brain.vault import api as vault_check
from second_brain.inbox import extract_text
from second_brain.search import api as search


class ExtractTextTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve() / "Vault"
        storage.initialize(self.root, language="ru")

    def test_extract_sidecar_idempotency_multipage_force_and_security(self):
        img = self.root / "Inbox" / "shot.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\nfake-image-payload")

        def fake_extractor(path, *, max_pages=50):
            return {
                "extractor": "macos-vision",
                "totalPages": 1,
                "truncated": False,
                "pages": [{"page": 1, "method": "vision", "text": "Согласовали перенос на 2026-12-20.\nОтветственный: Иван."}],
            }

        res = extract_text.extract_inbox_text(self.root, "Inbox/shot.png", extractor_fn=fake_extractor)
        self.assertEqual(res["path"], "Inbox/shot.ocr.md")
        self.assertFalse(res["reused"])
        self.assertEqual(res["pages"], 1)
        sidecar = (self.root / res["path"]).read_text(encoding="utf-8")
        self.assertIn('source_attachment: "Inbox/shot.png"', sidecar)
        self.assertIn("[shot.png](shot.png)", sidecar)
        self.assertIn("Согласовали перенос на 2026-12-20.", sidecar)

        # Immediately searchable via unified FTS5 search
        hits = search.unified_search(self.root, "перенос 2026-12-20", scopes=["inbox"])
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["path"], "Inbox/shot.ocr.md")

        # Repeat without force reuses existing sidecar without calling extractor again
        def should_not_run(*args, **kwargs):
            raise AssertionError("Extractor should not be called on reuse")

        reused = extract_text.extract_inbox_text(self.root, "Inbox/shot.png", extractor_fn=should_not_run)
        self.assertTrue(reused["reused"])
        self.assertEqual(reused["path"], "Inbox/shot.ocr.md")

        # Force overwrites with fresh extraction (multi-page PDF example)
        pdf = self.root / "Inbox" / "report.pdf"
        pdf.write_bytes(b"%PDF-1.4 mock pdf")

        def fake_pdf(path, *, max_pages=50):
            return {
                "extractor": "macos-pdfkit+vision",
                "totalPages": 3,
                "truncated": True,
                "pages": [
                    {"page": 1, "method": "pdfkit", "text": "Первая страница договора"},
                    {"page": 2, "method": "vision", "text": "Скан приложения №2"},
                ],
            }

        pdf_res = extract_text.extract_inbox_text(self.root, "Inbox/report.pdf", language="en", extractor_fn=fake_pdf)
        self.assertTrue(pdf_res["truncated"])
        pdf_md = (self.root / pdf_res["path"]).read_text(encoding="utf-8")
        self.assertIn("## Page 1", pdf_md)
        self.assertIn("## Page 2", pdf_md)
        self.assertIn("Only the first 2 of 3 pages", pdf_md)

        # Security and extension rejections
        outside = self.root.parent / "outside.png"
        outside.write_bytes(b"\x89PNG\r\n\x1a\n")
        (self.root / "Inbox" / "link.png").symlink_to(outside)
        (self.root / "Notes" / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (self.root / "Inbox" / "plain.txt").write_text("hi", encoding="utf-8")
        for bad in ("../outside.png", "Inbox/link.png", "Notes/pic.png", "Inbox/plain.txt", "Inbox\\shot.png"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                extract_text.extract_inbox_text(self.root, bad, extractor_fn=fake_extractor)

    def test_cli_mcp_and_http_ocr_and_quick_capture(self):
        fake_result = {
            "extractor": "macos-vision",
            "totalPages": 1,
            "truncated": False,
            "pages": [{"page": 1, "method": "vision", "text": "Срочная задача по релизу"}],
        }
        src_img = self.root.parent / "capture-shot.png"
        scope = patch.dict(os.environ, SECOND_BRAIN_IMPORT_DIR=str(self.root.parent))
        scope.start()
        self.addCleanup(scope.stop)
        src_img.write_bytes(b"\x89PNG\r\n\x1a\nsample-shot")

        # 1. MCP capture_file(ocr=True) and extract_text
        with patch.object(extract_text, "run_macos_extractor", return_value=fake_result):
            srv = mcp_server.SecondBrainMCPServer(self.root, lang="ru")
            try:
                cap = srv.call_tool("inbox_manage", {"action": "capture_file", "file_path": str(src_img), "ocr": True})
                self.assertFalse(cap["isError"], cap)
                payload = cap["structuredContent"]
                self.assertIn("extracted", payload)
                self.assertTrue((self.root / payload["extracted"]["path"]).is_file())

                again = srv.call_tool("inbox_manage", {"action": "extract_text", "path": payload["path"]})
                self.assertFalse(again["isError"], again)
                self.assertTrue(again["structuredContent"]["reused"])
            finally:
                srv.close()

            # 2. HTTP POST /api/inbox/ocr
            httpd = webserver.server(self.root, port=0, mode="work")
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=10)
                body = json.dumps({"path": payload["path"], "force": True}).encode("utf-8")
                conn.request("POST", "/api/inbox/ocr", body=body, headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{httpd.server_port}",
                                                                           "X-Brain-Vault": httpd.vault_binding})
                res = conn.getresponse()
                data = json.loads(res.read().decode("utf-8"))
                conn.close()
                self.assertEqual(res.status, 200, data)
                self.assertFalse(data["reused"])
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(5)

        # 3. CLI quick-capture (--text and --stdin)
        repo = Path(__file__).resolve().parents[1]
        cli_text = subprocess.run(
            [sys.executable, "-m", "second_brain", "--vault", str(self.root), "quick-capture",
             "--text", "Купить фильтр", "--title", "Дом"],
            cwd=repo, capture_output=True, text=True, check=True,
        )
        saved_text = json.loads(cli_text.stdout)
        self.assertTrue((self.root / saved_text["path"]).is_file())
        self.assertIn("Купить фильтр", (self.root / saved_text["path"]).read_text(encoding="utf-8"))

        cli_stdin = subprocess.run(
            [sys.executable, "-m", "second_brain", "--vault", str(self.root), "quick-capture", "--stdin", "--title", "Буфер"],
            input="Строка из буфера обмена\n", cwd=repo, capture_output=True, text=True, check=True,
        )
        saved_stdin = json.loads(cli_stdin.stdout)
        self.assertIn("Строка из буфера обмена", (self.root / saved_stdin["path"]).read_text(encoding="utf-8"))

    @unittest.skipUnless(sys.platform == "darwin" and bool(shutil.which("swift")), "Requires macOS with Swift/Vision/PDFKit")
    def test_live_macos_vision_and_pdfkit_end_to_end(self):
        gen_swift = Path(self._tmp.name) / "make_samples.swift"
        gen_swift.write_text(
            """
import AppKit
import PDFKit
let outDir = CommandLine.arguments[1]
let attrs: [NSAttributedString.Key: Any] = [
    .font: NSFont.systemFont(ofSize: 36),
    .foregroundColor: NSColor.black
]
let size = NSSize(width: 900, height: 260)
let img = NSImage(size: size)
img.lockFocus()
NSColor.white.setFill()
NSRect(origin: .zero, size: size).fill()
("Проект Орбита\\nBudget 250000 approved" as NSString).draw(in: NSRect(x: 40, y: 40, width: 820, height: 180), withAttributes: attrs)
img.unlockFocus()
if let tiff = img.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff), let png = rep.representation(using: .png, properties: [:]) {
    try png.write(to: URL(fileURLWithPath: outDir + "/orbit.png"))
}
let pdfData = NSMutableData()
var mediaBox = CGRect(x: 0, y: 0, width: 612, height: 792)
if let consumer = CGDataConsumer(data: pdfData as CFMutableData), let ctx = CGContext(consumer: consumer, mediaBox: &mediaBox, nil) {
    ctx.beginPDFPage(nil)
    let gctx = NSGraphicsContext(cgContext: ctx, flipped: false)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = gctx
    ("Quarterly Architecture Review 2026\\nZero external dependencies." as NSString).draw(in: NSRect(x: 60, y: 600, width: 480, height: 120), withAttributes: attrs)
    NSGraphicsContext.restoreGraphicsState()
    ctx.endPDFPage()
    ctx.closePDF()
    try (pdfData as Data).write(to: URL(fileURLWithPath: outDir + "/review.pdf"))
}
""",
            encoding="utf-8",
        )
        subprocess.run(["swift", str(gen_swift), str(self.root / "Inbox")], check=True, capture_output=True, text=True)

        png_res = extract_text.extract_inbox_text(self.root, "Inbox/orbit.png")
        self.assertEqual(png_res["extractor"], "macos-vision")
        png_md = (self.root / png_res["path"]).read_text(encoding="utf-8")
        self.assertIn("250000", png_md)
        self.assertTrue(search.unified_search(self.root, "250000", scopes=["inbox"]))

        pdf_res = extract_text.extract_inbox_text(self.root, "Inbox/review.pdf")
        self.assertEqual(pdf_res["extractor"], "macos-pdfkit")
        pdf_md = (self.root / pdf_res["path"]).read_text(encoding="utf-8")
        self.assertIn("Quarterly Architecture", pdf_md)
        self.assertIn("Zero external dependencies", pdf_md)
        self.assertTrue(search.unified_search(self.root, "Quarterly Architecture", scopes=["inbox"]))

    @staticmethod
    def _encode_varint(val: int) -> bytes:
        out = bytearray()
        while True:
            b = val & 0x7F
            val >>= 7
            if val:
                out.append(b | 0x80)
            else:
                out.append(b)
                return bytes(out)

    @classmethod
    def _snappy_literal_block(cls, raw: bytes) -> bytes:
        # Valid Snappy raw block consisting of uncompressed length + literal chunks (<= 60 bytes each).
        out = bytearray(cls._encode_varint(len(raw)))
        pos = 0
        while pos < len(raw):
            chunk = raw[pos : pos + 60]
            out.append((len(chunk) - 1) << 2)
            out.extend(chunk)
            pos += len(chunk)
        return bytes(out)

    @classmethod
    def _make_iwa_slide(cls, texts: list[str]) -> bytes:
        # Build minimal ArchiveInfo + Protobuf payload containing field 3 UTF-8 strings.
        payload = bytearray()
        for t in texts:
            tb = t.encode("utf-8")
            payload.extend(cls._encode_varint((3 << 3) | 2))
            payload.extend(cls._encode_varint(len(tb)))
            payload.extend(tb)
        msg_info = cls._encode_varint((3 << 3) | 0) + cls._encode_varint(len(payload))
        archive_info = cls._encode_varint((2 << 3) | 2) + cls._encode_varint(len(msg_info)) + msg_info
        raw_stream = cls._encode_varint(len(archive_info)) + archive_info + bytes(payload)
        snappy_block = cls._snappy_literal_block(raw_stream)
        blen = len(snappy_block)
        header = bytes([0x00, blen & 0xFF, (blen >> 8) & 0xFF, (blen >> 16) & 0xFF])
        return header + snappy_block

    def test_office_and_keynote_extractors_sources_extracted_and_fts5_search(self):
        att_dir = self.root / "Sources" / "Attachments" / "Perf"
        att_dir.mkdir(parents=True, exist_ok=True)

        # 1. Synthetic XLSX in Sources/Attachments/ -> Sources/Extracted/*.extracted.md
        xlsx_path = att_dir / "budget.xlsx"
        with zipfile.ZipFile(xlsx_path, "w") as zf:
            zf.writestr(
                "xl/sharedStrings.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<si><t>Направление</t></si><si><t>Бюджет</t></si>'
                '<si><t>Парфюмерия Кедр</t></si><si><t>420000</t></si>'
                '</sst>',
            )
            zf.writestr(
                "xl/workbook.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<sheets><sheet name="Сводка Q4" sheetId="1" r:id="rId1"/></sheets></workbook>',
            )
            zf.writestr(
                "xl/_rels/workbook.xml.rels",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
            )
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" t="s"><v>3</v></c></row>'
                '</sheetData></worksheet>',
            )

        xlsx_res = extract_text.extract_inbox_text(self.root, "Sources/Attachments/Perf/budget.xlsx")
        self.assertEqual(xlsx_res["extractor"], "python-xlsx")
        self.assertTrue(xlsx_res["path"].startswith("Sources/Extracted/"))
        self.assertTrue(xlsx_res["path"].endswith(".extracted.md"))
        xlsx_md = (self.root / xlsx_res["path"]).read_text(encoding="utf-8")
        self.assertIn("## Сводка Q4", xlsx_md)
        self.assertIn("| Парфюмерия Кедр | 420000 |", xlsx_md)

        # Idempotent reuse on Sources/Extracted/
        reused = extract_text.extract_inbox_text(self.root, "Sources/Attachments/Perf/budget.xlsx")
        self.assertTrue(reused["reused"])
        self.assertEqual(reused["path"], xlsx_res["path"])

        # 2. Synthetic DOCX in Inbox/ -> Inbox/*.ocr.md
        docx_path = self.root / "Inbox" / "protocol.docx"
        with zipfile.ZipFile(docx_path, "w") as zf:
            zf.writestr(
                "word/document.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
                '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Итоги нагрузочного теста</w:t></w:r></w:p>'
                '<w:p><w:r><w:t>Пиковая пропускная способность 7500 RPS подтверждена.</w:t></w:r></w:p>'
                '</w:body></w:document>',
            )
        docx_res = extract_text.extract_inbox_text(self.root, "Inbox/protocol.docx")
        self.assertEqual(docx_res["extractor"], "python-docx")
        self.assertEqual(docx_res["path"], "Inbox/protocol.ocr.md")
        self.assertIn("7500 RPS", (self.root / docx_res["path"]).read_text(encoding="utf-8"))

        # 3. Synthetic PPTX in Sources/Attachments/ -> Sources/Extracted/*.extracted.md
        pptx_path = att_dir / "demo.pptx"
        with zipfile.ZipFile(pptx_path, "w") as zf:
            zf.writestr(
                "ppt/slides/slide1.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                '<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Релиз платформы v2.5</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>',
            )
            zf.writestr(
                "ppt/notesSlides/notesSlide1.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                '<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Заметка спикера: перенесли на вторник</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:notes>',
            )
        pptx_res = extract_text.extract_inbox_text(self.root, "Sources/Attachments/Perf/demo.pptx")
        self.assertEqual(pptx_res["extractor"], "python-pptx")
        pptx_md = (self.root / pptx_res["path"]).read_text(encoding="utf-8")
        self.assertIn("Релиз платформы v2.5", pptx_md)
        self.assertIn("Заметка спикера: перенесли на вторник", pptx_md)

        # 4. Synthetic Apple Keynote (.key ZIP + macOS bundle) in Sources/Attachments/
        key_path = att_dir / "clickhouse.key"
        with zipfile.ZipFile(key_path, "w") as zf:
            zf.writestr(
                "Index/Slide-944-2.iwa",
                self._make_iwa_slide(["Transition", "$F8E5C758-0992-4C57-8288-A5C8AF440BDB", "ClickHouse OLAP 50 RPS", "Failover за 7 минут при 96% CPU"]),
            )
        key_res = extract_text.extract_inbox_text(self.root, "Sources/Attachments/Perf/clickhouse.key")
        self.assertEqual(key_res["extractor"], "python-keynote")
        key_md = (self.root / key_res["path"]).read_text(encoding="utf-8")
        self.assertIn("ClickHouse OLAP 50 RPS", key_md)
        self.assertIn("Failover за 7 минут при 96% CPU", key_md)
        self.assertNotIn("F8E5C758-0992-4C57-8288-A5C8AF440BDB", key_md)

        # Directory-bundle Keynote (.key/)
        key_bundle = att_dir / "bundle.key"
        (key_bundle / "Index").mkdir(parents=True)
        (key_bundle / "Index" / "Slide.iwa").write_bytes(self._make_iwa_slide(["Пакетная презентация Бергамот 2027"]))
        bundle_res = extract_text.extract_inbox_text(self.root, "Sources/Attachments/Perf/bundle.key")
        self.assertIn("Бергамот 2027", (self.root / bundle_res["path"]).read_text(encoding="utf-8"))

        # 5. Immediate FTS5 v18 searchability + read_lines on Sources/Extracted/ + clean vault_check
        hits_key = search.unified_search(self.root, "ClickHouse OLAP 50 RPS", scopes=["original"])
        self.assertEqual(len(hits_key), 1)
        self.assertEqual(hits_key[0]["path"], key_res["path"])

        hits_xlsx = search.unified_search(self.root, "420000 Парфюмерия Кедр")
        self.assertTrue(any(h["path"] == xlsx_res["path"] for h in hits_xlsx))

        rl = search.read_lines(self.root, key_res["path"], 1, 30, numbered=True)
        self.assertIn("ClickHouse OLAP 50 RPS", rl["text"])

        chk = vault_check.check_vault(self.root)
        self.assertEqual(chk["status"], "ok", chk)


if __name__ == "__main__":
    unittest.main()

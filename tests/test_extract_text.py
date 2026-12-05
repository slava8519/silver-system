import http.client
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from second_brain import extract_text, mcp_server, search, storage, webserver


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
                conn.request("POST", "/api/inbox/ocr", body=body, headers={"Content-Type": "application/json"})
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


if __name__ == "__main__":
    unittest.main()

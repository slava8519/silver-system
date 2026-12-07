import http.client
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.parse import quote

from examples.working_vault import generate
from second_brain.core import storage
from second_brain.core.citations import source_fragment
from second_brain.interfaces.web.webserver import server


class WorkingInterfaceTests(unittest.TestCase):
    def test_offline_and_browser_read_the_same_edited_sources(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = generate(Path(temporary.name) / "Workshop")

        def search_offline(query):
            output = subprocess.check_output(
                [sys.executable, "-m", "second_brain", "--vault", str(root), "search", query, "--brief"],
                cwd=Path(__file__).resolve().parents[1], text=True, timeout=10)
            return json.loads(output)

        before = search_offline("матовой")
        self.assertGreaterEqual(len(before["items"]), 1)
        original = before["items"][0]
        file = root / original["path"]
        record_before = storage.read_record(file)
        old_citation = source_fragment(root, file, record_before, original["start"])
        revised = original["text"].replace("матовой", "хлопковой")
        self.assertNotEqual(original["text"], revised)
        file.write_text(file.read_text(encoding="utf-8").replace(original["text"], "\n" + revised),
                        encoding="utf-8")
        after = search_offline("хлопковой")
        self.assertEqual(after["items"][0]["text"], revised)
        self.assertEqual(after["items"][0]["start"], original["start"] + 1)
        record_after = storage.read_record(file)
        new_citation = source_fragment(root, file, record_after, after["items"][0]["start"])

        with server(root, 0, mode="work") as httpd:
            worker = threading.Thread(target=httpd.serve_forever)
            worker.start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
                self.addCleanup(conn.close)
                conn.request("GET", "/api/search?q=" + quote("хлопковой"))
                reply = conn.getresponse()
                self.assertEqual(reply.status, 200)
                payload = json.load(reply)
                self.assertEqual(payload["items"][0]["path"], after["items"][0]["path"])
                self.assertEqual(payload["items"][0]["start"], after["items"][0]["start"])
                self.assertEqual(payload["items"][0]["text"], revised)
                conn.request("GET", new_citation["href"].split("#")[0])
                source = conn.getresponse()
                self.assertEqual(source.status, 200)
                self.assertIn(revised, source.read().decode())
                conn.request("GET", old_citation["href"].split("#")[0])
                stale = conn.getresponse()
                self.assertEqual(stale.status, 409)
                stale.read()
            finally:
                httpd.shutdown()
                worker.join()


if __name__ == "__main__":
    unittest.main()

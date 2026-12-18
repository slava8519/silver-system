from __future__ import annotations

from html.parser import HTMLParser
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest

from second_brain.core import storage
from second_brain.interfaces.web.webserver import server


class _AboutHeaderLinks(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        attr_map = dict(attrs)
        cls = attr_map.get("class") or ""
        href = attr_map.get("href") or ""
        if "about-brand" in cls or "about-home" in cls:
            self.links.append((cls, href))


class EnglishAboutRouteTests(unittest.TestCase):
    def test_en_about_links_preserve_english_without_cookie(self) -> None:
        with TemporaryDirectory() as tmp:
            root = storage.initialize(Path(tmp) / "Vault", language="ru")
            with server(root, port=0, mode="work") as service:
                thread = threading.Thread(target=service.serve_forever, kwargs={"poll_interval": 0.01})
                thread.start()
                try:
                    conn = HTTPConnection("127.0.0.1", service.server_port, timeout=5)
                    try:
                        conn.request("GET", "/en/about.html")
                        resp = conn.getresponse()
                        body = resp.read().decode("utf-8")
                        self.assertEqual(resp.status, 200)
                        self.assertIn('<html lang="en">', body)
                        parsed = _AboutHeaderLinks(body)
                        by_class = dict(parsed.links)
                        self.assertEqual(by_class.get("about-brand"), "/?lang=en")
                        home_hrefs = [href for cls, href in parsed.links if "about-home" in cls]
                        self.assertEqual(home_hrefs, ["/guide?lang=en", "/?lang=en"])

                        conn.request("GET", "/?lang=en")
                        home_resp = conn.getresponse()
                        home_html = home_resp.read().decode("utf-8")
                        self.assertEqual(home_resp.status, 200)
                        self.assertIn('<html lang="en">', home_html)
                    finally:
                        conn.close()
                finally:
                    service.shutdown()
                    thread.join()


if __name__ == "__main__":
    unittest.main()

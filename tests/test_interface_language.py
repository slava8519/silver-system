from contextlib import contextmanager
from http.client import HTTPConnection
from http.cookies import SimpleCookie
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.parse import quote

from second_brain.interfaces.web import web_language
from second_brain.core import storage
from second_brain.core.citations import line_ref
from second_brain.interfaces.web.webserver import server


@contextmanager
def running(root):
    with server(root, port=0, mode="work") as service:
        thread = threading.Thread(target=service.serve_forever, kwargs={"poll_interval": .01})
        thread.start()
        try:
            yield service.server_port
        finally:
            service.shutdown()
            thread.join()


def get(port, path, headers=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", path, headers=headers or {})
        response = connection.getresponse()
        return response.status, response.headers, response.read().decode()
    finally:
        connection.close()


class InterfaceLanguageTests(unittest.TestCase):
    def test_choice_survives_server_restart_and_is_scoped_to_the_vault(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = storage.initialize(Path(tmp) / "First", language="ru")
            second = storage.initialize(Path(tmp) / "Second", language="ru")
            home = (first / "Home.md").read_bytes()
            with running(first) as port:
                self.assertIn('<html lang="ru">', get(port, "/")[2])
                _, headers, html = get(port, "/?lang=en")
                self.assertIn('<html lang="en">', html)
                self.assertIn('src="/en/workspace.js"', html)
                cookie = SimpleCookie(headers["Set-Cookie"])
                browser = {"Cookie": "; ".join(k + "=" + v.value for k, v in cookie.items())}
            with running(first) as port:
                self.assertEqual(get(port, "/", browser)[1]["Content-Language"], "en")
                self.assertIn("How", get(port, "/about.html", browser)[2])
                status, _, text = get(port, "/guide", browser)
                self.assertEqual(status, 200)
                self.assertIn('id="open-a-working-vault"', text)
                self.assertIn('id="открыть-рабочее-хранилище"', text)
                self.assertEqual(get(port, "/guide?lang=ru", browser)[1]["Content-Language"], "ru")
                self.assertEqual(get(port, "/guide?page=../../Home")[0], 404)
            with running(second) as port:
                self.assertIn('<html lang="ru">', get(port, "/", browser)[2])
            self.assertEqual((first / "Home.md").read_bytes(), home)

    def test_translates_source_controls_and_diagnostics_without_translating_the_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = storage.initialize(Path(tmp) / "English", language="en")
            # Deliberately use known UI/diagnostic phrases as owner-authored text.
            path = storage.create(root, "note", "Карточка человека", "Страница не найдена.")
            note = storage.read_record(path)
            before = path.read_bytes()
            with running(root) as port:
                self.assertIn('<html lang="en">', get(port, "/")[2])
                text = "Страница не найдена."
                number = path.read_text().splitlines().index(text) + 1
                status, _, html = get(port, f"/source/{quote(note['id'])}?line={number}&ref={line_ref(text)}")
                self.assertEqual(status, 200)
                for expected in ("Карточка человека", "Страница не найдена.", "Vault overview", "Line "):
                    self.assertIn(expected, html)
                status, _, body = get(port, "/missing")
                self.assertEqual((status, json.loads(body)["error"]), (404, "Page not found."))
                status, _, body = get(port, "/missing", {"X-Brain-Language": "ru"})
                self.assertEqual((status, json.loads(body)["error"]), (404, "Страница не найдена."))
            self.assertEqual(path.read_bytes(), before)
            self.assertIn("My Second Brain", (root / "Home.md").read_text())

    def test_formatted_error_keeps_owner_input_and_rejects_untrusted_locale_values(self):
        self.assertEqual(web_language.english_message("Хранилище не найдено: Мои записи"), "Vault not found: Мои записи")
        self.assertEqual(web_language.request_language({"Host": "localhost:123", "Referer": "http://example.test/?lang=en"},
                                                       {"lang": "../../en"}, "a" * 64, "ru"), "ru")

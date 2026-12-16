import ast
from contextlib import contextmanager
from http.client import HTTPConnection
from http.cookies import SimpleCookie
import json
from pathlib import Path
import re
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


def post(port, path, payload, headers=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        identity = json.loads(get(port, "/api/planning-vault")[2])
        merged = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}",
                  "X-Brain-Vault": identity["binding"], **(headers or {})}
        connection.request("POST", path, body=json.dumps(payload).encode("utf-8"), headers=merged)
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

    def test_web_adapter_diagnostics_have_english_translations(self):
        cyrillic = re.compile(r"[А-Яа-яЁё]")
        web_dir = Path(__file__).resolve().parents[1] / "second_brain" / "interfaces" / "web"

        def render_node(node):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return node.value if cyrillic.search(node.value) else None
            if isinstance(node, ast.JoinedStr):
                parts = []
                for value in node.values:
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        parts.append(value.value)
                    else:
                        parts.append("sample")
                joined = "".join(parts)
                return joined if cyrillic.search(joined) else None
            return None

        missing = []
        for py_path in sorted(web_dir.glob("*.py")):
            tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
            for node in ast.walk(tree):
                candidates = []
                if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
                    candidates.extend(node.exc.args)
                elif isinstance(node, ast.Call):
                    for kw in node.keywords:
                        if kw.arg == "closed_message":
                            candidates.append(kw.value)
                    if isinstance(node.func, ast.Attribute) and node.func.attr == "_send":
                        for arg in node.args:
                            if isinstance(arg, ast.Dict):
                                for k, v in zip(arg.keys, arg.values):
                                    if isinstance(k, ast.Constant) and k.value == "error":
                                        candidates.append(v)
                elif isinstance(node, ast.Assign):
                    for target in node.targets:
                        if (
                            isinstance(target, ast.Subscript)
                            and isinstance(target.slice, ast.Constant)
                            and target.slice.value == "weeklyReviewError"
                        ):
                            candidates.append(node.value)
                for cand in candidates:
                    sample = render_node(cand)
                    if sample is None:
                        continue
                    translated = web_language.english_message(sample)
                    if cyrillic.search(translated):
                        missing.append(f"{py_path.name}:{cand.lineno}: {sample!r} -> {translated!r}")
        self.assertEqual(missing, [], "Untranslated web adapter diagnostics:\n" + "\n".join(missing))

    def test_report_warnings_translate_diagnostics_without_altering_saved_reasons(self) -> None:
        message = "Не удалось прочитать версию шаблона. Проверьте файл и его свойства."
        row = {"path": "Шаблоны/v2.md", "reason": message}
        payload = {"warnings": [row], "reason": message}
        translated = web_language.english_response("/api/reports/template", payload)
        self.assertIn("template version", translated["warnings"][0]["reason"])
        self.assertEqual(translated["warnings"][0]["path"], row["path"])
        self.assertEqual(translated["reason"], message)
        self.assertEqual(web_language.english_response("/api/plan", payload), payload)

    def test_english_response_and_http_diagnostics_cover_plan_and_adapter_errors(self):
        translated_plan = web_language.english_response(
            "/api/plan",
            {"status": "closed", "weeklyReviewError": "Не удалось прочитать выпуски из Reports."},
        )
        self.assertEqual(
            translated_plan["weeklyReviewError"],
            "Could not read report issues from Reports.",
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = storage.initialize(Path(tmp) / "Vault", language="ru")
            with running(root) as port:
                status, _, body = post(port, "/api/plan/resolution", {}, {"X-Brain-Language": "en"})
                self.assertEqual((status, json.loads(body)["error"]), (400, "Specify kind, id, and resolution."))
                status, _, body = post(port, "/api/stream/desk", {"action": "bad"}, {"X-Brain-Language": "en"})
                self.assertEqual(
                    (status, json.loads(body)["error"]),
                    (400, "Specify action as add or close for /api/stream/desk."),
                )
                status, _, body = get(port, "/api/workspace", {"X-Brain-Language": "en", "X-Brain-Vault": "wrong"})
                self.assertEqual(
                    (status, json.loads(body)["error"]),
                    (409, "Another vault is open on this port. Refresh the page."),
                )

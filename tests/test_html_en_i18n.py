"""Regression tests for key-based static HTML i18n and reason-code parity."""

from __future__ import annotations

from pathlib import Path
import re
import unittest

from second_brain.core import api as core
from second_brain.interfaces.web import html_en, intake_web, web_language

WEB_DIR = (Path(__file__).resolve().parents[1] / "second_brain" / "web").resolve()
CYRILLIC_SPAN_RE = re.compile(r"[А-Яа-яЁё]+(?:[^А-Яа-яЁё<>]{0,3}[А-Яа-яЁё]+)*")
LANGUAGE_SWITCH_ALLOWLIST = frozenset({"Русский"})
ABOUT_PRACTICE_VAULT_ALLOWLIST = frozenset({
    "Команда запуска",
    "Лидия Белова",
    "Маяк",
    "Мастерская",
    "Проверить восстановление базы",
})


class HtmlEnI18nTests(unittest.TestCase):
    def test_bidirectional_key_coverage_for_all_static_html_templates(self) -> None:
        self.assertEqual(set(html_en.HTML_TRANSLATIONS), {"workspace.html", "about.html"})
        for name, catalog in html_en.HTML_TRANSLATIONS.items():
            with self.subTest(template=name):
                raw_html = (WEB_DIR / name).read_text(encoding="utf-8")
                used_keys = set(html_en.extract_html_i18n_keys(raw_html))
                catalog_keys = set(catalog)
                self.assertTrue(used_keys, f"{name} must declare data-i18n* keys")
                self.assertEqual(sorted(used_keys - catalog_keys), [], f"Missing EN keys for {name}")
                self.assertEqual(sorted(catalog_keys - used_keys), [], f"Unused EN keys for {name}")

    def test_rendered_html_strips_i18n_markers_in_both_languages(self) -> None:
        for name in ("workspace.html", "about.html"):
            with self.subTest(template=name):
                raw_html = (WEB_DIR / name).read_text(encoding="utf-8")
                ru_html = html_en.translate_html(name, raw_html, "ru")
                en_html = html_en.translate_html(name, raw_html, "en")
                self.assertIn('<html lang="ru">', ru_html)
                self.assertIn('<html lang="en">', en_html)
                self.assertNotIn("data-i18n", ru_html)
                self.assertNotIn("data-i18n", en_html)

    def test_rendered_en_workspace_and_about_have_zero_untranslated_cyrillic(self) -> None:
        ws_raw = (WEB_DIR / "workspace.html").read_text(encoding="utf-8")
        ws_translated = html_en.translate_html("workspace.html", ws_raw, "en")
        self.assertEqual(CYRILLIC_SPAN_RE.findall(ws_translated), [])

        ws_resp, ws_lang = intake_web.resolve_static_response(
            WEB_DIR, "/en/workspace.html", "/en/workspace.html", None, language="ru",
        )
        self.assertIsNotNone(ws_resp)
        assert ws_resp is not None
        self.assertEqual((ws_resp[0], ws_lang), (200, "en"))
        ws_served = ws_resp[1].decode("utf-8")
        self.assertNotIn("data-i18n", ws_served)
        ws_unexpected = [
            span for span in CYRILLIC_SPAN_RE.findall(ws_served)
            if span not in LANGUAGE_SWITCH_ALLOWLIST
        ]
        self.assertEqual(ws_unexpected, [])

        about_raw = (WEB_DIR / "about.html").read_text(encoding="utf-8")
        about_translated = html_en.translate_html("about.html", about_raw, "en")
        about_unexpected = [
            span for span in CYRILLIC_SPAN_RE.findall(about_translated)
            if span not in ABOUT_PRACTICE_VAULT_ALLOWLIST
        ]
        self.assertEqual(about_unexpected, [])

        about_resp, about_lang = intake_web.resolve_static_response(
            WEB_DIR, "/en/about.html", "/en/about.html", None, language="ru",
        )
        self.assertIsNotNone(about_resp)
        assert about_resp is not None
        self.assertEqual((about_resp[0], about_lang), (200, "en"))
        about_served = about_resp[1].decode("utf-8")
        self.assertNotIn("data-i18n", about_served)
        about_served_unexpected = [
            span for span in CYRILLIC_SPAN_RE.findall(about_served)
            if span not in (ABOUT_PRACTICE_VAULT_ALLOWLIST | LANGUAGE_SWITCH_ALLOWLIST)
        ]
        self.assertEqual(about_served_unexpected, [])

    def test_key_based_translation_is_resilient_to_ru_whitespace_and_wording_changes(self) -> None:
        sample = (
            '<!doctype html><html lang="ru"><head><title data-i18n="ws.title">Изменённый   заголовок</title></head>'
            '<body><a href="/about.html" data-i18n-href="ws.nav.about_href" data-i18n="ws.nav.about">Новый текст</a>'
            '<nav aria-label="Другой  лейбл" data-i18n-aria-label="ws.nav.label"></nav></body></html>'
        )
        en = html_en.translate_html("workspace.html", sample, "en")
        self.assertIn('<html lang="en">', en)
        self.assertIn("<title>Workspace · Second Brain</title>", en)
        self.assertIn('<a href="/about.html?lang=en">About</a>', en)
        self.assertIn('<nav aria-label="Workspace"></nav>', en)
        self.assertNotIn("data-i18n", en)

    def test_reason_code_en_matches_core_reason_codes_exactly(self) -> None:
        self.assertEqual(set(web_language.REASON_CODE_EN), set(core.REASON_CODES))
        for code in core.REASON_CODES:
            text = web_language.REASON_CODE_EN[code]
            self.assertTrue(text.strip(), f"Empty translation for reason code {code}")
            self.assertEqual(CYRILLIC_SPAN_RE.findall(text), [], f"Cyrillic in reason code {code}: {text!r}")

    def test_terminal_state_translation_uses_single_source_messages(self) -> None:
        payload = {
            "items": [
                {"id": "t1", "terminalState": {"kind": "cancelled", "source": "resolution", "text": "Отменено (вне расчёта ОКР)"}},
                {"id": "t2", "terminalState": {"kind": "finished", "source": "resolution", "text": "Принято заказчиком (100% в ОКР)"}},
                {"id": "t3", "terminalState": {"kind": "completion", "source": "completed", "text": "Завершено"}},
                {"id": "t4", "terminalState": {"kind": "closed", "source": "status", "text": "Статус в карточке · закрыто", "rawStatus": "закрыто"}},
            ],
        }
        translated = web_language.english_response("/api/plan", payload)
        texts = [row["terminalState"]["text"] for row in translated["items"]]
        self.assertEqual(texts, [
            "Cancelled (excluded from OKR calculation)",
            "Accepted by stakeholder (100% in OKR)",
            "Completed",
            "Status in card · закрыто",
        ])


if __name__ == "__main__":
    unittest.main()

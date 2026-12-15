from html import unescape
from html.parser import HTMLParser
from pathlib import Path
import re
import unittest
from urllib.parse import unquote, urlsplit

from second_brain.interfaces.web import intake_web
from second_brain.interfaces.web.guide_web import PAGES, SINGLE_LANG_PAGES, _link, handbook


ROOT = Path(__file__).resolve().parents[1]
GUIDES = ("guide", "gantt", "vault-check", "concept", "entities-and-folders", "quick-capture")


class HelpStructure(HTMLParser):
    def __init__(self):
        super().__init__()
        self.headings = []
        self.ids = []
        self.fragments = []
        self.lang = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "html":
            self.lang = values.get("lang")
        if tag in {"h1", "h2", "h3"}:
            self.headings.append(tag)
        if "id" in values:
            self.ids.append(values["id"])
        if tag == "a" and values.get("href", "").startswith("#"):
            self.fragments.append(values["href"][1:])


class TranslatedHelpTests(unittest.TestCase):
    def test_about_has_the_same_sections_and_deep_links_in_both_languages(self):
        web_dir = (ROOT / "second_brain/web").resolve()
        structures = []
        for lang, path, req_path in (
            ("ru", "/about.html", "/about.html"),
            ("en", "/en/about.html", "/en/about.html"),
            ("en", "/about.html", "/about.html?lang=en"),
        ):
            response, effective_lang = intake_web.resolve_static_response(
                web_dir, path, req_path, None, language=lang
            )
            self.assertIsNotNone(response)
            self.assertEqual(response[0], 200)
            self.assertEqual(effective_lang, lang)
            page = HelpStructure()
            html = response[1].decode("utf-8")
            page.feed(html)
            heading = "How to compare several sources" if lang == "en" else "Как сопоставить несколько источников"
            self.assertIn(f'<h3 id="environments">{heading}</h3>', html)
            base = "/en/" if lang == "en" else "/"
            self.assertIn(f'href="{base}#environments"', html)
            self.assertIn(f'href="{base}#gateway"', html)
            self.assertEqual(page.lang, lang)
            self.assertEqual(len(page.ids), len(set(page.ids)))
            self.assertTrue(set(page.fragments).issubset(page.ids))
            structures.append(page)
        ru, en_route, en_query = structures
        for en in (en_route, en_query):
            self.assertEqual(ru.headings, en.headings)
            self.assertEqual(ru.ids, en.ids)
            self.assertEqual(ru.fragments, en.fragments)

    def test_offline_guides_link_to_each_other_and_cover_the_same_topics(self):
        for name in GUIDES:
            with self.subTest(name=name):
                ru = (ROOT / "docs" / (name + ".md")).read_text(encoding="utf-8")
                en = (ROOT / "docs" / (name + ".en.md")).read_text(encoding="utf-8")
                self.assertIn(f"[English]({name}.en.md)", ru)
                self.assertIn(f"[Русский]({name}.md)", en)
                self.assertEqual(re.findall(r"^(#+) ", ru, re.M), re.findall(r"^(#+) ", en, re.M))

    def test_all_handbook_routes_serve_translated_titles_and_preserve_deep_links(self):
        self.assertEqual(set(GUIDES), PAGES)
        for name in GUIDES:
            anchors = []
            titles = []
            for lang, suffix in (("ru", ".md"), ("en", ".en.md")):
                with self.subTest(page=name, lang=lang):
                    expected = (ROOT / "docs" / (name + suffix)).read_text(encoding="utf-8")
                    title = re.search(r"^# (.+)$", expected, re.M).group(1)
                    rendered = handbook(name, lang, f"/guide?page={name}&lang={lang}")
                    self.assertEqual(unescape(re.search(r"<title>(.*?)</title>", rendered).group(1)), title)
                    page = HelpStructure()
                    page.feed(rendered)
                    self.assertEqual(page.lang, lang)
                    self.assertEqual(len(page.ids), len(set(page.ids)))
                    anchors.append(set(page.ids))
                    titles.append(title)
            self.assertNotEqual(titles[0], titles[1], name)
            self.assertEqual(anchors[0], anchors[1], name)

    def test_english_guide_file_links_and_heading_fragments_resolve(self):
        for name in GUIDES:
            doc = ROOT / "docs" / (name + ".en.md")
            contents = doc.read_text(encoding="utf-8")
            for target in re.findall(r"\]\(([^ )]+)\)", contents):
                link = urlsplit(target)
                if link.scheme or link.netloc:
                    continue
                with self.subTest(name=name, target=target):
                    path = (doc.parent / unquote(link.path)).resolve() if link.path else doc
                    self.assertTrue(path.exists(), path)
                    if link.fragment:
                        content = path.read_text(encoding="utf-8")
                        headings = re.findall(r"^#{1,6} (.+)$", content, re.M)
                        anchors = {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings}
                        anchors.update(re.findall(r'<a (?:name|id)="([^"]+)"', content))
                        self.assertIn(unquote(link.fragment), anchors)

    def test_handbook_rewrites_local_dashboard_links_and_serves_macos_setup_offline(self):
        self.assertEqual(_link("http://127.0.0.1:8766/#inbox", "ru"), "/#inbox")
        self.assertEqual(_link("http://127.0.0.1:8768/#activity?view=plans", "en"), "/#activity?view=plans")
        self.assertEqual(_link("http://127.0.0.1:8766/about.html#system-map", "en"), "/about.html?lang=en#system-map")
        self.assertEqual(_link("macos-setup.md", "en"), "/guide?page=macos-setup&lang=en")
        self.assertIn("macos-setup", SINGLE_LANG_PAGES)
        rendered = handbook("macos-setup", "en", "/guide?page=macos-setup&lang=en")
        self.assertIn("macOS Setup Guide", rendered)
        self.assertIn("second-brain-mcp", rendered)

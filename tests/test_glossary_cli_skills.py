"""Glossary skill instructions, byte budgets, docs parity, and P5-removal tests (Wave 1C)."""

from __future__ import annotations

import posixpath
import re
import unittest
from pathlib import Path
from urllib.parse import unquote, urlsplit

from second_brain.vault import vault_starter


ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = ROOT / ".agents/skills"
DOCS_DIR = ROOT / "docs"

SHORT_SKILLS = ("brain-ask", "brain-overview", "brain-plan", "brain-record")
RETIRED_P5_TOKENS = (
    "answer.detail",
    "arrivals.basis",
    "retrospective.order",
    "personalization resolve",
    "personalization propose",
    "Мои правки",
    "Я изменил подачу",
    "My corrections",
    "I corrected an answer",
)
FORBIDDEN_PRIVATE_RE = re.compile(r"private/|perfqa-pilot|Q-TRM-", re.IGNORECASE)
MARKDOWN_LINK_RE = re.compile(r"`+[^`\n]*`+|\[(?P<label>[^\]\n]+)\]\((?P<url><[^>\n]+>|[^()\s]+)\)")
FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})")


def _extract_links(text: str) -> list[str]:
    urls: list[str] = []
    fence: str | None = None
    for line in text.splitlines():
        marker = FENCE_RE.match(line)
        if marker and fence is None:
            fence = marker[1]
            continue
        if fence:
            if marker and marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = None
            continue
        for match in MARKDOWN_LINK_RE.finditer(line):
            url = match.group("url")
            if url:
                urls.append(url.strip("<>"))
    return urls


class GlossarySkillsAndDocsTests(unittest.TestCase):
    def test_skill_and_starter_byte_budgets(self) -> None:
        for name in SHORT_SKILLS:
            raw = (SKILLS_DIR / name / "SKILL.md").read_bytes()
            self.assertLessEqual(len(raw), 6144, f"{name}/SKILL.md exceeds 6144 B: {len(raw)}")
        self.assertLessEqual(len(vault_starter._START_RU.encode("utf-8")), 4608)
        self.assertLessEqual(len(vault_starter._START_EN.encode("utf-8")), 4608)

    def test_brain_personalize_skill_and_reference_glossary_and_no_p5(self) -> None:
        pers = (SKILLS_DIR / "brain-personalize/SKILL.md").read_text(encoding="utf-8")
        ref = (SKILLS_DIR / "brain-personalize/references/context-skills.md").read_text(encoding="utf-8")

        for section in ("## Situational Skills", "## Glossary"):
            self.assertIn(section, pers)
        for token in (
            "personalization context",
            "glossary lookup",
            "glossary search",
            "glossary preview",
            "glossary propose",
            "glossary receipt",
            "glossary check",
            "personalization check",
            "dataOnly: true",
            "proposed",
            "#personalization",
            "#glossary",
            "#inbox?view=questions",
            "Skills & Glossary → Situational Skills",
            "Skills & Glossary → Glossary",
            "Proposals: Skills & Glossary",
        ):
            self.assertIn(token, pers)
        self.assertIn("Skills & Glossary → Situational Skills", ref)
        self.assertNotIn("Персонализация → Ситуативные навыки", pers)
        self.assertNotIn("Персонализация → Ситуативные навыки", ref)

        for label, text in (("brain-personalize/SKILL.md", pers), ("context-skills.md", ref)):
            for retired in RETIRED_P5_TOKENS:
                self.assertNotIn(retired, text, f"{label} still contains retired P5 token: {retired}")
            self.assertNotRegex(text, FORBIDDEN_PRIVATE_RE, label)

    def test_downstream_skills_integrate_glossary_lookup_and_guards(self) -> None:
        intake = (SKILLS_DIR / "brain-intake/SKILL.md").read_text(encoding="utf-8")
        for token in ("glossary lookup --stdin", "includeProposed", "dataOnly: true", "proposed", "glossary propose --stdin", "#inbox?view=questions"):
            self.assertIn(token, intake)

        for name in ("brain-ask", "brain-overview", "brain-report"):
            text = (SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")
            for token in ("glossary lookup --stdin", "dataOnly: true", "outputForm", "proposed", "brain-personalize/SKILL.md#glossary"):
                self.assertIn(token, text, f"{name} missing {token}")
            for retired in (*RETIRED_P5_TOKENS, "brain-personalize/SKILL.md#подбор", "настройки личных ответов"):
                self.assertNotIn(retired, text, f"{name} still contains retired P5 token: {retired}")
            self.assertNotRegex(text, FORBIDDEN_PRIVATE_RE, name)

    def test_updated_docs_document_skills_and_glossary_with_valid_links(self) -> None:
        guide_ru = (DOCS_DIR / "guide.md").read_text(encoding="utf-8")
        guide_en = (DOCS_DIR / "guide.en.md").read_text(encoding="utf-8")
        entities_ru = (DOCS_DIR / "entities-and-folders.md").read_text(encoding="utf-8")
        entities_en = (DOCS_DIR / "entities-and-folders.en.md").read_text(encoding="utf-8")
        direct = (DOCS_DIR / "direct-skills.md").read_text(encoding="utf-8")

        self.assertIn("## Навыки и словарь", guide_ru)
        self.assertIn("## Skills & Glossary", guide_en)
        self.assertIn("glossary.legacy_p5", guide_ru)
        self.assertIn("glossary.legacy_p5", guide_en)
        for text in (guide_ru, guide_en, entities_ru, entities_en):
            self.assertIn("Settings/Glossary/", text)
            self.assertIn("Settings/State/preferences/glossary/", text)
            self.assertIn("dataOnly: true", text) if text in (guide_ru, guide_en) else None
        for text in (entities_ru, entities_en, direct):
            self.assertNotIn("Settings/Preferences/", text)
        for token in ("glossary lookup --stdin", "dataOnly: true", "Навыки и словарь"):
            self.assertIn(token, direct)

        for name, text in (
            ("docs/guide.md", guide_ru),
            ("docs/guide.en.md", guide_en),
            ("docs/entities-and-folders.md", entities_ru),
            ("docs/entities-and-folders.en.md", entities_en),
            ("docs/direct-skills.md", direct),
        ):
            for retired in RETIRED_P5_TOKENS:
                self.assertNotIn(retired, text, f"{name} still contains retired P5 token: {retired}")
            self.assertNotRegex(text, FORBIDDEN_PRIVATE_RE, name)

        # Verify relative Markdown links in updated docs resolve to existing repo paths
        # (glossary_cli.py / glossary_web.py are created by Stream 1B in parallel).
        deferred_1b = {"second_brain/interfaces/cli/glossary_cli.py", "second_brain/interfaces/web/glossary_web.py"}
        for doc_name in ("guide.md", "guide.en.md", "entities-and-folders.md", "entities-and-folders.en.md", "direct-skills.md"):
            doc_path = DOCS_DIR / doc_name
            for url in _extract_links(doc_path.read_text(encoding="utf-8")):
                parsed = urlsplit(url)
                if parsed.scheme or parsed.netloc or not parsed.path:
                    continue
                target_rel = posixpath.normpath(posixpath.join("docs", unquote(parsed.path)))
                if target_rel in deferred_1b:
                    continue
                target_path = (ROOT / target_rel).resolve()
                self.assertTrue(target_path.exists(), f"Broken link in docs/{doc_name}: {url} -> {target_rel}")


if __name__ == "__main__":
    unittest.main()

"""Read the shipped Markdown guides offline from the local dashboard."""

from __future__ import annotations

from html import escape
from pathlib import Path
import posixpath
import re
import site
import sys
import sysconfig
from urllib.parse import quote, unquote, urlencode, urlsplit

from .web_language import switch_link


def _docs_dir() -> Path:
    """Locate shipped Markdown guides in checkouts, editable installs, and installed packages."""
    here = Path(__file__).resolve()
    candidates = [
        here.parents[3] / "docs",
        here.parents[2] / "docs",
        here.parents[3] / "share" / "second-brain" / "docs",
        Path(sys.prefix) / "share" / "second-brain" / "docs",
    ]
    data_dir = sysconfig.get_path("data")
    if data_dir:
        candidates.append(Path(data_dir) / "share" / "second-brain" / "docs")
    candidates.append(Path(sys.base_prefix) / "share" / "second-brain" / "docs")
    user_base = site.getuserbase()
    if user_base:
        candidates.append(Path(user_base) / "share" / "second-brain" / "docs")
    for candidate in candidates:
        if (candidate / "guide.md").is_file() or (candidate / "guide.en.md").is_file():
            return candidate
    return candidates[0]


DOCS = _docs_dir()
PAGES = {"guide", "gantt", "vault-check", "concept", "entities-and-folders", "quick-capture"}
SINGLE_LANG_PAGES = {"macos-setup"}
_ALL_PAGES = PAGES | SINGLE_LANG_PAGES
REPOSITORY = "https://github.com/slava8519/silver-system/blob/main/"
INLINE = re.compile(r"`([^`]+)`|\[([^\]\n]+)\]\(([^\s()]+)\)|\*\*([^*]+)\*\*|\*([^*]+)\*")
HEADING = re.compile(r"^(#{1,6}) (.+)$")


def _link(raw: str, language: str) -> str | None:
    url = urlsplit(raw)
    if url.scheme in ("https", "http"):
        if url.scheme == "http" and re.fullmatch(r"(?:127\.0\.0\.1|localhost):\d+", url.netloc):
            frag = "#" + url.fragment if url.fragment else ""
            if url.path == "/about.html":
                return "/about.html?lang=" + language + frag
            if url.path in ("", "/"):
                return "/" + frag
        return raw
    if url.scheme or url.netloc:
        return None
    if not url.path:
        return "#" + url.fragment
    path = posixpath.normpath(posixpath.join("docs", unquote(url.path)))
    stem = Path(path).stem
    target_lang = "en" if stem.endswith(".en") else "ru"
    page = stem.removesuffix(".en")
    if path.startswith("docs/") and page in _ALL_PAGES and path.endswith(".md"):
        if page in SINGLE_LANG_PAGES:
            href = "/guide?" + urlencode({"page": page, "lang": language})
        else:
            href = "/guide?" + urlencode({"page": page, "lang": target_lang})
    else:
        path = path.removeprefix("../") if path.startswith("../.agents/") else path
        if path.startswith(("/", "../")):
            return None
        href = REPOSITORY + quote(path, safe="/.")
    return href + ("#" + url.fragment if url.fragment else "")


def _inline(line: str, language: str) -> str:
    text = []
    pos = 0
    for m in INLINE.finditer(line):
        text.append(escape(line[pos:m.start()]))
        code, label, url, bold, italic = m.groups()
        if code is not None:
            text.append("<code>" + escape(code) + "</code>")
        elif url is not None:
            href = _link(url, language)
            text.append(f'<a href="{escape(href, quote=True)}">{escape(label)}</a>' if href else escape(label))
        elif bold is not None:
            text.append("<strong>" + escape(bold) + "</strong>")
        else:
            text.append("<em>" + escape(italic) + "</em>")
        pos = m.end()
    return "".join(text) + escape(line[pos:])


def _read(page: str, language: str) -> list[str]:
    if page in SINGLE_LANG_PAGES:
        name = DOCS / (page + ".md")
    else:
        name = DOCS / (page + (".en.md" if language == "en" else ".md"))
    lines = name.read_text(encoding="utf-8").splitlines()
    if lines[:1] == ["---"] and "---" in lines[1:]:
        lines = lines[lines.index("---", 1) + 1:]
    return lines


def _headings(lines: list[str]) -> list[tuple[int, str]]:
    headings: list[tuple[int, str]] = []
    used: set[str] = set()
    fence = False
    for line in lines:
        if line.startswith("```"):
            fence = not fence
        m = HEADING.match(line)
        if fence or not m:
            continue
        slug = re.sub(r"[^\w -]", "", m[2].lower()).replace(" ", "-")
        candidate = slug
        i = 0
        while candidate in used:
            i += 1
            candidate = f"{slug}-{i}"
        used.add(candidate)
        headings.append((len(m[1]), candidate))
    return headings


def _blocks(
    lines: list[str],
    headings: list[tuple[int, str]],
    others: list[tuple[int, str]],
    language: str,
) -> str:
    blocks: list[str] = []
    cursor, heading = 0, 0
    while cursor < len(lines):
        line = lines[cursor]
        cursor += 1
        if not line.strip():
            continue
        if line.startswith("```"):
            code = []
            while cursor < len(lines) and not lines[cursor].startswith("```"):
                code.append(lines[cursor])
                cursor += 1
            cursor += 1
            blocks.append("<pre><code>" + escape("\n".join(code)) + "</code></pre>")
            continue
        if HEADING.match(line):
            level, slug = headings[heading]
            translated = ""
            if len(others) == len(headings) and others[heading][0] == level and others[heading][1] != slug:
                alternate = escape(others[heading][1], quote=True)
                translated = f' data-alternate-anchor="{alternate}"'
                blocks.append(f'<span id="{alternate}"></span>')
            heading += 1
            blocks.append(f'<h{level} id="{escape(slug)}"{translated}>{_inline(line[level+1:], language)}</h{level}>')
            continue
        if line.startswith("|"):
            rows = [line]
            while cursor < len(lines) and lines[cursor].startswith("|"):
                rows.append(lines[cursor])
                cursor += 1
            blocks.append('<div class="guide-table"><table>')
            for i, row in enumerate(rows):
                if re.fullmatch(r"[ |:\-]+", row):
                    continue
                tag = "th" if i == 0 else "td"
                cells = row.strip().strip("|").split("|")
                blocks.append("<tr>" + "".join(f"<{tag}>{_inline(c.strip(), language)}</{tag}>" for c in cells) + "</tr>")
            blocks.append("</table></div>")
            continue
        item = re.match(r"^(?:([-*]) |(\d+)\. )(.+)$", line)
        if item:
            tag = "ul" if item[1] else "ol"
            pattern = r"^[-*] (.+)$" if tag == "ul" else r"^\d+\. (.+)$"
            items = [item[3]]
            while cursor < len(lines):
                following = re.match(pattern, lines[cursor])
                if not following:
                    break
                items.append(following[1])
                cursor += 1
            blocks.append(f"<{tag}>" + "".join("<li>" + _inline(v, language) + "</li>" for v in items) + f"</{tag}>")
            continue
        if line.startswith("> "):
            blocks.append("<blockquote>" + _inline(line[2:], language) + "</blockquote>")
        else:
            blocks.append("<p>" + _inline(line, language) + "</p>")
    return "\n".join(blocks)


def handbook(page: str, language: str, request_path: str) -> str:
    if page not in _ALL_PAGES:
        raise FileNotFoundError()
    en = language == "en"
    lines = _read(page, language)
    headings = _headings(lines)
    alternate = [] if page in SINGLE_LANG_PAGES else _headings(_read(page, "ru" if en else "en"))
    title = next((line[2:] for line in lines if line.startswith("# ")), page)
    contents = _blocks(lines, headings, alternate, language)
    switch = switch_link(request_path, language)
    back = "Back to the app" if en else "В приложение"
    return f"""<!doctype html><html lang="{language}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="theme-color" content="#f8f8f3"><title>{escape(title)}</title>
<link rel="icon" href="/shared/mark.svg"><script src="/theme-init.js"></script><link rel="stylesheet" href="/tokens.css"><link rel="stylesheet" href="/base.css"><link rel="stylesheet" href="/docs/about.css">
<script type="module" src="/language-switch.js"></script>
</head><body><main class="handbook"><header><a href="/?lang={language}">← {back}</a>{switch}</header>
<article>{contents}</article></main></body></html>"""

"""Read-only local navigation checks. No target contents, label text or URLs in findings."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
import posixpath
import re
from typing import Any
from unicodedata import normalize
from urllib.parse import unquote, urlsplit

from ...core import state_store, storage
from ...core.markdown_sections import prose_lines
from ...planning import api as planning
from .common import LINKS_WITH_WIKI, iter_md_files, parse_any_card, split_frontmatter


_PUBLIC = (*storage.KINDS.values(), "Tasks", "Plans", "Reports")
_SCOPE = (*_PUBLIC, *(f"Archive/{name}" for name in _PUBLIC), "Settings/Templates",
          "Settings/Intake", "Settings/Formats", "Home.md", "Start-Here.md",
          "Sources/Processed", "Archive/Migration/Catalog")
_FIELD = re.compile(r'^\s*(?:path|link|file|target):\s*(.+?)\s*$', re.IGNORECASE)
_EXAMPLE = re.compile(r"\{[^{}]+\}|<%.*?%>|<[^<>]+>|\$\{.+?\}")
_HEADING = re.compile(r"^ {0,3}#{1,6}\s+(.+?)\s*$")
_BLOCK = re.compile(r"(?:^|\s)(\^[\w-]+)\s*$")
_LINE_ANCHOR = re.compile(r"L([1-9][0-9]{0,15})(?:@([0-9a-f]{64}))?", re.IGNORECASE)
_MESSAGES = {
    "link.missing": "Файл или папка по локальной ссылке не найдены.",
    "link.ambiguous": "Подходит несколько файлов. Уточните путь к карточке.",
    "link.anchor": "В файле нет указанной строки, заголовка или блока.",
    "link.revision": "Версия карточки не совпадает со ссылкой. Сверьте текст перед использованием.",
    "link.moved": "Карточка найдена по сохранённому ID по другому адресу.",
    "link.identity": "Адрес ведёт к другой карточке. Сверьте ID исходной задачи.",
    "link.unreadable": "Не удалось полностью проверить переходы.",
    "transaction.pending": "Сначала завершите восстановление незаконченной записи.",
}
Row = dict[str, Any]


def _key(text: str) -> str:
    return normalize("NFC", text).casefold()


def _slug(text: str) -> str:
    return re.sub(r"\s+", "-", re.sub(r"[^\w\s-]", "", _key(text.strip())))


def _public_path(path: str, *, target: bool = False) -> bool:
    folded = _key(path).strip("/")
    if path.startswith("/") or "\\" in path or "\x00" in path or ":" in path:
        return False
    if (folded in ("settings/owner", "settings/owner.md") or "people" in folded.split("/")
            or storage.is_personalization_path(path)):
        return False
    if any(part in (".", "..") for part in path.split("/")):
        return False
    # The presence of a linked installation guide can be checked without opening hidden files.
    return (target and folded.endswith("/readme.md")) or not any(p.startswith(".") for p in path.split("/"))


def _folders(root: Path) -> list[str]:
    folders = list(_SCOPE)
    catalogs = storage.inside_vault(root, "Archive/Migration")
    if catalogs.is_dir():
        folders.extend(p.relative_to(root).as_posix() for p in sorted(catalogs.glob("Catalog*.md"))
                       if not p.is_symlink() and p.is_file())
    return folders


@dataclass(frozen=True)
class Link:
    source: str
    line: int
    kind: str
    path: str
    anchor: str
    by_name: bool
    saved_id: str | None


@dataclass
class Navigation:
    root: Path
    links: list[Link] = field(default_factory=list)
    paths: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    names: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    ids: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    anchors: dict[str, set[str]] = field(default_factory=dict)
    line_counts: dict[str, int] = field(default_factory=dict)
    card_versions: dict[str, tuple[str, str, str]] = field(default_factory=dict)
    issues: list[Row] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=lambda: dict(
        files=0, markdown=0, wiki=0, yaml=0, examples=0, skipped=0, unreadable=0))

    def issue(self, code: str, path: str, line: int = 0, **extra: Any) -> None:
        self.issues.append(dict(code=code, path=path, line=line, message=_MESSAGES[code], **extra))
        if code in ("link.unreadable", "transaction.pending"):
            self.counts["unreadable"] += 1

    def load(self) -> None:
        if storage.tx_journal(self.root).exists():
            self.issue("transaction.pending", "")
            return
        for folder in _folders(self.root):
            try:
                paths = iter_md_files(self.root, (folder,))
            except (OSError, ValueError):
                self.issue("link.unreadable", folder)
                continue
            for path in paths:
                relative = path.relative_to(self.root).as_posix()
                if folder == "Sources/Processed" and re.fullmatch(r"[a-f0-9]{64}\.md", path.name):
                    continue  # SHA-named receipts belong to the separate source check.
                if not _public_path(relative):
                    continue
                self.paths[_key(relative)].append(relative)
                self.names[_key(path.name)].append(relative)
                try:
                    self.scan(path, relative)
                except (OSError, ValueError, TypeError, KeyError):
                    self.issue("link.unreadable", relative)

    def scan(self, path: Path, source: str) -> None:
        raw = path.read_bytes()
        header, _ = split_frontmatter(raw)
        header_size = len(header.splitlines())
        lines = raw.decode("utf-8-sig").splitlines()
        self.line_counts[source] = len(lines)
        card = parse_any_card(path, raw)
        by_line: dict[int, str] = {}
        by_path: dict[str, str] = {}
        if card is not None:
            self.ids[card["id"]].append(source)
            if card["type"] in storage.KINDS:
                self.card_versions[source] = (card["type"], card["id"], card["revision"])
            if card["type"] == "plan":
                try:
                    metadata = planning.closed_metadata(card, root=self.root)
                    if metadata is not None:
                        for row in planning.frozen_rows(card, metadata, root=self.root):
                            if row.get("path") and row.get("id"):
                                by_line[row["snapshotLine"]] = row["id"]
                                by_path[_key(row["path"])] = row["id"]
                except (ValueError, KeyError, TypeError, OSError):
                    self.issue("link.unreadable", source)
        self.counts["files"] += 1
        anchors: set[str] = set()
        self.anchors[source] = anchors
        for index, text in prose_lines(lines):
            if index >= header_size:
                heading = _HEADING.match(text)
                if heading:
                    title = re.sub(r"\s+#+$", "", heading[1]).strip()
                    anchors.update((_key(title), _slug(title)))
                block = _BLOCK.search(text)
                if block:
                    anchors.add(_key(block[1]))
            number = index + 1
            if index < header_size and text.lstrip().startswith("#"):
                continue
            field_match = _FIELD.match(text) if index < header_size else None
            if field_match and "[" not in text:
                value = storage.parse_scalar(field_match[1])
                if isinstance(value, str) and ".md" in value.lower():
                    self.add(source, number, value, "yaml", None, {})
            for match in LINKS_WITH_WIKI.finditer(text):
                if match["ticks"]:
                    if "[[" in match[0] or "](" in match[0]:
                        self.counts["examples"] += 1
                    continue
                wiki = match["wiki"]
                url = wiki.split("|", 1)[0].rstrip("\\") if wiki else (
                    match["bracketed"][1:-1] if match["bracketed"] else match["plain"])
                self.add(source, number, url.strip(), "wiki" if wiki else "markdown", by_line.get(number), by_path)

    def add(self, source: str, line: int, raw: str, kind: str, saved_id: str | None,
            saved_paths: dict[str, str]) -> None:
        if (_EXAMPLE.search(unquote(raw))
                or (source.startswith("Settings/Templates/") and re.fullmatch(r"url(?:[-_][\w-]+)?", raw, re.I))):
            self.counts["examples"] += 1
            return
        try:
            url = urlsplit(raw)
            decoded = unquote(url.path, errors="strict")
            anchor = unquote(url.fragment, errors="strict").strip()
        except ValueError:
            self.counts["skipped"] += 1
            return
        if url.scheme or url.netloc or decoded.startswith("/") or not (decoded or anchor):
            self.counts["skipped"] += 1
            return
        by_name = bool(kind == "wiki" and decoded and "/" not in decoded)
        base = posixpath.dirname(source) if kind == "markdown" or decoded.startswith(("./", "../")) else ""
        target = posixpath.normpath(posixpath.join(base, decoded)) if decoded else source
        if not _public_path(target, target=True):
            self.counts["skipped"] += 1
            return
        self.links.append(Link(source, line, kind, target, anchor, by_name, saved_id or saved_paths.get(_key(target))))
        self.counts[kind] += 1

    def candidates(self, link: Link) -> list[str]:
        index = self.names if link.by_name else self.paths
        key = _key(link.path)
        paths = index.get(key, [])
        # A wiki title may itself end in a dotted date, apparent file extension or version.
        if not paths and link.kind == "wiki" and not key.endswith(".md"):
            if not link.by_name and storage.inside_vault(self.root, link.path).is_file():
                return [link.path]
            paths = index.get(key + ".md", [])
            if not paths and not link.by_name and storage.inside_vault(self.root, link.path + ".md").is_file():
                return [link.path + ".md"]
        return paths

    def check(self, link: Link) -> None:
        try:
            matches = self.candidates(link)
        except (ValueError, OSError):
            self.issue("link.unreadable", link.source, link.line)
            return
        if len(matches) > 1:
            self.issue("link.ambiguous", link.source, link.line)
            return
        if link.saved_id:
            successors = self.ids.get(link.saved_id, [])
            if len(successors) > 1:
                self.issue("link.ambiguous", link.source, link.line)
                return
            if successors and successors != matches:
                self.issue("link.moved", link.source, link.line, id=link.saved_id, redirect=successors[0])
                return
            if matches and not successors:
                self.issue("link.identity", link.source, link.line)
                return
        if not matches:
            # Folders, originals and attachments are checked by name only, never opened.
            try:
                if not link.by_name and storage.inside_vault(self.root, link.path).exists():
                    if link.anchor:
                        self.counts["skipped"] += 1
                    return
            except (OSError, ValueError):
                self.issue("link.unreadable", link.source, link.line)
                return
            self.issue("link.missing", link.source, link.line)
        elif link.anchor and matches[0] in self.anchors:
            self.check_anchor(link, matches[0])

    def check_anchor(self, link: Link, target: str) -> None:
        # Match the dashboard's numbered citations. Only read state for a pinned
        # managed card. Never open a target outside the existing navigation scan.
        match = _LINE_ANCHOR.fullmatch(link.anchor)
        if not match:
            if _key(link.anchor) not in self.anchors[target]:
                self.issue("link.anchor", link.source, link.line)
            return
        if int(match[1]) > self.line_counts[target]:
            self.issue("link.anchor", link.source, link.line)
            return
        version = self.card_versions.get(target)
        if match[2] and version:
            try:
                current = state_store.effective_revision(self.root, *version)
            except (OSError, ValueError):
                self.issue("link.unreadable", link.source, link.line)
                return
            if match[2].lower() != current:
                self.issue("link.revision", link.source, link.line)


def check_navigation(root: Path) -> tuple[Row, list[Row]]:
    nav = Navigation(root)
    try:
        with storage.vault_lock(root, write=False):
            nav.load()
            for link in nav.links:
                nav.check(link)
    except (OSError, ValueError):
        nav.issue("link.unreadable", "")
    nav.issues.sort(key=lambda i: (i["path"], i["line"], i["code"]))
    status = "incomplete" if nav.counts["unreadable"] else "issues" if nav.issues else "ok"
    return dict(status=status, scope="links", checked=nav.counts,
                issueCounts=dict(Counter(issue["code"] for issue in nav.issues))), nav.issues


def preview_links(root: Path, old: str, new: str) -> list[Row]:
    """No card contents in previews. Suggestions are relative vault paths, never guesses."""
    nav = Navigation(root)
    nav.load()
    rows: list[Row] = []
    for link in nav.links:
        try:
            matches = nav.candidates(link)
        except (ValueError, OSError):
            continue
        if old in matches:
            row: Row = dict(path=link.source, line=link.line, kind=link.kind)
            if len(matches) == 1 and (not link.saved_id or nav.ids.get(link.saved_id) == matches):
                row["redirect"] = new
            else:
                row["ambiguous"] = True
            rows.append(row)
    return sorted(rows, key=lambda row: (row["path"], row["line"]))

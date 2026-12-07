"""Canonical person cards with scoped, sourced facts in ordinary Markdown."""

import json
import os
import re
import stat
import uuid
from pathlib import Path
from urllib.parse import quote

from . import entry_matcher, link_sections, state_store, storage
from .markdown_sections import fenced_lines
from .text_utils import normalize


FACT_KINDS = {"role": "Роль", "fact": "Факт", "observation": "Наблюдение"}
_ROLE_TO_KIND = {label: key for key, label in FACT_KINDS.items()}
_AREAS = {"shared": "общее", "personal": "личное"}
_ACTIONS = {"observed": "Ручная правка при сверке", "corrected": "Уточнение"}
FACT_MARKER = "<!-- brain-fact "
VERSION_MARKER = "<!-- brain-version "
SHARED_HEADING = "## Общие факты"
PERSONAL_HEADING = "## Личные наблюдения"
MANAGER_HEADING = "## Руководитель"
PLACEMENTS = ("root", "directory")
DIRECTORY_FOLDER = "People/Directory"
_SECTION_VISIBILITY = {SHARED_HEADING: "shared", PERSONAL_HEADING: "personal"}
_VISIBILITY_HEADING = {"shared": SHARED_HEADING, "personal": PERSONAL_HEADING}
FACT_FIELDS = ("id", "kind", "direction", "visibility", "sourceId", "sourcePath", "line", "quote")
_SRC_LINE_RE = re.compile(r"\[Источник,\s*строка\s+(\d+)\]\(")
_SHARED_PROFILE_HEADER_KEYS = ("title", "aliases", "role", "focus", "contacts", "status")


def person_placement(root, path):
    """Return 'directory' for People/Directory/*.md and 'root' otherwise."""
    rel = Path(path).resolve().relative_to(Path(root).resolve()).parts
    if len(rel) >= 3 and rel[0] == "People" and rel[1] == "Directory":
        return "directory"
    return "root"


def contacts_text(contacts):
    """Flatten a string/list/dict contacts value into searchable text."""
    if contacts is None:
        return ""
    if isinstance(contacts, str):
        return contacts
    if isinstance(contacts, list):
        return " ".join(str(item) for item in contacts if isinstance(item, str))
    if isinstance(contacts, dict):
        return " ".join(f"{k} {v}" for k, v in contacts.items() if isinstance(v, str))
    return ""


def read_person_manager(root, path, record):
    """Read optional explicit manager from `## Руководитель` + Settings/State/people/<id>.json."""
    lines = record["body"].splitlines()
    state_items = None
    if root is not None and record.get("id"):
        present, raw = state_store.get_domain(root, "person", record["id"], "manager")
        if present and isinstance(raw, dict) and raw.get("id"):
            state_items = [raw]
    if root is not None and path is not None:
        rows, window = link_sections.read_clean_bullet_links(
            Path(root),
            Path(path),
            lines,
            MANAGER_HEADING,
            allowed_kinds=("person",),
            target_prefixes=("People/",),
            state_items=state_items,
            location=f'карточке человека «{record["title"]}»',
            allow_plain=True,
        )
        if window is not None:
            if len(rows) > 1:
                raise storage.ConflictError("У человека можно указать только одного прямого руководителя в разделе «## Руководитель».")
            if rows:
                mgr_id, (idx, norm_rel) = next(iter(rows.items()))
                return mgr_id, idx, norm_rel
            return None, None, None
    if state_items:
        entry = state_items[0]
        return entry["id"], -1, entry.get("path")
    return None, None, None


def is_single_line(value):
    return (isinstance(value, str) and bool(value.strip())
            and value.splitlines() == [value] and "\0" not in value)


def _stable_id(parts):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(parts, ensure_ascii=False)))


def selected_id(person, source_id):
    """Validate an identity choice and obtain its ID without changing the vault."""
    if not isinstance(person, dict):
        raise ValueError("Укажите выбранного человека или явно создайте новую карточку.")
    if set(person) == {"id"}:
        if not is_single_line(person["id"]):
            raise ValueError("Укажите ID человека.")
        return person["id"]
    if (person.keys() - {"name", "new", "aliases", "key"} or person.get("new") is not True
            or not is_single_line(person.get("name")) or not is_single_line(source_id)):
        raise ValueError("Выберите ID существующей карточки или явно укажите имя и создание новой.")
    key = person.get("key", person["name"].strip().casefold())
    if not is_single_line(key):
        raise ValueError("Укажите непустой ключ для различения тёзок.")
    aliases = person.get("aliases", [])
    if not isinstance(aliases, list) or not all(is_single_line(alias) for alias in aliases):
        raise ValueError("Укажите список дополнительных имён человека.")
    return _stable_id(["second-brain/person", source_id, key])


def fact_id(person_id, source_id, fact):
    return _stable_id(["second-brain/fact", person_id, source_id, fact["kind"], fact["direction"],
                       fact["line"], fact["quote"] if "quote" in fact else fact["text"]])


def format_marker(prefix, fields):
    content = json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
    # The source text is allowed to contain literal HTML comment delimiters.
    return prefix + content.replace("<", "\\u003c").replace(">", "\\u003e") + " -->"


def parse_markup(line, prefix):
    if not line.endswith(" -->"):
        raise ValueError("Повреждена служебная строка в карточке человека.")
    try:
        fields = json.loads(line[len(prefix):-4])
    except ValueError:
        fields = None
    if not isinstance(fields, dict):
        raise ValueError("Не удалось прочитать служебную строку в карточке человека.")
    return fields


def _infer_root_and_dir(record, root=None):
    raw_path = record.get("_path") if isinstance(record, dict) else None
    cpath = Path(raw_path).resolve() if raw_path else None
    if root is not None:
        resolved = Path(root).resolve()
        if cpath is not None:
            try:
                rel = cpath.parent.relative_to(resolved).as_posix()
                return resolved, ("" if rel == "." else rel)
            except ValueError:
                pass
        return resolved, "People"
    if cpath is not None:
        for parent in cpath.parents:
            if parent.name == "People":
                resolved = parent.parent
                rel = cpath.parent.relative_to(resolved).as_posix()
                return resolved, ("" if rel == "." else rel)
    return None, "People"


def _validate_state_fact(person_id, fid, meta):
    if not isinstance(meta, dict):
        raise ValueError("Проверьте метаданные факта в состоянии карточки человека.")
    fact = {key: meta.get(key) for key in FACT_FIELDS}
    if (type(fact["line"]) is not int or fact["line"] < 1
            or not all(is_single_line(fact[k]) for k in FACT_FIELDS if k != "line")
            or fact["kind"] not in FACT_KINDS or fact["visibility"] not in _AREAS
            or fact["id"] != fid or fact["id"] != fact_id(person_id, fact["sourceId"], fact)):
        raise ValueError("Проверьте поля и область видимости факта в карточке человека.")
    versions = meta.get("versions", [])
    if not isinstance(versions, list):
        raise ValueError("Проверьте историю факта в карточке человека.")
    validated_versions = []
    for item in versions:
        if (not isinstance(item, dict) or item.get("action") not in _ACTIONS
                or not is_single_line(item.get("text"))):
            raise ValueError("Проверьте запись истории факта в карточке человека.")
        validated_versions.append({"action": item["action"], "text": item["text"]})
    return fact, validated_versions


def load_state_facts(root, record):
    if root is None or not isinstance(record, dict) or not record.get("id"):
        return {}
    present, raw = state_store.get_domain(root, "person", record["id"], "facts")
    if not present:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("Повреждён каталог фактов в состоянии карточки человека.")
    out = {}
    for fid, meta in raw.items():
        _validate_state_fact(record["id"], fid, meta)
        out[fid] = dict(meta)
    return out


def insert_fact_into_section(body, visibility, block_text, newline):
    """Insert a clean CommonMark fact block into ## Общие факты or ## Личные наблюдения."""
    heading = _VISIBILITY_HEADING[visibility]
    lines = body.splitlines(keepends=True)
    window = link_sections.section_window(lines, heading)
    block_lines = [line + newline for line in block_text.splitlines()]
    if window is None:
        if lines and not lines[-1].endswith(("\r", "\n")):
            lines[-1] += newline
        if lines and lines[-1].strip():
            lines.append(newline)
        lines.extend([heading + newline, newline, *block_lines])
        return "".join(lines)
    _, body_start, end = window
    insert_at = end
    while insert_at > body_start and not lines[insert_at - 1].strip():
        insert_at -= 1
    if insert_at > body_start:
        if not lines[insert_at - 1].endswith(("\r", "\n")):
            lines[insert_at - 1] += newline
        lines[insert_at:insert_at] = [newline, *block_lines]
    else:
        if body_start < end and not lines[body_start].strip():
            lines[body_start + 1:body_start + 1] = block_lines
        else:
            lines[body_start:body_start] = [newline, *block_lines]
    return "".join(lines)


def format_clean_fact_block(role, dir_title, text, links_row):
    return f"### {role} · {dir_title}\n> {text}\n\n{links_row}"


def parse_facts(record, *, root=None):
    resolved_root, base_dir = _infer_root_and_dir(record, root)
    state_facts = load_state_facts(resolved_root, record)
    body = record["body"]
    lines = body.splitlines()

    # Legacy read compatibility: parse any inline <!-- brain-fact --> / <!-- brain-version --> entries.
    legacy_facts = {}
    if FACT_MARKER in body or VERSION_MARKER in body:
        versions = {}
        for i, line in enumerate(lines):
            if line.startswith(FACT_MARKER):
                metadata = parse_markup(line, FACT_MARKER)
                fact = {key: metadata.get(key) for key in FACT_FIELDS}
                if (type(fact["line"]) is not int or fact["line"] < 1
                        or not all(is_single_line(fact[k]) for k in FACT_FIELDS if k != "line")
                        or fact["kind"] not in FACT_KINDS or fact["visibility"] not in _AREAS
                        or fact["id"] in legacy_facts or fact["id"] != fact_id(record["id"], fact["sourceId"], fact)):
                    raise ValueError("Проверьте поля и область видимости факта в карточке человека.")
                snapshot = fact
                legacy_facts[fact["id"]] = fact
                fact["cardLine"] = record["body_start"] + i + 1
            elif line.startswith(VERSION_MARKER):
                meta = parse_markup(line, VERSION_MARKER)
                if not is_single_line(meta.get("id")) or not is_single_line(meta.get("action")) or meta["action"] not in _ACTIONS:
                    raise ValueError("Проверьте запись истории в карточке человека.")
                snapshot = {"action": meta["action"]}
                versions.setdefault(meta["id"], []).append(snapshot)
            else:
                continue
            if i + 1 >= len(lines) or not lines[i + 1].startswith("> ") or not lines[i + 1][2:].strip():
                raise ValueError("После метки факта или версии ожидается строка Markdown-цитаты.")
            snapshot["text"] = lines[i + 1][2:]
        for fact in legacy_facts.values():
            state_meta = state_facts.get(fact["id"])
            extra_versions = list(state_meta.get("versions", ())) if isinstance(state_meta, dict) else []
            combined_versions = [*versions.get(fact["id"], ()), *extra_versions]
            known = [{"action": "imported", "text": fact["quote"]}, *combined_versions]
            fact["editedInFile"] = known[-1]["text"] != fact["text"]
            fact["history"] = known if fact["editedInFile"] else known[:-1]

    # Pure CommonMark mode (also parses clean blocks in mixed legacy+clean cards):
    # scan ## Общие факты / ## Личные наблюдения and match against remaining Settings/State/people/.
    remaining_state_facts = {fid: meta for fid, meta in state_facts.items() if fid not in legacy_facts}
    if not remaining_state_facts:
        return legacy_facts
    code, _ = fenced_lines(lines, comments=False)
    visible_blocks = []
    visibility = None
    i = 0
    while i < len(lines):
        if i in code:
            i += 1
            continue
        stripped = lines[i].strip()
        if stripped in _SECTION_VISIBILITY:
            visibility = _SECTION_VISIBILITY[stripped]
            i += 1
            continue
        if re.match(r"^#{1,2}\s", stripped):
            visibility = None
            i += 1
            continue
        if visibility is not None and stripped.startswith("### "):
            heading_rest = stripped[4:].strip()
            role_label = heading_rest.split(" · ", 1)[0].strip()
            kind = _ROLE_TO_KIND.get(role_label)
            j = i + 1
            while j < len(lines) and j not in code and not lines[j].strip():
                j += 1
            if j < len(lines) and j not in code and lines[j].startswith(FACT_MARKER):
                # Legacy <!-- brain-fact --> block inside a mixed card: already parsed above.
                i = j + 2
                continue
            if j >= len(lines) or j in code or not lines[j].startswith("> ") or not lines[j][2:].strip():
                raise ValueError("После заголовка факта ожидается строка Markdown-цитаты.")
            quote_idx = j
            text = lines[quote_idx][2:]
            # Look for optional links footer line following the quote line.
            k = quote_idx + 1
            while k < len(lines) and k not in code and not lines[k].strip():
                k += 1
            links_line = ""
            if (k < len(lines) and k not in code
                    and not lines[k].startswith(("#", "> "))
                    and "](" in lines[k]):
                links_line = lines[k].strip()
                i = k + 1
            else:
                i = quote_idx + 1
            src_match = _SRC_LINE_RE.search(links_line)
            src_line = src_match.group(1) if src_match else None
            footer_links = entry_matcher.extract_footer_links(links_line, base_dir=base_dir)
            visible_blocks.append({
                "field": f"{visibility}:{kind or ''}",
                "date": src_line,
                "text": text,
                "footer": "",
                "footerLinks": footer_links,
                "cardLine": record["body_start"] + quote_idx,
                "visibility": visibility,
            })
            continue
        i += 1

    if not visible_blocks:
        return legacy_facts

    stored_payload = []
    for fid, meta in remaining_state_facts.items():
        fact_base, validated_versions = _validate_state_fact(record["id"], fid, meta)
        known_latest = validated_versions[-1]["text"] if validated_versions else fact_base["quote"]
        snap = meta.get("textSnapshot") or known_latest
        f_links = meta.get("footerLinks")
        if not isinstance(f_links, list):
            f_links = [fact_base["sourcePath"]]
        stored_payload.append({
            "_fid": fid,
            "_fact": fact_base,
            "_versions": validated_versions,
            "field": f"{fact_base['visibility']}:{fact_base['kind']}",
            "date": str(fact_base["line"]),
            "textDigest": entry_matcher.text_digest(snap),
            "digest": entry_matcher.text_digest(known_latest),
            "textSnapshot": snap,
            "footer": "",
            "footerLinks": f_links,
        })

    matches, remaining_stored = entry_matcher.match_visible_entries(visible_blocks, stored_payload)
    # Fail-closed privacy: if the owner manually moved a shared fact into ## Личные наблюдения in Obsidian,
    # recognize it as visibility="personal" so its source line is also scrubbed from the search index.
    unmatched_personal_indices = [
        v_idx for v_idx, sto, _ in matches
        if sto is None and visible_blocks[v_idx]["visibility"] == "personal"
    ]
    unmatched_shared_stored = [s for s in remaining_stored if s["_fact"]["visibility"] == "shared"]
    downgraded = {}
    if unmatched_personal_indices and unmatched_shared_stored:
        probe_vis = [{**visible_blocks[idx], "field": visible_blocks[idx]["field"].replace("personal:", "shared:", 1)}
                     for idx in unmatched_personal_indices]
        extra_matches, _ = entry_matcher.match_visible_entries(probe_vis, unmatched_shared_stored)
        for p_i, sto, _ in extra_matches:
            if sto is not None:
                downgraded[unmatched_personal_indices[p_i]] = sto

    facts = dict(legacy_facts)
    for v_idx, sto, _ in matches:
        vis = visible_blocks[v_idx]
        effective_sto = sto if sto is not None else downgraded.get(v_idx)
        if effective_sto is None:
            continue
        fact = dict(effective_sto["_fact"])
        if v_idx in downgraded:
            fact["visibility"] = "personal"
        fact["cardLine"] = vis["cardLine"]
        fact["text"] = vis["text"]
        known = [{"action": "imported", "text": fact["quote"]}, *effective_sto["_versions"]]
        fact["editedInFile"] = known[-1]["text"] != fact["text"]
        fact["history"] = known if fact["editedInFile"] else known[:-1]
        facts[fact["id"]] = fact
    if legacy_facts and len(facts) > len(legacy_facts):
        facts = dict(sorted(facts.items(), key=lambda item: item[1]["cardLine"]))
    return facts


class People:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.directory = storage.inside_vault(self.root, "People")

    def paths(self, identifiers=None):
        """Enumerate possible cards without reading any body or following a symlink."""
        if self.directory.is_symlink():
            raise ValueError(f"Символическая ссылка в пути хранилища: {self.directory}")
        for current, directories, files in os.walk(self.directory):
            directories[:] = sorted(d for d in directories if not d.startswith(".") and not (Path(current) / d).is_symlink())
            for filename in sorted(files):
                path = Path(current) / filename
                if filename.startswith(".") or path.suffix.lower() != ".md" or path.is_symlink() or not path.is_file():
                    continue
                if identifiers is not None and not storage.header_matches(storage.read_header(path), b"id:", identifiers):
                    continue
                yield path

    def cards(self, paths=None, *, warnings=None, skipped=None):
        seen = set()
        for path in self.paths() if paths is None else paths:
            data = path.read_bytes()
            try:
                record, _ = storage.parse_record(path, data, kinds={"person"})
                if not all(is_single_line(value) for value in [record["id"], record["title"], *record["aliases"]]):
                    raise ValueError("Проверьте ID, название и имена карточки человека.")
            except storage.UnmanagedMarkdown:
                continue
            except ValueError as error:
                if skipped is not None:
                    skipped(path)
                    continue
                if warnings is None or not isinstance(error, storage.UnsupportedSchema):
                    raise
                if not warnings:
                    warnings.append(str(error))
                continue
            if record["id"] in seen:
                raise ValueError("Один ID человека найден в нескольких карточках.")
            seen.add(record["id"])
            state_store.apply_revision(self.root, record)
            yield path, data, record

    def locate(self, person_id):
        if not is_single_line(person_id):
            raise ValueError("Укажите ID человека.")
        found = [entry for entry in self.cards(self.paths({person_id})) if entry[2]["id"] == person_id]
        if not found:
            raise FileNotFoundError("Карточка человека не найдена.")
        return found[0]

    def card_paths(self):
        """Yield canonical person files for vault folder counts."""
        for path, _, _ in self.cards():
            yield path

    def summary(self, path, record):
        rel = path.relative_to(self.root).as_posix()
        row = {"id": record["id"], "name": record["title"], "path": rel}
        if record.get("type") == "team":
            return row
        row["placement"] = person_placement(self.root, path)
        row["status"] = storage.validate_person_status(record.get("status")) or "active"
        if record.get("role"):
            row["role"] = record["role"]
        if record.get("focus"):
            row["focus"] = record["focus"]
        if record.get("contacts") is not None:
            row["contacts"] = record["contacts"]
        if record.get("external_id"):
            row["externalId"] = record["external_id"]
        return row

    def candidates(self, match="", limit=10, *, direction_id=None, offset=0):
        # Identity checks before a write require a complete set of candidates.
        return self.candidate_page(match, limit, direction_id=direction_id, offset=offset, strict=True)["items"]

    def candidate_page(
        self,
        match="",
        limit=10,
        *,
        direction_id=None,
        offset=0,
        strict=False,
        placement=None,
        status=None,
    ):
        if not isinstance(match, str) or type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
            raise ValueError("Проверьте строку поиска, размер и начало страницы людей.")
        if placement is not None and placement not in (*PLACEMENTS, "all"):
            raise ValueError("Укажите placement: root, directory или all.")
        if status is not None and status not in (*storage.PERSON_STATUSES, "all"):
            raise ValueError("Укажите status: active, inactive или all.")
        if direction_id is not None:
            storage.check_direction(self.root, "note", direction_id)
        term = normalize(match.strip())
        entries = []
        warnings = []
        for path, _, record in self.cards(warnings=None if strict else warnings):
            card_placement = person_placement(self.root, path)
            if placement and placement != "all" and card_placement != placement:
                continue
            card_status = record.get("status") or "active"
            if status and status != "all" and card_status != status:
                continue
            searchable = [
                record["title"],
                *record["aliases"],
                record.get("role") or "",
                record.get("focus") or "",
                contacts_text(record.get("contacts")),
            ]
            if term and not any(term in normalize(text) for text in searchable if text):
                continue
            if direction_id is not None and not any(f["visibility"] == "shared" and f["direction"] == direction_id
                                                    for f in parse_facts(record, root=self.root).values()):
                continue
            entries.append(self.summary(path, record))
        entries.sort(key=lambda entry: (entry["name"].casefold(), entry["id"]))
        return {"items": entries[offset:offset + limit], "total": len(entries),
                "truncated": offset + limit < len(entries), **({"warning": warnings[0]} if warnings else {})}

    def _manager_info(self, path, record):
        mgr_id, mgr_idx, _ = read_person_manager(self.root, path, record)
        if not mgr_id:
            return None
        line_no = (record["body_start"] + mgr_idx) if mgr_idx is not None and mgr_idx >= 0 else None
        try:
            m_path, _, m_record = self.locate(mgr_id)
            info = self.summary(m_path, m_record)
            if line_no is not None:
                info["line"] = line_no
            return info
        except FileNotFoundError:
            return {"id": mgr_id, "name": None, "path": None, "missing": True, **({"line": line_no} if line_no is not None else {})}

    def _detail(self, path, record, personal):
        return {
            **self.summary(path, record),
            "aliases": record["aliases"],
            "manager": self._manager_info(path, record),
            "revision": record["revision"],
            "facts": [f for f in parse_facts(record, root=self.root).values()
                      if f["visibility"] == "shared" or personal is True],
        }

    def detail(self, person_id, personal=False):
        path, _, record = self.locate(person_id)
        return self._detail(path, record, personal)

    def shared_profile_lines(self, path, data, record):
        """Return confirmed shared header & explicit manager link lines (never ## Личные наблюдения)."""
        raw_lines = data.decode("utf-8").splitlines()
        allowed = {}
        field_lines = record.get("field_lines") or {}
        for key in _SHARED_PROFILE_HEADER_KEYS:
            line_no = field_lines.get(key)
            if line_no and 1 <= line_no <= len(raw_lines):
                if key == "aliases" and not record.get("aliases"):
                    continue
                if key in ("role", "focus", "contacts") and record.get(key) is None:
                    continue
                if key == "status" and not record.get("status"):
                    continue
                allowed[line_no] = raw_lines[line_no - 1].rstrip()
        mgr_id, mgr_idx, _ = read_person_manager(self.root, path, record)
        if mgr_id and mgr_idx is not None and mgr_idx >= 0:
            line_no = record["body_start"] + mgr_idx
            try:
                m_path, _, m_rec = self.locate(mgr_id)
                allowed[line_no] = storage.markdown_link(m_rec["title"], m_path, path.parent)
            except FileNotFoundError:
                allowed[line_no] = mgr_id
        return allowed

    def update(self, person_id, revision, **changes):
        """Update shared profile YAML fields and/or explicit ## Руководитель without touching facts or private notes."""
        allowed_keys = {"role", "focus", "contacts", "manager", "status", "aliases", "external_id", "name"}
        unknown = set(changes) - allowed_keys
        if unknown:
            raise ValueError(f"Неподдерживаемые поля карточки человека: {', '.join(sorted(unknown))}.")
        if not changes:
            raise ValueError("Укажите хотя бы одно поле для обновления карточки человека.")
        if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision):
            raise ValueError("Укажите прочитанную ревизию записи.")
        with storage.write_lock(self.root):
            path, before, record = self.locate(person_id)
            if record["revision"] != revision:
                raise storage.ConflictError("Карточка человека изменилась. Перечитайте её.")
            _, header = storage.parse_record(path, before, kinds={"person"})
            newline = storage.header_newline(header)
            header_patch = {}
            lines = record["body"].splitlines(keepends=True)

            if "name" in changes:
                new_name = changes["name"]
                if not is_single_line(new_name):
                    raise ValueError("Укажите имя человека одной непустой строкой.")
                new_name = new_name.strip()
                if new_name != record["title"]:
                    header_patch["title"] = new_name
                    old_h1 = "# " + storage.markdown_label(record["title"])
                    old_raw = "# " + record["title"]
                    if lines and lines[0].rstrip("\r\n") in (old_h1, old_raw):
                        lines[0] = "# " + storage.markdown_label(new_name) + lines[0][len(lines[0].rstrip("\r\n")):]
            if "aliases" in changes:
                aliases = changes["aliases"]
                if aliases is None:
                    aliases = []
                if not isinstance(aliases, list) or not all(is_single_line(a) for a in aliases):
                    raise ValueError("Укажите список дополнительных имён человека.")
                cleaned_aliases = [a.strip() for a in aliases]
                if cleaned_aliases != record["aliases"]:
                    header_patch["aliases"] = cleaned_aliases
            for key, label in (("role", "должность"), ("focus", "фокус"), ("external_id", "external_id")):
                if key in changes:
                    val = changes[key]
                    if val is not None:
                        if not is_single_line(val):
                            raise ValueError(f"Поле {label} должно быть одной непустой строкой.")
                        val = val.strip()
                    if val != record.get(key):
                        header_patch[key] = val
            if "contacts" in changes:
                val = storage.validate_contacts(changes["contacts"])
                if val != record.get("contacts"):
                    header_patch["contacts"] = val
            if "status" in changes:
                val = storage.validate_person_status(changes["status"])
                if val != record.get("status"):
                    header_patch["status"] = val

            state_updates = {}
            if "manager" in changes:
                new_mgr = changes["manager"]
                cur_mgr, _, _ = read_person_manager(self.root, path, record)
                if new_mgr is not None:
                    if not is_single_line(new_mgr):
                        raise ValueError("Укажите ID руководителя одной непустой строкой.")
                    if new_mgr == record["id"]:
                        raise ValueError("Человек не может быть собственным руководителем.")
                    m_path, _, m_record = self.locate(new_mgr)
                    m_rel = m_path.relative_to(self.root).as_posix()
                    mgr_link = "- " + storage.markdown_link(m_record["title"], m_path, path.parent)
                    link_sections.replace_section_content(
                        lines,
                        MANAGER_HEADING,
                        [mgr_link],
                        newline,
                        before_headings=(SHARED_HEADING, PERSONAL_HEADING),
                    )
                    state_updates["manager"] = {"id": new_mgr, "path": m_rel}
                else:
                    if cur_mgr is not None or link_sections.section_window(lines, MANAGER_HEADING) is not None:
                        link_sections.replace_section_content(lines, MANAGER_HEADING, None, newline)
                    state_updates["manager"] = None

            new_header = storage.patch_header(header, record, header_patch)
            after = new_header + "".join(lines).encode("utf-8")
            storage.parse_record(path, after, kinds={"person"})

            tx = []
            if after != before:
                tx.append((path, before, after))
            if state_updates:
                s_path, s_before, s_after = state_store.prepare_domains(
                    self.root, "person", record["id"], state_updates
                )
                if s_after != s_before:
                    tx.append((s_path, s_before, s_after, path if after != before else None))
            if len(tx) > 1 or (len(tx) == 1 and tx[0][0] != path):
                storage.publish_transaction(self.root, tx)
            elif len(tx) == 1:
                self._save(path, before, after.decode("utf-8"))
            return self.detail(record["id"], personal=False)

    def fact_cards(self, paths=None, *, skipped=None):
        """Validate all facts before exposing any of a card's shared text."""
        for path, _, record in self.cards(paths, skipped=skipped):
            try:
                facts = parse_facts(record, root=self.root)
            except ValueError:
                if skipped is None:
                    raise
                skipped(path)
                facts = {}
            yield path, record, facts.values()

    def shared_facts(self, direction_ids=None, *, skipped=None):
        allowed = None if direction_ids is None else set(direction_ids)
        for path, record, facts in self.fact_cards(skipped=skipped):
            for fact in facts:
                if fact["visibility"] == "shared" and (allowed is None or fact["direction"] in allowed):
                    yield {**fact, "personId": record["id"], "personName": record["title"],
                           "aliases": record["aliases"], "path": path.relative_to(self.root).as_posix()}

    def resolve(self, person, source_id):
        """Resolve an explicitly selected identity under the caller's vault write lock."""
        person_id = selected_id(person, source_id)
        try:
            path, _, record = self.locate(person_id)
        except FileNotFoundError:
            if "id" in person:
                raise
            name, aliases = person["name"].strip(), person.get("aliases", [])
            fields = {"type": "person", "schema_version": 1, "id": person_id, "title": name, "aliases": aliases}
            header = "".join(key + ": " + json.dumps(val, ensure_ascii=False) + "\n" for key, val in fields.items())
            data = ("---\n" + header + "---\n# " + name + "\n").encode()
            stem = storage.safe_filename(name)
            path = storage.inside_vault(self.root, Path("People") / (stem + ".md"))
            with storage.staged_write(path, data) as staged:
                try:
                    os.link(staged, path)
                except FileExistsError:
                    path = path.with_name(f"{stem} ({person_id}).md")
                    os.link(staged, path)
            record = fields
        return self.summary(path, record)

    def _save(self, path, previous, content):
        encoded = content.encode("utf-8")
        if previous == encoded:
            return
        with storage.staged_write(path, encoded) as staged:
            staged.chmod(stat.S_IMODE(path.stat().st_mode))
            if path.is_symlink() or path.read_bytes() != previous:
                raise storage.ConflictError("Карточка человека изменилась. Перечитайте её.")
            os.replace(staged, path)

    def _save_with_state(self, path, previous, content, person_id, facts_state):
        encoded = content.encode("utf-8")
        s_path, s_before, s_after = state_store.prepare_domains(
            self.root, "person", person_id, {"facts": facts_state}
        )
        tx = []
        if encoded != previous:
            tx.append((path, previous, encoded))
        if s_after != s_before:
            tx.append((s_path, s_before, s_after, path if encoded != previous else None))
        if not tx:
            return
        if len(tx) == 1 and tx[0][0] == path:
            self._save(path, previous, content)
        else:
            storage.publish_transaction(self.root, tx)

    def apply(self, person_record, source, facts, *, confirmed_ids=()):
        """Attach sourced facts once; the import service holds the vault write lock."""
        path, data, record = self.locate(person_record["id"])
        existing = parse_facts(record, root=self.root)
        state_facts = load_state_facts(self.root, record)
        header_bytes, body_bytes = data[:len(data) - len(record["body"].encode("utf-8"))], record["body"].encode("utf-8")
        newline = storage.header_newline(header_bytes)
        body = body_bytes.decode("utf-8")
        base_dir = path.parent.relative_to(self.root).as_posix()
        base_dir = "" if base_dir == "." else base_dir
        md_changed = False
        state_changed = False
        for fact in facts:
            key = fact_id(record["id"], source["id"], fact)
            previous = existing.get(key)
            if previous:
                if previous["visibility"] != fact["visibility"]:
                    raise storage.ConflictError("Этот факт уже сохранён с другой областью видимости.")
                if previous["editedInFile"]:
                    entry = dict(state_facts.get(key) or {k: previous[k] for k in FACT_FIELDS})
                    versions = list(entry.get("versions", []))
                    versions.append({"action": "observed", "text": previous["text"]})
                    entry["versions"] = versions
                    entry["textSnapshot"] = previous["text"]
                    entry["textDigest"] = entry_matcher.text_digest(previous["text"])
                    state_facts[key] = entry
                    state_changed = True
                    previous["editedInFile"] = False
                continue
            if key in confirmed_ids:
                raise storage.ConflictError("Ранее подтверждённый фрагмент удалён из карточки. Сверьте её перед разбором.")
            direction = storage.find_record(self.root, fact["direction"])
            direction_record = storage.read_record(direction)
            if direction_record["type"] != "direction":
                raise ValueError("Для факта нужен ID направления.")
            role = FACT_KINDS[fact["kind"]]
            meta = {"id": key, "kind": fact["kind"], "direction": fact["direction"], "visibility": fact["visibility"],
                    "sourceId": source["id"], "sourcePath": source["path"], "line": fact["line"], "quote": fact["text"]}
            direction_link = quote(os.path.relpath(direction, path.parent).replace(os.sep, "/"))
            original_link = quote(os.path.relpath(self.root / source["path"], path.parent).replace(os.sep, "/"))
            links_row = f"[Направление]({direction_link}) · [Источник, строка {fact['line']}]({original_link})"
            block = format_clean_fact_block(role, direction_record["title"], fact["text"], links_row)
            body = insert_fact_into_section(body, fact["visibility"], block, newline)
            md_changed = True
            state_facts[key] = {
                **meta,
                "textSnapshot": fact["text"],
                "textDigest": entry_matcher.text_digest(fact["text"]),
                "footerLinks": entry_matcher.extract_footer_links(links_row, base_dir=base_dir),
                "versions": [],
            }
            state_changed = True
            existing[key] = {**meta, "text": fact["text"], "history": [], "editedInFile": False}
        if md_changed or state_changed:
            content = (header_bytes + body.encode("utf-8")).decode("utf-8") if md_changed else data.decode("utf-8")
            self._save_with_state(path, data, content, record["id"], state_facts)
        return self.detail(record["id"], personal=True)

    def correct(self, data):
        """Patch only the addressed current line, preserving the original and known revisions."""
        if not isinstance(data, dict) or not is_single_line(data.get("text")) or not is_single_line(data.get("factId")):
            raise ValueError("Уточнение должно занимать одну непустую строку.")
        personal = data.get("personal", False) is True
        with storage.write_lock(self.root):
            path, original, record = self.locate(data.get("id"))
            if record["revision"] != data.get("revision"):
                raise storage.ConflictError("Карточка человека изменилась. Перечитайте её.")
            fact = parse_facts(record, root=self.root).get(data.get("factId"))
            if not fact or (fact["visibility"] != "shared" and not personal):
                raise ValueError("Факт не найден в выбранной области.")
            if data["text"] != fact["text"]:
                lines = original.decode().splitlines(keepends=True)
                line = lines[fact["cardLine"] - 1]
                newline = "\r\n" if lines[0].endswith("\r\n") else "\n"
                lines[fact["cardLine"] - 1] = "> " + data["text"] + (line[len(line.rstrip("\r\n")):] or newline)
                state_facts = load_state_facts(self.root, record)
                entry = dict(state_facts.get(fact["id"]) or {k: fact[k] for k in FACT_FIELDS})
                versions = list(entry.get("versions", []))
                if fact["editedInFile"]:
                    versions.append({"action": "observed", "text": fact["text"]})
                versions.append({"action": "corrected", "text": data["text"]})
                entry["versions"] = versions
                entry["textSnapshot"] = data["text"]
                entry["textDigest"] = entry_matcher.text_digest(data["text"])
                state_facts[fact["id"]] = entry
                self._save_with_state(path, original, "".join(lines), record["id"], state_facts)
            return self.detail(record["id"], personal=personal)

"""Scoped, sourced fact markers, state validation, and CommonMark parser for person cards."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence, cast
import uuid

from ..core import entry_matcher, link_sections, state_store, storage
from ..core.markdown_sections import fenced_lines


FACT_KINDS: dict[str, str] = {"role": "Роль", "fact": "Факт", "observation": "Наблюдение"}
_ROLE_TO_KIND: dict[str, str] = {label: key for key, label in FACT_KINDS.items()}
_AREAS: dict[str, str] = {"shared": "общее", "personal": "личное"}
_ACTIONS: dict[str, str] = {"observed": "Ручная правка при сверке", "corrected": "Уточнение"}
FACT_MARKER = "<!-- brain-fact "
VERSION_MARKER = "<!-- brain-version "
SHARED_HEADING = "## Общие факты"
PERSONAL_HEADING = "## Личные наблюдения"
_SECTION_VISIBILITY: dict[str, str] = {SHARED_HEADING: "shared", PERSONAL_HEADING: "personal"}
_VISIBILITY_HEADING: dict[str, str] = {"shared": SHARED_HEADING, "personal": PERSONAL_HEADING}
FACT_FIELDS = ("id", "kind", "direction", "visibility", "sourceId", "sourcePath", "line", "quote")
_SRC_LINE_RE = re.compile(r"\[Источник,\s*строка\s+(\d+)\]\(")


def is_single_line(value: Any) -> bool:
    return (isinstance(value, str) and bool(value.strip())
            and value.splitlines() == [value] and "\0" not in value)


def _stable_id(parts: Sequence[Any]) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(parts, ensure_ascii=False)))


def selected_id(person: Any, source_id: Any) -> str:
    """Validate an identity choice and obtain its ID without changing the vault."""
    if not isinstance(person, dict):
        raise ValueError("Укажите выбранного человека или явно создайте новую карточку.")
    if set(person) == {"id"}:
        if not is_single_line(person["id"]):
            raise ValueError("Укажите ID человека.")
        return str(person["id"])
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


def fact_id(person_id: str, source_id: str, fact: Mapping[str, Any]) -> str:
    return _stable_id([
        "second-brain/fact", person_id, source_id, fact["kind"], fact["direction"],
        fact["line"], fact["quote"] if "quote" in fact else fact["text"],
    ])


def format_marker(prefix: str, fields: Mapping[str, Any]) -> str:
    content = json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
    # The source text is allowed to contain literal HTML comment delimiters.
    return prefix + content.replace("<", "\\u003c").replace(">", "\\u003e") + " -->"


def parse_markup(line: str, prefix: str) -> dict[str, Any]:
    if not line.endswith(" -->"):
        raise ValueError("Повреждена служебная строка в карточке человека.")
    try:
        fields = json.loads(line[len(prefix):-4])
    except ValueError:
        fields = None
    if not isinstance(fields, dict):
        raise ValueError("Не удалось прочитать служебную строку в карточке человека.")
    return cast("dict[str, Any]", fields)


def _infer_root_and_dir(record: Mapping[str, Any] | None, root: Path | str | None = None) -> tuple[Path | None, str]:
    raw_path = record.get("_path") if isinstance(record, Mapping) else None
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


def _validate_state_fact(person_id: str, fid: str, meta: Any) -> tuple[dict[str, Any], list[dict[str, str]]]:
    if not isinstance(meta, dict):
        raise ValueError("Проверьте метаданные факта в состоянии карточки человека.")
    fact: dict[str, Any] = {key: meta.get(key) for key in FACT_FIELDS}
    if (type(fact["line"]) is not int or fact["line"] < 1
            or not all(is_single_line(fact[k]) for k in FACT_FIELDS if k != "line")
            or fact["kind"] not in FACT_KINDS or fact["visibility"] not in _AREAS
            or fact["id"] != fid or fact["id"] != fact_id(person_id, fact["sourceId"], fact)):
        raise ValueError("Проверьте поля и область видимости факта в карточке человека.")
    versions = meta.get("versions", [])
    if not isinstance(versions, list):
        raise ValueError("Проверьте историю факта в карточке человека.")
    validated_versions: list[dict[str, str]] = []
    for item in versions:
        if (not isinstance(item, dict) or item.get("action") not in _ACTIONS
                or not is_single_line(item.get("text"))):
            raise ValueError("Проверьте запись истории факта в карточке человека.")
        validated_versions.append({"action": item["action"], "text": item["text"]})
    return fact, validated_versions


def load_state_facts(root: Path | str | None, record: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    if root is None or not isinstance(record, Mapping) or not record.get("id"):
        return {}
    present, raw = state_store.get_domain(Path(root), "person", record["id"], "facts")
    if not present:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("Повреждён каталог фактов в состоянии карточки человека.")
    out: dict[str, dict[str, Any]] = {}
    for fid, meta in raw.items():
        _validate_state_fact(record["id"], fid, meta)
        out[fid] = dict(meta)
    return out


def insert_fact_into_section(body: str, visibility: str, block_text: str, newline: str) -> str:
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


def format_clean_fact_block(role: str, dir_title: str, text: str, links_row: str) -> str:
    return f"### {role} · {dir_title}\n> {text}\n\n{links_row}"


def _parse_legacy_facts(
    record: Mapping[str, Any],
    state_facts: Mapping[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    body = record["body"]
    if FACT_MARKER not in body and VERSION_MARKER not in body:
        return {}
    lines = body.splitlines()
    legacy_facts: dict[str, dict[str, Any]] = {}
    versions: dict[str, list[dict[str, Any]]] = {}
    for i, line in enumerate(lines):
        if line.startswith(FACT_MARKER):
            metadata = parse_markup(line, FACT_MARKER)
            fact: dict[str, Any] = {key: metadata.get(key) for key in FACT_FIELDS}
            if (type(fact["line"]) is not int or fact["line"] < 1
                    or not all(is_single_line(fact[k]) for k in FACT_FIELDS if k != "line")
                    or fact["kind"] not in FACT_KINDS or fact["visibility"] not in _AREAS
                    or fact["id"] in legacy_facts or fact["id"] != fact_id(record["id"], fact["sourceId"], fact)):
                raise ValueError("Проверьте поля и область видимости факта в карточке человека.")
            snapshot: dict[str, Any] = fact
            legacy_facts[fact["id"]] = fact
            fact["cardLine"] = int(record["body_start"]) + i + 1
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
    return legacy_facts


def _scan_visible_fact_blocks(lines: list[str], body_start: int, base_dir: str) -> list[dict[str, Any]]:
    code, _ = fenced_lines(lines, comments=False)
    visible_blocks: list[dict[str, Any]] = []
    visibility: str | None = None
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
                "cardLine": body_start + quote_idx,
                "visibility": visibility,
            })
            continue
        i += 1
    return visible_blocks


def _build_stored_fact_payload(
    person_id: str,
    remaining_state_facts: Mapping[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    stored_payload: list[dict[str, Any]] = []
    for fid, meta in remaining_state_facts.items():
        fact_base, validated_versions = _validate_state_fact(person_id, fid, meta)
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
    return stored_payload


def _match_and_build_clean_facts(
    visible_blocks: list[dict[str, Any]],
    stored_payload: list[dict[str, Any]],
    legacy_facts: Mapping[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    matches, remaining_stored = entry_matcher.match_visible_entries(visible_blocks, stored_payload)
    # Fail-closed privacy: if the owner manually moved a shared fact into ## Личные наблюдения in Obsidian,
    # recognize it as visibility="personal" so its source line is also scrubbed from the search index.
    unmatched_personal_indices = [
        v_idx for v_idx, sto, _ in matches
        if sto is None and visible_blocks[v_idx]["visibility"] == "personal"
    ]
    unmatched_shared_stored = [s for s in remaining_stored if s["_fact"]["visibility"] == "shared"]
    downgraded: dict[int, dict[str, Any]] = {}
    if unmatched_personal_indices and unmatched_shared_stored:
        probe_vis = [
            {**visible_blocks[idx], "field": visible_blocks[idx]["field"].replace("personal:", "shared:", 1)}
            for idx in unmatched_personal_indices
        ]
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


def parse_facts(record: Mapping[str, Any], *, root: Path | str | None = None) -> dict[str, dict[str, Any]]:
    resolved_root, base_dir = _infer_root_and_dir(record, root)
    state_facts = load_state_facts(resolved_root, record)
    legacy_facts = _parse_legacy_facts(record, state_facts)
    remaining_state_facts = {fid: meta for fid, meta in state_facts.items() if fid not in legacy_facts}
    if not remaining_state_facts:
        return legacy_facts
    visible_blocks = _scan_visible_fact_blocks(record["body"].splitlines(), int(record["body_start"]), base_dir)
    if not visible_blocks:
        return legacy_facts
    stored_payload = _build_stored_fact_payload(record["id"], remaining_state_facts)
    return _match_and_build_clean_facts(visible_blocks, stored_payload, legacy_facts)

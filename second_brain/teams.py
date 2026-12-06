"""Explicit group memberships and the owner's chosen people context."""

from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
from urllib.parse import unquote
import uuid

from . import brief, link_sections, people, plan_transaction, state_store, storage


_GROUPS = {"team": "People/Groups"}
_PROFILE = "Settings/Owner.md"
_HISTORY = ("<!-- people-history -->", "<!-- /people-history -->")
_ROSTER = ("<!-- team-members -->", "<!-- /team-members -->")
_CONTEXT = ("<!-- owner-context -->", "<!-- /owner-context -->")
_ROSTER_HEADING = "## Участники"
_CONTEXT_HEADING = "## Контекст для ИИ"


def _string(value, label):
    if not people._single_line(value):
        raise ValueError(f"Укажите {label} одной непустой строкой.")
    return value


def _paging(limit, offset):
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы от 1 до 100 и неотрицательное смещение.")


def _bounds(lines, markers):
    starts = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == markers[0]]
    ends = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == markers[1]]
    if not starts and not ends:
        return None
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise storage.ConflictError("Проверьте границы раздела связей в Markdown.")
    return starts[0], ends[0]


def _link_marker(line, kind):
    prefix = f"<!-- {kind}-id:"
    if prefix not in line:
        return None
    match = re.search(r"(?<= )" + re.escape(prefix) + r" ([A-Za-z0-9._~%\-]+) -->", line)
    if match is None or line.count(prefix) != 1:
        raise storage.ConflictError("Проверьте ссылку и ID в разделе связей.")
    return match


def _remove_link(lines, index, kind):
    line = lines[index]
    marker = _link_marker(line, kind)
    before, after = line[:marker.start()].rstrip(), line[marker.end():]
    prefix = {"owner": "Моя карточка — ", "team": "Моя команда — ", "person": "- "}[kind]
    # A plain generated link can be removed. Preserve any hand-edited prose
    # and links around the marker; they are no longer a current association.
    plain = re.fullmatch(r"\[(?:\\.|[^\]\\])*\]\([^)]+\)", before.removeprefix(prefix))
    if plain and not after.strip():
        del lines[index]
    elif plain:
        lines[index] = after.lstrip(" \t")
    else:
        lines[index] = before + after


def _links(lines, markers, kinds):
    """Read only the marked links; preserve arbitrary owner prose around them."""
    bounds = _bounds(lines, markers)
    links = {}
    if bounds:
        for i in range(bounds[0] + 1, bounds[1]):
            found = [(kind, marker) for kind in kinds if (marker := _link_marker(lines[i], kind))]
            if not found:
                continue
            if len(found) > 1:
                raise storage.ConflictError("Для каждой связи в Markdown нужна отдельная строка.")
            kind, marker = found[0]
            identifier = _string(unquote(marker[1], errors="strict"), "ID")
            key = identifier if markers == _ROSTER else kind
            if key in links:
                raise storage.ConflictError("Одна связь дважды указана в Markdown.")
            links[key] = (identifier, i)
    return links, bounds


def _ensure_section(lines, bounds, heading, markers, newline):
    if bounds:
        return bounds[1]
    if lines and not lines[-1].endswith(("\r", "\n")):
        lines[-1] += newline
    lines.extend(line + newline for line in ("", heading, "", *markers))
    return len(lines) - 1


def _log(lines, message, newline):
    end = _ensure_section(lines, _bounds(lines, _HISTORY), "## История изменений", _HISTORY, newline)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    lines.insert(end, f"- {stamp} · {message}{newline}")


def _strip_legacy_team_markers(lines):
    out = []
    for line in lines:
        stripped = line.rstrip("\r\n")
        if stripped in _ROSTER:
            continue
        ending = line[len(stripped):]
        cleaned = re.sub(r"\s+<!-- person-id: [A-Za-z0-9._~%\-]+ -->\s*$", "", stripped)
        out.append(cleaned + ending)
    lines[:] = out


def _strip_legacy_owner_markers(lines):
    out = []
    for line in lines:
        stripped = line.rstrip("\r\n")
        if stripped in _CONTEXT:
            continue
        ending = line[len(stripped):]
        cleaned = re.sub(r"\s+<!-- (?:owner|team)-id: [A-Za-z0-9._~%\-]+ -->\s*$", "", stripped)
        out.append(cleaned + ending)
    lines[:] = out


def read_group_links(root, path, record):
    """Read group members from legacy markers OR clean CommonMark + Settings/State/teams/."""
    body = record["body"]
    lines = body.splitlines()
    if _ROSTER[0] in body or _ROSTER[1] in body or "<!-- person-id:" in body:
        return _links(lines, _ROSTER, ("person",))
    state_items = None
    if root is not None and record.get("id"):
        present, raw = state_store.get_domain(root, "team", record["id"], "members")
        if present:
            state_items = raw
    if root is not None and path is not None:
        rows, window = link_sections.read_clean_bullet_links(
            Path(root),
            Path(path),
            lines,
            _ROSTER_HEADING,
            allowed_kinds=("person",),
            target_prefixes=("People/",),
            state_items=state_items,
            location=f'группе «{record["title"]}»',
        )
        if window is not None:
            return {pid: (pid, idx) for pid, (idx, _) in rows.items()}, window
    if isinstance(state_items, list) and state_items:
        return {
            item["id"]: (item["id"], -1)
            for item in state_items
            if isinstance(item, dict) and item.get("id")
        }, None
    return {}, None


def read_owner_links(root, path, lines):
    """Read owner/team links from Settings/Owner.md (legacy markers OR pure CommonMark + Settings/State/owner/)."""
    joined = "".join(lines) if lines and lines[0].endswith(("\n", "\r")) else "\n".join(lines)
    if _CONTEXT[0] in joined or _CONTEXT[1] in joined or "<!-- owner-id:" in joined or "<!-- team-id:" in joined:
        return _links(lines, _CONTEXT, ("owner", "team"))
    owner_state = state_store.read_state(Path(root), "owner", "profile") if root is not None else None
    window = link_sections.section_window(lines, _CONTEXT_HEADING)
    refs = {}
    if window is not None and root is not None and path is not None:
        _, body_start, end = window
        owner_fallback = {}
        team_fallback = {}
        if isinstance(owner_state, dict):
            if isinstance(owner_state.get("owner"), dict) and owner_state["owner"].get("path") and owner_state["owner"].get("id"):
                owner_fallback[owner_state["owner"]["path"]] = owner_state["owner"]["id"]
            if isinstance(owner_state.get("team"), dict) and owner_state["team"].get("path") and owner_state["team"].get("id"):
                team_fallback[owner_state["team"]["path"]] = owner_state["team"]["id"]
        for i in range(body_start, end):
            raw = lines[i].rstrip("\r\n")
            for prefix, key, kinds, fb in (
                ("Моя карточка — ", "owner", ("person",), owner_fallback),
                ("Моя команда — ", "team", ("team",), team_fallback),
            ):
                if prefix not in raw:
                    continue
                links_found = [
                    norm for _, _, norm in link_sections.extract_line_links(Path(root), Path(path).parent, raw)
                    if norm.startswith("People/")
                ]
                if not links_found:
                    continue
                norm = links_found[0]
                cid = link_sections.read_card_id(Path(root), norm, kinds) or fb.get(norm)
                if cid:
                    if key in refs:
                        raise storage.ConflictError("Одна связь дважды указана в Markdown.")
                    refs[key] = (cid, i)
        return refs, window
    if isinstance(owner_state, dict):
        for key in ("owner", "team"):
            entry = owner_state.get(key)
            if isinstance(entry, dict) and entry.get("id"):
                refs[key] = (entry["id"], -1)
    return refs, window


def _identity_link(link, identifier):
    return link + " (" + storage.markdown_label(identifier) + ")"


def _missing(identifier):
    return {"id": identifier, "name": None, "path": None, "missing": True}


def _require_revision(revision):
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision):
        raise ValueError("Укажите прочитанную ревизию записи.")


def _check_revision(revision, expected):
    if revision != expected:
        raise storage.ConflictError("Запись изменилась. Перечитайте её перед сохранением.")


class Teams:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.people = people.People(self.root)
        if not any((self.root / folder).is_dir() for folder in ("People", *storage.KINDS.values())):
            raise ValueError("Сначала подготовьте хранилище командой init.")

    def _groups(self, identifiers=None):
        seen = set()
        previous = plan_transaction.previous_versions(self.root)
        for path in self.people.paths(identifiers):
            data = previous[path][0] if path in previous else path.read_bytes()
            try:
                record, header = storage._parse_record(path, data, kinds=_GROUPS)
            except storage.UnmanagedMarkdown:
                continue
            identifier = _string(record["id"], "ID группы")
            _string(record["title"], "название группы")
            if identifier in seen:
                raise ValueError(f"Один ID группы найден в нескольких карточках: {identifier}")
            seen.add(identifier)
            state_store.apply_revision(self.root, record)
            yield path, data, record, header

    def card_paths(self):
        """Yield group cards for folder inventory without counting them as people."""
        for path, _, _, _ in self._groups():
            yield path

    def _group(self, identifier):
        identifier = _string(identifier, "ID группы")
        matches = [entry for entry in self._groups({identifier}) if entry[2]["id"] == identifier]
        if not matches:
            raise FileNotFoundError(f"Группа не найдена: {identifier}")
        return matches[0]

    def _person(self, identifier):
        path, _, record = self.people._locate(identifier)
        return self.people._summary(path, record)

    def create_person(self, name, *, request_id):
        return self._create("person", name, request_id)

    def create(self, name, *, request_id):
        return self._create("team", name, request_id)

    def _create(self, kind, name, request_id):
        name = _string(name, "имя человека" if kind == "person" else "название группы").strip()
        key = _string(request_id, "ключ запроса")
        if len(key) > 128:
            raise ValueError("Ключ запроса должен занимать до 128 символов.")
        identifier = str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/direct/{kind}/{key}"))
        fingerprint = hashlib.sha256(name.encode()).hexdigest()
        fields = {"type": kind, "schema_version": 1, "id": identifier, "title": name, "creation_hash": fingerprint}
        kinds = {"person": "People"} if kind == "person" else _GROUPS
        with storage._write_lock(self.root):
            try:
                entry = self.people._locate(identifier) if kind == "person" else self._group(identifier)
            except FileNotFoundError:
                folder = storage._inside(self.root, kinds[kind])
                folder.mkdir(parents=True, exist_ok=True)
                body = "# " + storage.markdown_label(name) + "\n"
                if kind == "team":
                    body += f"\n{_ROSTER_HEADING}\n"
                storage._publish_record(self.root, fields, body, kinds=kinds)
            else:
                if entry[2].get("creation_hash") != fingerprint:
                    raise storage.ConflictError("Ключ запроса уже использован с другим именем.")
            return self._person(identifier) if kind == "person" else self.show(identifier)

    def _group_page(self, match, person_id, limit, offset):
        _paging(limit, offset)
        if not isinstance(match, str):
            raise ValueError("Укажите фрагмент названия группы.")
        term = match.strip().casefold()
        rows = []
        with storage._vault_lock(self.root, write=False):
            for path, _, record, _ in self._groups():
                if term not in record["title"].casefold():
                    continue
                links, _ = read_group_links(self.root, path, record)
                row = {**self.people._summary(path, record), "revision": record["revision"], "total": len(links)}
                if person_id is not None:
                    if person_id not in links:
                        continue
                    idx = links[person_id][1]
                    row["line"] = record["body_start"] + max(idx, 0)
                rows.append(row)
        return brief.page(sorted(rows, key=lambda r: (r["name"].casefold(), r["id"])), limit, offset)

    def list(self, match="", limit=20, offset=0):
        return self._group_page(match, None, limit, offset)

    def for_person(self, person_id, *, match="", limit=20, offset=0):
        return self._group_page(match, _string(person_id, "ID человека"), limit, offset)

    def show(self, identifier, *, limit=20, offset=0):
        _paging(limit, offset)
        with storage._vault_lock(self.root, write=False):
            path, _, record, _ = self._group(identifier)
            return self._detail(path, record, limit, offset)

    def _detail(self, path, record, limit=20, offset=0):
        links, _ = read_group_links(self.root, path, record)
        page = brief.page(links.values(), limit, offset)
        wanted = {key for key, _ in page["items"]}
        people_by_id = {r["id"]: self.people._summary(p, r) for p, _, r in self.people._cards(self.people.paths(wanted))
                        if r["id"] in wanted} if wanted else {}
        members = [{**people_by_id.get(key, _missing(key)), "line": record["body_start"] + max(i, 0)}
                   for key, i in page["items"]]
        return {**self.people._summary(path, record), "revision": record["revision"], "members": members,
                "total": page["total"], "truncated": page["truncated"]}

    def _group_history(self, group_id):
        present, raw = state_store.get_domain(self.root, "team", group_id, "history")
        return list(raw) if present and isinstance(raw, list) else []

    def _save_group(self, path, before, header, lines, *, group_id, state_updates=None, extra_tx=()):
        after = header + "".join(lines).encode()
        saved, _ = storage._parse_record(path, after, kinds=_GROUPS)
        tx = [(path, before, after), *extra_tx]
        state_bytes = state_store._UNSET
        if state_updates:
            s_path, s_before, s_after = state_store.prepare_domains(self.root, "team", group_id, state_updates)
            if s_after != s_before:
                tx.append((s_path, s_before, s_after, path))
            state_bytes = s_after
        state_store.apply_revision(self.root, saved, state_bytes=state_bytes)
        result = self._detail(path, saved)
        if len(tx) > 1:
            plan_transaction.publish(self.root, tx)
        elif tx:
            storage.replace_bytes(path, before, after)
        return result

    def rename(self, identifier, name, revision):
        _require_revision(revision)
        name = _string(name, "название группы").strip()
        with storage._write_lock(self.root):
            path, before, record, header = self._group(identifier)
            profile_edits = self._renamed_profile_link(identifier, path, name)
            if record["title"] != name:
                _check_revision(revision, record["revision"])
                header = storage._patch_header(header, record, {"title": name})
                old = "# " + storage.markdown_label(record["title"])
                lines = record["body"].splitlines(keepends=True)
                if lines and lines[0].rstrip("\r\n") == old:
                    lines[0] = "# " + storage.markdown_label(name) + lines[0][len(old):]
                previous = storage.markdown_label(record["title"])
                current = storage.markdown_label(name)
                stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
                hist = self._group_history(identifier)
                hist.append({"updated": stamp, "message": f"Название группы «{previous}» → «{current}» ({identifier})"})
                return self._save_group(path, before, header, lines, group_id=identifier,
                                        state_updates={"history": hist}, extra_tx=profile_edits)
            if len(profile_edits) > 1:
                storage.publish_transaction(self.root, list(profile_edits))
            elif profile_edits:
                storage.replace_bytes(*profile_edits[0])
            return self._detail(path, record)

    def _renamed_profile_link(self, identifier, group_path, name):
        path, data, lines, refs, _ = self._profile(selected_team=identifier)
        if "team" not in refs or refs["team"][0] != identifier:
            return ()
        index = refs["team"][1]
        if index < 0:
            return ()
        row = lines[index]
        link = storage.markdown_link(name, group_path, path.parent)
        marker = _link_marker(row, "team")
        if marker is not None:
            before = row[:marker.start()]
            if before.endswith(link + " "):
                return ()
            previous = re.match(r"(Моя команда — )\[(?:\\.|[^\]\\])*\]\([^)]+\)", before)
            if previous:
                before = previous[1] + link + before[previous.end():]
            if not before.endswith(link + " "):
                before += link + " "
            lines[index] = before + row[marker.start():]
        else:
            ending = row[len(row.rstrip("\r\n")):]
            stripped = row.rstrip("\r\n")
            updated = re.sub(r"(Моя команда — )\[(?:\\.|[^\]\\])*\]\([^)]+\)", lambda m: m[1] + link, stripped, count=1)
            if updated == stripped:
                return ()
            lines[index] = updated + ending
        ops = [(path, data, "".join(lines).encode())]
        existing_state = state_store.read_state(self.root, "owner", "profile")
        if isinstance(existing_state, dict) and isinstance(existing_state.get("team"), dict) and existing_state["team"].get("id") == identifier:
            new_rel = group_path.relative_to(self.root).as_posix()
            if existing_state["team"].get("path") != new_rel:
                s_path, s_before, s_after = state_store.prepare_domains(
                    self.root, "owner", "profile",
                    {"team": {"id": identifier, "path": new_rel}},
                )
                if s_after != s_before:
                    ops.append((s_path, s_before, s_after, path))
        return tuple(ops)

    def _markdown_link(self, row, directory):
        return storage.markdown_link(row["name"], self.root / row["path"], directory)

    def _identity(self, kind, identifier):
        if kind in ("person", "owner"):
            return self._person(identifier)
        path, _, record, _ = self._group(identifier)
        return self.people._summary(path, record)

    def _previous_identity(self, kind, identifier, directory):
        # Audit only the canonical identity even if the owner added a private
        # annotation alongside its link. After removal the ID remains usable.
        try:
            row = self._identity(kind, identifier)
        except FileNotFoundError:
            return storage.markdown_label(identifier)
        return _identity_link(self._markdown_link(row, directory), identifier)

    def member(self, identifier, person_id, *, present, revision):
        _require_revision(revision)
        person_id = _string(person_id, "ID человека")
        if type(present) is not bool:
            raise ValueError("Укажите, нужно добавить человека в группу или исключить.")
        with storage._write_lock(self.root):
            path, before, record, header = self._group(identifier)
            lines = record["body"].splitlines(keepends=True)
            is_legacy = _ROSTER[0] in record["body"] or _ROSTER[1] in record["body"] or "<!-- person-id:" in record["body"]
            links, _ = read_group_links(self.root, path, record)
            if (person_id in links) != present:
                _check_revision(revision, record["revision"])
                newline = storage.header_newline(header)
                extra_paths = {}
                if present:
                    person = self._person(person_id)
                    extra_paths[person_id] = person["path"]
                    link = self._markdown_link(person, path.parent)
                    if is_legacy:
                        _strip_legacy_team_markers(lines)
                    link_sections.insert_clean_link(lines, _ROSTER_HEADING, "- " + link, newline)
                    change = "Добавлен участник · " + _identity_link(link, person_id)
                    new_ids = [*links.keys(), person_id]
                else:
                    idx = links[person_id][1]
                    if is_legacy and idx >= 0:
                        _remove_link(lines, idx, "person")
                        _strip_legacy_team_markers(lines)
                    elif idx >= 0:
                        found = link_sections.extract_line_links(self.root, path.parent, lines[idx].rstrip("\r\n"))
                        norm_rel = next((n for _, _, n in found if n.startswith("People/")), None)
                        link_sections.remove_clean_link(lines, idx, root=self.root, card_dir=path.parent, norm_rel=norm_rel)
                    change = "Исключён участник · " + self._previous_identity("person", person_id, path.parent)
                    new_ids = [pid for pid in links if pid != person_id]
                _, existing_mem = state_store.get_domain(self.root, "team", identifier, "members")
                path_by_id = {}
                if isinstance(existing_mem, list):
                    for item in existing_mem:
                        if isinstance(item, dict) and item.get("id") and item.get("path"):
                            path_by_id[item["id"]] = item["path"]
                path_by_id.update(extra_paths)
                for line in lines:
                    for _, _, norm in link_sections.extract_line_links(self.root, path.parent, line.rstrip("\r\n")):
                        if norm.startswith("People/"):
                            cid = link_sections.read_card_id(self.root, norm, ("person",))
                            if cid:
                                path_by_id[cid] = norm
                members_state = [
                    {"id": pid, **({"path": path_by_id[pid]} if pid in path_by_id else {})}
                    for pid in dict.fromkeys(new_ids)
                ]
                stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
                hist = self._group_history(identifier)
                hist.append({"updated": stamp, "message": change})
                return self._save_group(
                    path, before, header, lines, group_id=identifier,
                    state_updates={"members": members_state, "history": hist},
                )
            return self._detail(path, record)

    def _profile(self, *, selected_team=None):
        path = storage._inside(self.root, _PROFILE)
        previous = plan_transaction.previous_versions(self.root)
        if path in previous:
            data = previous[path][0]
        else:
            data = path.read_bytes() if path.exists() else None
        lines = data.decode().splitlines(keepends=True) if data is not None else []
        refs, bounds = read_owner_links(self.root, path, lines)
        if selected_team is not None:
            if "team" not in refs or refs["team"][0] != selected_team:
                return path, data, [], {}, None
        return path, data, lines, refs, bounds

    def link_fragment(self, relative, start, end):
        """Expose one current link from the profile or a team. Person cards use their own fact reader."""
        with storage._vault_lock(self.root, write=False):
            if relative.as_posix() == _PROFILE:
                path, _, lines, refs, _ = self._profile()
                links = [(kind, key, i) for kind, (key, i) in refs.items() if i >= 0]
                first, command = 1, "owner-context"
            elif (relative.parts[:1] == ("People",) and relative.suffix.lower() == ".md"
                  and all(not part.startswith(".") for part in relative.parts)):
                path = storage._inside(self.root, relative)
                if not path.is_file():
                    return None
                try:
                    record, _ = storage._parse_record(path, path.read_bytes(), kinds=_GROUPS)
                except storage.UnmanagedMarkdown:
                    return None
                lines = record["body"].splitlines()
                refs, _ = read_group_links(self.root, path, record)
                links = [("person", key, i) for key, i in refs.values() if i >= 0]
                first, command = record["body_start"], "team-show"
            else:
                return None
            for kind, identifier, i in links:
                if start == end == first + i:
                    raw = lines[i].rstrip()
                    marker_match = _link_marker(raw, kind)
                    try:
                        target = self._identity(kind, identifier)
                    except FileNotFoundError:
                        return marker_match[0] if marker_match else identifier
                    link = self._markdown_link(target, path.parent)
                    if marker_match:
                        full = link + " " + marker_match[0]
                        return full if full in raw else marker_match[0]
                    return link if link in raw else identifier
            raise ValueError(f"Укажите одну строку текущей связи. Актуальные номера возвращает {command}.")

    def context(self, *, limit=10, offset=0):
        _paging(limit, offset)
        with storage._vault_lock(self.root, write=False):
            _, data, _, refs, _ = self._profile()
            return self._context_view(data, refs, limit, offset)

    def _context_view(self, data, refs, limit=10, offset=0, *, state_bytes=state_store._UNSET):
        md_rev = hashlib.sha256(data or b"").hexdigest()
        eff_rev = state_store.effective_revision(self.root, "owner", "profile", md_rev, state_bytes=state_bytes)
        result = {"path": _PROFILE, "revision": eff_rev, "owner": None,
                  "team": None, "ownerLine": None, "teamLine": None, "members": [], "total": 0, "truncated": False}
        for key, (identifier, index) in refs.items():
            result[key + "Line"] = (index + 1) if index >= 0 else None
            try:
                if key == "owner":
                    result[key] = self._person(identifier)
                else:
                    group = self.show(identifier, limit=limit, offset=offset)
                    result[key] = {k: group[k] for k in ("id", "name", "path")}
                    result.update({k: group[k] for k in ("members", "total", "truncated")})
            except FileNotFoundError:
                result[key] = _missing(identifier)
        return result

    def set_context(self, *, revision, **changes):
        _require_revision(revision)
        if changes.keys() - {"owner", "team"} or not changes:
            raise ValueError("Укажите владельца или выбранную команду.")
        with storage._write_lock(self.root):
            path, data, lines, refs, _ = self._profile()
            updated = {key: value for key, value in changes.items()
                       if value != (refs[key][0] if key in refs else None)}
            if updated:
                cur_md_rev = hashlib.sha256(data or b"").hexdigest()
                cur_eff_rev = state_store.effective_revision(self.root, "owner", "profile", cur_md_rev)
                _check_revision(revision, cur_eff_rev)
                newline = "\r\n" if any(line.endswith("\r\n") for line in lines) else "\n"
                raw_text = (data or b"").decode("utf-8")
                is_legacy = _CONTEXT[0] in raw_text or _CONTEXT[1] in raw_text or "<!-- owner-id:" in raw_text or "<!-- team-id:" in raw_text
                existing_state = state_store.read_state(self.root, "owner", "profile") or {}
                owner_entry = existing_state.get("owner")
                team_entry = existing_state.get("team")
                # Seed current owner/team entries if upgrading from legacy
                for k, cur_ref in refs.items():
                    if k == "owner" and owner_entry is None:
                        try:
                            p_row = self._person(cur_ref[0])
                            owner_entry = {"id": cur_ref[0], "path": p_row["path"]}
                        except FileNotFoundError:
                            owner_entry = {"id": cur_ref[0]}
                    if k == "team" and team_entry is None:
                        try:
                            t_row = self._identity("team", cur_ref[0])
                            team_entry = {"id": cur_ref[0], "path": t_row["path"]}
                        except FileNotFoundError:
                            team_entry = {"id": cur_ref[0]}

                additions = {}
                log = []
                for key, value in updated.items():
                    label = "Моя карточка" if key == "owner" else "Моя команда"
                    previous = "не выбрано"
                    if key in refs:
                        previous = self._previous_identity(key, refs[key][0], path.parent)
                    current = "не выбрано"
                    if value is not None:
                        row = self._identity(key, value)
                        link = self._markdown_link(row, path.parent)
                        additions[key] = label + " — " + link
                        current = _identity_link(link, value)
                        entry_obj = {"id": value, "path": row["path"]}
                    else:
                        entry_obj = None
                    if key == "owner":
                        owner_entry = entry_obj
                    else:
                        team_entry = entry_obj
                    log.append(label + " · " + previous + " → " + current)

                if not lines:
                    lines.append("# Профиль владельца" + newline)
                # Update plain clean lines in place; remove superseded lines otherwise.
                inserted_in_place = set()
                for i, key in sorted(((refs[k][1], k) for k in updated if k in refs and refs[k][1] >= 0), reverse=True):
                    if (
                        not is_legacy
                        and key in additions
                        and link_sections._GENERATED_LABELED.fullmatch(lines[i].rstrip("\r\n"))
                    ):
                        ending = lines[i][len(lines[i].rstrip("\r\n")):] or newline
                        lines[i] = additions[key] + ending
                        inserted_in_place.add(key)
                    elif is_legacy and _link_marker(lines[i], key) is not None:
                        _remove_link(lines, i, key)
                    else:
                        found = link_sections.extract_line_links(self.root, path.parent, lines[i].rstrip("\r\n"))
                        norm_rel = found[0][2] if found else None
                        link_sections.remove_clean_link(lines, i, root=self.root, card_dir=path.parent, norm_rel=norm_rel)
                lines[:] = [line for line in lines if line != ""]
                if is_legacy:
                    _strip_legacy_owner_markers(lines)
                for key, add_line in additions.items():
                    if key not in inserted_in_place:
                        link_sections.insert_clean_link(lines, _CONTEXT_HEADING, add_line, newline)
                after = "".join(lines).encode()
                stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
                hist = list(existing_state.get("history", [])) if isinstance(existing_state.get("history"), list) else []
                hist.append({"updated": stamp, "message": " · ".join(log)})
                s_path, s_before, s_after = state_store.prepare_domains(
                    self.root, "owner", "profile",
                    {"owner": owner_entry, "team": team_entry, "history": hist},
                )
                path.parent.mkdir(parents=True, exist_ok=True)
                tx = [(path, data, after)]
                if s_after != s_before:
                    tx.append((s_path, s_before, s_after, path))
                storage.publish_transaction(self.root, tx)
                refs, _ = read_owner_links(self.root, path, after.decode().splitlines(keepends=True))
                return self._context_view(after, refs, state_bytes=s_after)
            return self._context_view(data, refs)

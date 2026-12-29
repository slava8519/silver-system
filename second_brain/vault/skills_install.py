"""Install or update bundled Second Brain agent skills directly from the Python package."""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import site
import sys
import sysconfig
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from ..core import storage
from . import vault_starter


MANIFEST_PATH = ".agents/second-brain-manifest.json"
SKILLS_PREFIX = ".agents/skills/"

_SKILLS_INVENTORY = {
    "brain-analyze": ("references/incident.md",),
    "brain-ask": ("references/evidence.md",),
    "brain-chat-intake": (),
    "brain-environment": (
        "references/clients.md",
        "references/context.md",
        "references/profile.md",
        "scripts/environment.py",
        "scripts/client_config.py",
        "scripts/client_adapters.py",
        "scripts/recovery.py",
        "scripts/catalog.py",
    ),
    "brain-gateway": ("references/rules.md",),
    "brain-intake": ("references/queue.md",),
    "brain-overview": ("references/overview.md",),
    "brain-person": ("references/teams.md", "references/org-structure.md"),
    "brain-personalize": ("references/context-skills.md",),
    "brain-plan": (
        "references/cycles.md",
        "references/dependencies.md",
        "references/gantt.md",
        "references/okr-progress.md",
        "references/okr.md",
        "references/plans.md",
        "references/readiness-estimates.md",
        "references/schedule.md",
    ),
    "brain-record": ("references/projects.md", "references/environment.md",),
    "brain-report": ("references/formats.md", "references/review.md"),
    "brain-start": (),
    "brain-update": ("scripts/compare.py",),
    "brain-vault": (),
    "brain-weekly-review": (),
}

_INLINE = re.compile(r"`+[^`\n]*`+|\[(?P<label>[^\]\n]+)\]\((?P<url><[^>\n]+>|[^()\s]+)\)")
_FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})")


def skills_source_dir() -> Path:
    """Locate shipped agent skills in repo checkouts, editable installs, and installed wheels."""
    here = Path(__file__).resolve()
    candidates = [
        here.parents[2] / ".agents" / "skills",
        here.parents[1] / "skills",
        here.parents[2] / "share" / "second-brain" / "skills",
        Path(sys.prefix) / "share" / "second-brain" / "skills",
    ]
    data_dir = sysconfig.get_path("data")
    if data_dir:
        candidates.append(Path(data_dir) / "share" / "second-brain" / "skills")
    candidates.append(Path(sys.base_prefix) / "share" / "second-brain" / "skills")
    user_base = site.getuserbase()
    if user_base:
        candidates.append(Path(user_base) / "share" / "second-brain" / "skills")
    for candidate in candidates:
        if (candidate / "brain-start" / "SKILL.md").is_file():
            return candidate
    raise FileNotFoundError("Установленные навыки Second Brain не найдены в составе пакета.")


def _inventory() -> dict[str, str]:
    result = {}
    for skill, extras in _SKILLS_INVENTORY.items():
        for name in ("SKILL.md", *extras):
            rel = posixpath.join(SKILLS_PREFIX.rstrip("/"), skill, name)
            result[rel] = rel
    return result


def _rewrite_markdown(data: bytes, source: str, locations: dict[str, str]) -> bytes:
    def rewrite(match: re.Match[str]) -> str:
        target = match.group("url")
        if not target:
            return match[0]
        parts = urlsplit(target.strip("<>"))
        if not parts.path or parts.scheme or parts.netloc or parts.path.startswith("/"):
            return match[0]
        relative = unquote(parts.path)
        original = posixpath.normpath(posixpath.join(posixpath.dirname(source), relative))
        if original in ("README.md", "ROADMAP.md") or original.split("/")[0] == "docs":
            return f"{match['label']} (в документации пакета, `{original}`)"
        if original == "AGENTS.md" or original.split("/")[0] in ("tests", "tools"):
            return f"{match['label']} (в исходниках, `{original}`)"
        if original not in locations:
            raise ValueError(f"{source}: ссылка ведёт за пределы поставки: {target}")
        moved = posixpath.relpath(locations[original], posixpath.dirname(locations[source]))
        if relative.endswith("/"):
            moved += "/"
        if moved == relative:
            return match[0]
        url = urlunsplit(("", "", quote(moved), parts.query, parts.fragment))
        return f"[{match['label']}]({url})"

    lines = []
    fence = None
    for line in data.decode("utf-8").splitlines(keepends=True):
        marker = _FENCE.match(line)
        if marker and fence is None:
            fence = marker[1]
        elif fence:
            if marker and marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = None
        else:
            line = _INLINE.sub(rewrite, line)
        lines.append(line)
    return "".join(lines).encode("utf-8")


def _sha256(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _load_existing_manifest(raw: bytes | None) -> dict[str, str]:
    if raw is None:
        return {}
    doc = json.loads(raw)
    if not isinstance(doc, dict) or doc.get("schema_version") != 1 or not isinstance(doc.get("files"), dict):
        raise ValueError("Повреждён манифест установленных навыков.")
    files: dict[str, str] = {}
    for rel, digest in doc["files"].items():
        if (not re.fullmatch(r"\.agents/skills/brain-[a-z0-9-]+/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*", rel)
                or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)):
            raise ValueError(f"Недопустимый путь или SHA-256 в манифесте навыков: {rel}")
        files[rel] = digest
    return files


def _retired_files(root: Path, previous: dict[str, str], payload: dict[str, bytes]) -> list[tuple[Path, bytes]]:
    """Only retire unchanged files managed by the previous version, even under --force."""
    names = {rel.casefold() for rel in payload}
    retired = []
    for rel in sorted(previous.keys() - payload.keys()):
        if rel.casefold() in names:
            raise storage.ConflictError(f"Пути навыков различаются только регистром: {rel}")
        names.add(rel.casefold())
        path = storage.inside_vault(root, rel)
        if path.is_file():
            before = path.read_bytes()
            if _sha256(before) == previous[rel]:
                retired.append((path, before))
    return retired


def install_skills(root: Path, *, language: str | None = None, force: bool = False) -> dict[str, Any]:
    """Install or safely update bundled `.agents/skills/brain-*`, `AGENTS.md`, and `CLAUDE.md`."""
    if language not in (None, "en", "ru"):
        raise ValueError("Choose English (en) or Russian (ru).")
    root = Path(root).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Хранилище не найдено: {root}")
    locale = language or storage.vault_language(root)
    source_root = skills_source_dir()

    inv = _inventory()
    locations = dict(inv)
    for src, dst in inv.items():
        for orig_parent, inst_parent in zip(PurePosixPath(src).parents, PurePosixPath(dst).parents):
            if str(orig_parent) != ".":
                locations[str(orig_parent)] = str(inst_parent)

    payload: dict[str, bytes] = {}
    manifest_files: dict[str, str] = {}
    source_hashes: dict[str, str] = {}
    for rel in sorted(inv):
        sub_rel = rel[len(SKILLS_PREFIX):]
        src_path = source_root / sub_rel
        if not src_path.is_file() or src_path.is_symlink():
            raise FileNotFoundError(f"Отсутствует файл навыка в пакете: {sub_rel}")
        raw = src_path.read_bytes()
        data = _rewrite_markdown(raw, rel, locations) if rel.endswith(".md") else raw
        payload[rel] = data
        manifest_files[rel] = hashlib.sha256(data).hexdigest()
        if data != raw:
            source_hashes[rel] = hashlib.sha256(raw).hexdigest()

    manifest_bytes = (
        json.dumps(
            {"schema_version": 1, "files": manifest_files, "source_files": source_hashes},
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")

    with storage.write_lock(root):
        manifest_target = storage.inside_vault(root, MANIFEST_PATH)
        manifest_before = manifest_target.read_bytes() if manifest_target.is_file() else None
        previous = _load_existing_manifest(manifest_before)
        retired = _retired_files(root, previous, payload)
        first_install = manifest_before is None
        conflicts = []
        planned: list[tuple[Path, bytes | None, bytes]] = []

        for rel, after in payload.items():
            target = storage.inside_vault(root, rel)
            before = target.read_bytes() if target.is_file() else None
            if before is not None:
                first_install = False
            if before == after:
                continue
            if before is not None and not force:
                expected_prev = previous.get(rel)
                if expected_prev is None or _sha256(before) != expected_prev:
                    conflicts.append(rel)
                    continue
            planned.append((target, before, after))

        if conflicts:
            listed = ", ".join(conflicts[:5])
            extra = f" (ещё {len(conflicts) - 5})" if len(conflicts) > 5 else ""
            raise storage.ConflictError(
                f"Локально изменённые файлы навыков не перезаписаны: {listed}{extra}. "
                "Проверьте изменения или передайте --force."
            )

        # Existing installations may deliberately replace or remove the starter instructions.
        agents_path = storage.inside_vault(root, "AGENTS.md")
        agents_before = agents_path.read_bytes() if agents_path.is_file() else None
        agents_block = vault_starter.instructions(locale)
        upgraded = vault_starter.upgrade(agents_before) if agents_before is not None else None
        if agents_before is None and manifest_before is None:
            planned.append((agents_path, None, agents_block))
        elif upgraded is not None and upgraded != agents_before:
            planned.append((agents_path, agents_before, upgraded))
        elif first_install and agents_before is not None and not (
            b".agents/skills" in agents_before and any(marker in agents_before for marker in (
                b"second-brain", b"second_brain", b"./brain", b".runtime"))
        ):
            nl = b"\r\n" if b"\r\n" in agents_before else b"\n"
            extra_bytes = agents_block.replace(b"\n", nl)
            planned.append((agents_path, agents_before, agents_before + (nl * 2 if agents_before else b"") + extra_bytes))

        claude_path = storage.inside_vault(root, "CLAUDE.md")
        claude_before = claude_path.read_bytes() if claude_path.is_file() else None
        if claude_before is None and manifest_before is None:
            planned.append((claude_path, None, b"@AGENTS.md\n"))
        elif first_install and claude_before is not None and not any(
            line.strip() in (b"@AGENTS.md", b"@./AGENTS.md") for line in claude_before.splitlines()
        ):
            nl = b"\r\n" if b"\r\n" in claude_before else b"\n"
            planned.append((claude_path, claude_before, claude_before + (nl * 2 if claude_before else b"") + b"@AGENTS.md" + nl))

        for target, before, after in planned:
            target.parent.mkdir(parents=True, exist_ok=True)
            storage.replace_bytes(target, before, after)
        for target, original in retired:
            storage.inside_vault(root, target.relative_to(root))
            if not target.is_file() or target.read_bytes() != original:
                raise storage.ConflictError(f"Файл навыка изменился при обновлении: {target}")
            target.unlink()
        if manifest_before != manifest_bytes:
            storage.replace_bytes(manifest_target, manifest_before, manifest_bytes)

    return {
        "vault": str(root),
        "language": locale,
        "skillsCount": len(_SKILLS_INVENTORY),
        "filesManaged": len(payload),
        "filesChanged": len(planned) + len(retired) + int(manifest_before != manifest_bytes),
        "manifest": MANIFEST_PATH,
        "instructionsReview": [name for name, data in (("AGENTS.md", upgraded), ("CLAUDE.md", claude_before))
                               if vault_starter.review_needed(data)],
    }

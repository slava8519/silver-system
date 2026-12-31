"""Install or update bundled Second Brain agent skills directly from the Python package."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from ..core import storage
from . import vault_starter
from .skills_manifest import (
    SKILLS_INVENTORY as SKILLS_INVENTORY,
    SKILLS_PREFIX as SKILLS_PREFIX,
    build_skills_manifest_payload,
    resolve_shared_data_dir,
)


MANIFEST_PATH = ".agents/second-brain-manifest.json"


def skills_source_dir() -> Path:
    """Locate shipped agent skills in repo checkouts, editable installs, and installed wheels."""
    here = Path(__file__).resolve()
    return resolve_shared_data_dir(
        "skills",
        local_candidates=(
            here.parents[2] / ".agents" / "skills",
            here.parents[1] / "skills",
            here.parents[2] / "share" / "second-brain" / "skills",
        ),
        markers=("brain-start/SKILL.md",),
        missing_error="Установленные навыки Second Brain не найдены в составе пакета.",
    )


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

    def _read_skill(rel: str) -> bytes:
        sub_rel = rel[len(SKILLS_PREFIX):]
        src_path = source_root / sub_rel
        if not src_path.is_file() or src_path.is_symlink():
            raise FileNotFoundError(f"Отсутствует файл навыка в пакете: {sub_rel}")
        return src_path.read_bytes()

    payload, _manifest_doc, manifest_bytes = build_skills_manifest_payload(_read_skill)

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
        elif first_install and agents_before is not None and not vault_starter.agents_instructions_linked(agents_before):
            planned.append((agents_path, agents_before, vault_starter.append_instruction_block(agents_before, agents_block)))

        claude_path = storage.inside_vault(root, "CLAUDE.md")
        claude_before = claude_path.read_bytes() if claude_path.is_file() else None
        if claude_before is None and manifest_before is None:
            planned.append((claude_path, None, b"@AGENTS.md\n"))
        elif first_install and claude_before is not None and not vault_starter.claude_instructions_linked(claude_before):
            planned.append((claude_path, claude_before, vault_starter.append_instruction_block(claude_before, b"@AGENTS.md\n")))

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
        "skillsCount": len(SKILLS_INVENTORY),
        "filesManaged": len(payload),
        "filesChanged": len(planned) + len(retired) + int(manifest_before != manifest_bytes),
        "manifest": MANIFEST_PATH,
        "instructionsReview": [name for name, data in (("AGENTS.md", upgraded), ("CLAUDE.md", claude_before))
                               if vault_starter.review_needed(data)],
    }

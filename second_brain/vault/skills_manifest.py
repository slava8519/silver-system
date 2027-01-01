"""Single source of truth for bundled agent skill inventory and Markdown link rewriting."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
import site
import sys
import sysconfig
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import quote, unquote, urlsplit, urlunsplit

SKILLS_PREFIX = ".agents/skills/"

# The release inventory also works in a downloaded source ZIP, without Git.
# Add new public skill files here; drafts in the same directories stay out of releases.
SKILLS_INVENTORY: dict[str, tuple[str, ...]] = {
    "brain-analyze": ("references/incident.md",),
    "brain-ask": ("references/evidence.md",),
    "brain-chat-intake": (),
    "brain-delegate": ("references/handoff.md",),
    "brain-dev": ("references/dev-loop.md",),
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
    "brain-personalize": (
        "references/context-skills.md",
        "references/glossary-triage.md",
        "references/skill-gate.md",
    ),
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
    "brain-record": ("references/projects.md", "references/environment.md"),
    "brain-report": ("references/formats.md", "references/review.md"),
    "brain-start": (),
    "brain-update": ("scripts/compare.py",),
    "brain-vault": (),
    "brain-weekly-review": (),
}

# Inline links as used in the shipped Markdown. Leave fenced examples and quoted
# snippets intact so users can copy the original commands or Markdown syntax.
_INLINE_RE = re.compile(r"`+[^`\n]*`+|\[(?P<label>[^\]\n]+)\]\((?P<url><[^>\n]+>|[^()\s]+)\)")
_FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})")


def skill_inventory() -> dict[str, str]:
    """Map each bundled skill file to its canonical installed vault-relative path."""
    prefix = SKILLS_PREFIX.rstrip("/")
    result: dict[str, str] = {}
    for skill, extras in SKILLS_INVENTORY.items():
        for name in ("SKILL.md", *extras):
            rel = posixpath.join(prefix, skill, name)
            result[rel] = rel
    return result


def skill_locations(inv: Mapping[str, str] | None = None) -> dict[str, str]:
    """Build file and parent-directory location map used for relative link rewriting."""
    sources = skill_inventory() if inv is None else inv
    locations = dict(sources)
    for src, dst in sources.items():
        for orig_parent, inst_parent in zip(PurePosixPath(src).parents, PurePosixPath(dst).parents):
            if str(orig_parent) != ".":
                locations[str(orig_parent)] = str(inst_parent)
    return locations


def rewrite_skill_markdown(data: bytes, source: str, locations: Mapping[str, str]) -> bytes:
    """Rewrite repository-relative Markdown links in bundled skills for vault installation."""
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
            return f"{match['label']} (in package docs, `{original}`)"
        if original == "AGENTS.md" or original.split("/")[0] in ("tests", "tools"):
            return f"{match['label']} (in source repo, `{original}`)"
        if original not in locations:
            raise ValueError(f"{source}: ссылка ведёт за пределы поставки: {target}")
        moved = posixpath.relpath(locations[original], posixpath.dirname(locations[source]))
        if relative.endswith("/"):
            moved += "/"
        if moved == relative:
            return match[0]
        url = urlunsplit(("", "", quote(moved), parts.query, parts.fragment))
        return f"[{match['label']}]({url})"

    lines: list[str] = []
    fence: str | None = None
    for line in data.decode("utf-8").splitlines(keepends=True):
        marker = _FENCE_RE.match(line)
        if marker and fence is None:
            fence = marker[1]
        elif fence:
            if marker and marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = None
        else:
            line = _INLINE_RE.sub(rewrite, line)
        lines.append(line)
    return "".join(lines).encode("utf-8")


def build_skills_manifest_payload(
    read_source: Callable[[str], bytes],
    *,
    inv: Mapping[str, str] | None = None,
) -> tuple[dict[str, bytes], dict[str, Any], bytes]:
    """Build rewritten skill payloads, manifest dict, and canonical UTF-8 manifest JSON bytes."""
    sources = skill_inventory() if inv is None else inv
    locations = skill_locations(sources)
    payload: dict[str, bytes] = {}
    files: dict[str, str] = {}
    source_files: dict[str, str] = {}
    for source in sorted(sources):
        dest = sources[source]
        raw = read_source(source)
        data = rewrite_skill_markdown(raw, source, locations) if source.endswith(".md") else raw
        payload[dest] = data
        files[dest] = hashlib.sha256(data).hexdigest()
        if data != raw:
            source_files[dest] = hashlib.sha256(raw).hexdigest()
    manifest_doc: dict[str, Any] = {
        "schema_version": 1,
        "files": files,
        "source_files": source_files,
    }
    manifest_bytes = (
        json.dumps(manifest_doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    return payload, manifest_doc, manifest_bytes


def resolve_shared_data_dir(
    subdir: str,
    *,
    local_candidates: Sequence[Path],
    markers: Sequence[str],
    fallback: Path | None = None,
    missing_error: str | None = None,
) -> Path:
    """Locate a shipped `share/second-brain/<subdir>` directory across checkouts and installs."""
    candidates = list(local_candidates)
    candidates.append(Path(sys.prefix) / "share" / "second-brain" / subdir)
    data_dir = sysconfig.get_path("data")
    if data_dir:
        candidates.append(Path(data_dir) / "share" / "second-brain" / subdir)
    candidates.append(Path(sys.base_prefix) / "share" / "second-brain" / subdir)
    user_base = site.getuserbase()
    if user_base:
        candidates.append(Path(user_base) / "share" / "second-brain" / subdir)
    for candidate in candidates:
        if any((candidate / marker).is_file() for marker in markers):
            return candidate
    if fallback is not None:
        return fallback
    raise FileNotFoundError(missing_error or f"Shared data directory not found: {subdir}")

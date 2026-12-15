"""Storage and visibility of original citations shared by Inbox and evidence readers."""

from __future__ import annotations

import io
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from . import state_store, storage
from .markers import format_marker, parse_markup


VISIBILITY = {"shared": "Общее", "personal": "Личное"}

BATCH_MARKER = "<!-- inbox-batch: "
_PRIVATE_ROW = re.compile(rf" · {VISIBILITY['personal']} · строка ([0-9]+) — (.*)$")


def private_excerpts(previous: bytes | None, jobs: Mapping[str, dict[str, Any]]) -> dict[int, list[str]]:
    """Compare rendered Markdown for manual selections and raw journal actions alike."""
    protected: dict[int, list[str]] = {}
    for row in (previous or b"").decode("utf-8").splitlines():
        match = _PRIVATE_ROW.search(row)
        if match:
            protected.setdefault(int(match[1]), []).append(match[2])
    for job in jobs.values():
        for action in job["actions"]:
            if action.get("personal") or action.get("visibility", "shared") != "shared":
                protected.setdefault(action["line"], []).append(storage.markdown_label(action["quote"]))
    return protected


def receipt_path(root: Path, source_id: str) -> Path:
    return storage.inside_vault(root, Path("Sources/Processed") / (source_id + ".md"))


def receipt_bytes(path: Path, source_id: str) -> bytes | None:
    if not path.exists():
        return None
    data = path.read_bytes()
    with io.BytesIO(data) as stream:
        if not storage.frontmatter_start(stream.readline()):
            raise storage.ConflictError("У существующего разбора изменилась шапка.")
        ids = []
        for raw in stream:
            line = raw.rstrip(b"\r\n")
            if line == b"---":
                break
            if line.startswith(b"source_id:"):
                ids.append(storage.parse_scalar(line.partition(b":")[2].decode("utf-8")))
        else:
            raise storage.ConflictError("У существующего разбора изменилась шапка.")
    if ids != [source_id]:
        raise storage.ConflictError("Существующий разбор указывает на другой источник.")
    return data


def load_receipt_state(root: Path | None, digest: str | None) -> dict[str, Any] | None:
    if root is None or not digest:
        return None
    data = state_store.read_state(Path(root), "receipt", digest)
    if data is None:
        return None
    if not isinstance(data, dict):
        raise storage.ConflictError("Повреждён файл состояния разбора.")
    return dict(data)


def journal_rows(
    previous: bytes | None, digest: str, *, root: Path | None = None,
) -> list[tuple[dict[str, Any], bytes]]:
    """Merge old and new storage without recomputing a legacy answer's original bytes."""
    legacy_rows = []
    if previous and BATCH_MARKER.encode() in previous:
        try:
            for row in previous.splitlines():
                if not row.startswith(BATCH_MARKER.encode()):
                    continue
                event = parse_markup(row.decode("utf-8"), BATCH_MARKER)
                legacy_rows.append((event, row))
        except (ValueError, UnicodeDecodeError) as error:
            raise storage.ConflictError("Повреждены служебные строки разбора. Сверьте файл разбора в Obsidian.") from error
    state_rows = []
    state_data = load_receipt_state(root, digest)
    if state_data is not None and "events" in state_data:
        raw_events = state_data["events"]
        if not isinstance(raw_events, list):
            raise storage.ConflictError("Повреждены служебные строки разбора. Сверьте файл разбора в Obsidian.")
        for event in raw_events:
            if not isinstance(event, dict):
                raise storage.ConflictError("Повреждены служебные строки разбора. Сверьте файл разбора в Obsidian.")
            state_rows.append((event, format_marker(BATCH_MARKER, event).encode("utf-8")))
    if legacy_rows and state_rows and len(state_rows) >= len(legacy_rows):
        if [ev for ev, _ in state_rows[:len(legacy_rows)]] == [ev for ev, _ in legacy_rows]:
            event_rows = state_rows
        else:
            event_rows = [*legacy_rows, *state_rows]
    else:
        event_rows = [*legacy_rows, *state_rows]
    return event_rows


def quotes_overlap(text: str, quote: str, restricted: str) -> bool:
    """Only unambiguously disjoint excerpts on a mixed line may be shared."""
    first, second = text.find(quote), text.find(restricted)
    if not quote or not restricted or first < 0 or second < 0:
        return True
    while first >= 0 and second >= 0:
        if first + len(quote) <= second:
            first = text.find(quote, first + 1)
        elif second + len(restricted) <= first:
            second = text.find(restricted, second + 1)
        else:
            return True
    return False


def require_public_quote(
    protected: Mapping[int, Sequence[str]], line: int, quote: str, text: str | None,
) -> None:
    for excerpt in protected.get(line, ()):
        if text is None or quotes_overlap(storage.markdown_label(text), storage.markdown_label(quote), excerpt):
            raise storage.ConflictError("Личную цитату нельзя использовать в общей записи.")


def require_shared_original(
    root: Path, digest: str, line: int, quote: str, text: str, *, cache: dict[Path, Any] | None = None,
) -> None:
    """Check all visibility decisions, including unfinished batches, before publishing a citation."""
    key = root / (digest + "\0private-excerpts")
    protected = cache.get(key) if cache is not None else None
    if protected is None:
        raw = receipt_bytes(receipt_path(root, digest), digest)
        rows = journal_rows(raw, digest, root=root)
        jobs: dict[str, dict[str, Any]] = {}
        for event, _ in rows:
            if event.get("op") == "begin":
                actions = event.get("actions")
                if not isinstance(actions, list) or not all(
                    isinstance(a, dict) and type(a.get("line")) is int and isinstance(a.get("quote"), str)
                    for a in actions
                ):
                    raise storage.ConflictError("Повреждён файл состояния разбора.")
                jobs[str(len(jobs))] = event
            elif event.get("op") not in ("step", "end", "clarify", "correct"):
                raise storage.ConflictError("Повреждён файл состояния разбора.")
        protected = private_excerpts(raw, jobs)
        if cache is not None:
            cache[key] = protected
    require_public_quote(protected, line, quote, text)

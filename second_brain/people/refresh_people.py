"""Record observed edits of existing shared person facts during a vault refresh."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from ..core import entry_matcher, state_store, storage
from ..core.originals import original_line
from . import people
from .contracts import RefreshPeopleResult


def refresh_people(root: Path) -> dict[str, Any]:
    """The caller holds the vault write lock. Personal facts stay outside this pass."""
    directory = people.People(root)
    result: RefreshPeopleResult = {"examined": 0, "changed": 0, "historyAdded": 0, "issues": []}
    seen: dict[str, str] = {}
    pending: dict[str, tuple[Path, storage.Record, list[dict[str, Any]]]] = {}
    for path in directory.paths():
        relative = path.relative_to(directory.root).as_posix()
        try:
            raw = path.read_bytes()
            record, _ = storage.parse_record(path, raw, kinds={"person"})
            result["examined"] += 1
            identifier = record["id"]
            if identifier in seen:
                pending.pop(identifier, None)
                result["issues"].append({"path": relative, "reason": "ID человека совпадает с " + seen[identifier]})
                continue
            seen[identifier] = relative
            observed = []
            for fact in people.parse_facts(record, root=directory.root).values():
                if fact["visibility"] != "shared" or not fact["editedInFile"]:
                    continue
                try:
                    proof = original_line(directory.root, fact["sourceId"], fact["line"])
                    if proof["path"] != fact["sourcePath"] or fact["quote"] not in proof["text"]:
                        raise ValueError("Цитата изменилась.")
                except (ValueError, OSError):
                    result["issues"].append({"path": relative, "reason":
                        f"Проверьте исходную цитату факта в строке {fact['cardLine']}."})
                    continue
                observed.append(fact)
            if observed:
                # Verify that this person's ID is unique before committing the state update.
                pending[identifier] = path, record, observed
        except storage.UnmanagedMarkdown:
            continue
        except (ValueError, OSError):
            result["issues"].append({"path": relative, "reason": "Проверьте структуру карточки человека."})

    for identifier, (path, record, observed) in pending.items():
        try:
            state_facts = people.load_state_facts(directory.root, record)
            for fact in observed:
                entry = dict(state_facts.get(fact["id"]) or {k: fact[k] for k in people.FACT_FIELDS})
                versions = list(entry.get("versions", []))
                versions.append({"action": "observed", "text": fact["text"]})
                entry["versions"] = versions
                entry["textSnapshot"] = fact["text"]
                entry["textDigest"] = entry_matcher.text_digest(fact["text"])
                state_facts[fact["id"]] = entry
            s_path, s_before, s_after = state_store.prepare_domains(
                directory.root, "person", identifier, {"facts": state_facts}
            )
            if s_after != s_before:
                storage.publish_transaction(directory.root, [(s_path, s_before, s_after, None)])
        except (ValueError, OSError):
            result["issues"].append({"path": path.relative_to(directory.root).as_posix(),
                                     "reason": "Не удалось сохранить историю. Перечитайте карточку человека."})
            continue
        result["changed"] += 1
        result["historyAdded"] += len(observed)
        result.setdefault("example", {"id": identifier, "path": path.relative_to(directory.root).as_posix()})
    return cast("dict[str, Any]", result)

"""Read-only decisions derived from the current direction's intake instructions."""

from __future__ import annotations

from pathlib import Path
import re

from .routing import Routing


_ZERO = re.compile(r"(?<![\w.,])(?:0(?:[.,]0+)?\s*%?|нол[ья]|нул[ья]|нулев\w*|zero)\b")
_EMPTY = re.compile(r"пуст\w* (?:строк|пол|оценк)|без (?:фактов|сведений|свидетельств) о начале|"
                    r"нет (?:фактов|сведений|свидетельств) о начале|no evidence of (?:a )?start|empty (?:row|field)")
_ALLOW = re.compile(r"\b(?:допустимо|разрешено|можно|ставь|поставь|укажи|запиши|allowed|may set)\b")
_DENY = re.compile(r"\b(?:не|нельзя|запре\w*|недопустимо|отмен\w*|никогда|never|not|forbidden)\b")


def zero_estimate_permission(root: Path, direction: str) -> str | None:
    """Return the rule revision only for an unambiguous opt-in. Never use text in a source as policy."""
    routing = Routing(root)
    rule = routing.rule(routing.direction(direction))
    if rule.get("error") or not rule.get("revision") or "event" not in rule["project_fields"]:
        return None
    instructions = " ".join(rule["instructions"].casefold().replace("ё", "е").split())
    clauses = [s for s in re.split(r"[.!?;\n]", instructions) if _ZERO.search(s)]
    if not clauses or any(_DENY.search(s) or not _ALLOW.search(s) or not _EMPTY.search(s) for s in clauses):
        return None
    return str(rule["revision"])

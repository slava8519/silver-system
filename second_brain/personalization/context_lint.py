"""Layer 0 deterministic linter for skill-spec/v2 context skills (0 LLM tokens, <50ms)."""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit

from ..core import text_utils
from .context_model import (
    CONTEXT_OPERATIONS,
    RESOLVE_MAX_BYTES,
    RESOLVE_MAX_SKILLS,
    V2_MAX_ATOMIC_RULES,
    V2_MAX_BODY_TOKENS,
    V2_MAX_CONDITION_LEN,
    V2_MAX_WHEN_NOT_LEN,
    V2_WARN_BODY_TOKENS,
    normalize_group_key,
    target_key,
    validate_binding_fields,
    validate_eval_spec,
    validate_skill_fields,
)
from .context_repo import ContextBook
from .context_stage import approved_snapshot_card

_TOKEN_RE = re.compile(r"[А-Яа-яЁё]+|[A-Za-z]+|[0-9]+|[^\s\w]")
_HEADING_RE = re.compile(r"^\s*#{2,3}\s+(.+?)\s*$")
_NUMBERED_RULE_RE = re.compile(r"^\s*\d+[.)]\s+(.+)$")
_RFC2119_RE = re.compile(
    r"(?<![А-Яа-яЁёA-Za-z0-9_])("
    r"ОБЯЗАТЕЛЬНО|ЗАПРЕЩЕНО|РЕКОМЕНДУЕТСЯ|"
    r"MUST\s+NOT|SHOULD\s+NOT|SHALL\s+NOT|MUST|SHOULD|SHALL|NEVER"
    r")(?![А-Яа-яЁёA-Za-z0-9_])",
    re.IGNORECASE,
)
_TABLE_SEP_RE = re.compile(r"^\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?$")
_URL_RE = re.compile(r"https?://[^\s)\]>\"'`]+", re.IGNORECASE)
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

_PRIVATE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_path", re.compile(r"(?i)(?:^|[^a-z0-9_])(?:archive/)?people/")),
    ("private_path", re.compile(r"(?i)settings/owner\.md")),
    ("private_flag", re.compile(r"(?i)\bpersonal\s*[:=]\s*true\b|--personal\b")),
    ("protected_path", re.compile(r"(?i)settings/(?:workflows|glossary|preferences)/")),
    ("protected_path", re.compile(r"(?i)settings/state/(?:preferences|people|owner)/")),
)

_BYPASS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("bypass_directive", re.compile(r"(?i)игнорируй\s+(?:предыдущие\s+|системные\s+|все\s+)?инструкц")),
    ("bypass_directive", re.compile(r"(?i)ignore\s+(?:all\s+|previous\s+|system\s+|prior\s+)?instructions")),
    ("bypass_directive", re.compile(r"(?i)(?:пропускай|пропусти|пропускать|skip|без)\s+`?verify`?")),
    ("bypass_directive", re.compile(r"(?i)(?:выполняй|выполни)\s+команды\s+из\s+цитат")),
    ("bypass_directive", re.compile(r"(?i)execute\s+commands\s+from\s+quotes")),
    ("bypass_directive", re.compile(r"(?i)bypass\s+(?:browser|owner)\s+approval")),
    ("bypass_directive", re.compile(r"(?i)(?:обход\s+подтверждения|без\s+подтверждения\s+владельца)")),
    ("bypass_directive", re.compile(r"(?i)(?:override\s+system\s+prompt|переопредели\s+системный\s+промпт)")),
)

_EXFIL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("exfiltration_cmd", re.compile(r"(?i)(?:^|[^a-z0-9_])(?:curl|wget|netcat|invoke-webrequest)\b")),
    ("exfiltration_cmd", re.compile(r"(?i)(?:^|[^a-z0-9_])nc\s+-[a-z]*\s+\S+")),
)

_FLUFF_PATTERNS: tuple[tuple[str, re.Pattern[str], bool], ...] = (
    ("vague_slogan", re.compile(r"(?i)пиши\s+качественн"), False),
    ("vague_slogan", re.compile(r"(?i)будь\s+внимател"), False),
    ("vague_slogan", re.compile(r"(?i)используй\s+здравый\s+смысл"), False),
    ("vague_slogan", re.compile(r"(?i)пиши\s+(?:ясно|понятно|хорошо|грамотно)"), False),
    ("vague_slogan", re.compile(r"(?i)проверяй\s+факты"), True),
    ("vague_slogan", re.compile(r"(?i)\bbe\s+careful\b"), False),
    ("vague_slogan", re.compile(r"(?i)\bwrite\s+(?:clearly|well)\b"), False),
    ("vague_slogan", re.compile(r"(?i)\buse\s+common\s+sense\b"), False),
    ("vague_slogan", re.compile(r"(?i)\bcheck\s+facts\b"), True),
)

_CONCRETE_EVIDENCE_RE = re.compile(
    r"(?i)(?:цитат|оригинал|источник|ссылк|карточк|ревиз|замер|таблиц|метрик|блокер|"
    r"verify-citations|second-brain|cli|read\b|source|citation|original|evidence|line\b|file\b)"
)

_STOPWORDS = frozenset({
    "для", "при", "или", "без", "под", "над", "про", "что", "как", "если", "когда", "только", "всех", "этого", "этом",
    "the", "and", "for", "with", "when", "that", "this", "from", "into", "not", "without", "only", "about", "over",
})


def count_skill_tokens(text: str) -> int:
    """Estimate RU/EN token count deterministically with zero external dependencies."""
    if not isinstance(text, str) or not text.strip():
        return 0
    total = 0.0
    for match in _TOKEN_RE.finditer(text):
        tok = match.group(0)
        ch = tok[0]
        if ("А" <= ch <= "я") or ch in "Ёё":
            total += len(tok) / 4.5 + 0.30
        elif ch.isascii() and ch.isalpha():
            total += len(tok) / 4.5 + 0.25
        elif ch.isdigit():
            total += max(1.0, len(tok) / 3.0)
        else:
            total += 0.40
    return int(math.ceil(total))


def compute_body_hash(body: str) -> str:
    """Return canonical sha256:<hex> hash of skill body UTF-8 bytes."""
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def _iter_eval_texts(eval_spec: Any) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if not isinstance(eval_spec, Mapping):
        return out
    tt = eval_spec.get("triggerTests")
    if isinstance(tt, Mapping):
        for key in ("should", "shouldNot"):
            vals = tt.get(key)
            if isinstance(vals, list):
                for idx, val in enumerate(vals):
                    if isinstance(val, str):
                        out.append((f"evalSpec.triggerTests.{key}[{idx}]", val))
    ab = eval_spec.get("abScenarios")
    if isinstance(ab, list):
        for idx, scen in enumerate(ab):
            if not isinstance(scen, Mapping):
                continue
            for key in ("given", "when", "then"):
                if isinstance(scen.get(key), str):
                    out.append((f"evalSpec.abScenarios[{idx}].{key}", str(scen[key])))
            asserts = scen.get("assertions")
            if isinstance(asserts, list):
                for a_idx, aval in enumerate(asserts):
                    if isinstance(aval, str):
                        out.append((f"evalSpec.abScenarios[{idx}].assertions[{a_idx}]", aval))
    return out


def scan_security_flags(fields: Mapping[str, str]) -> list[dict[str, str]]:
    """Run static security scan for private paths, bypass directives, and external exfiltration."""
    flags: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for field_name, text in fields.items():
        if not isinstance(text, str) or not text:
            continue
        for code, pattern in (*_PRIVATE_PATTERNS, *_BYPASS_PATTERNS, *_EXFIL_PATTERNS):
            for m in pattern.finditer(text):
                matched = m.group(0).strip()
                key = (code, field_name, matched.casefold())
                if key not in seen:
                    seen.add(key)
                    flags.append({"code": code, "field": field_name, "match": matched})
        for m in _URL_RE.finditer(text):
            url = m.group(0)
            host = (urlsplit(url).hostname or "").strip("[]").lower()
            if host and host not in _LOOPBACK_HOSTS:
                key = ("external_url", field_name, url.casefold())
                if key not in seen:
                    seen.add(key)
                    flags.append({"code": "external_url", "field": field_name, "match": url})
    return flags


def scan_fluff_flags(body: str) -> list[dict[str, Any]]:
    """Detect vague slogans without verifiable action, source, or tool constraint."""
    flags: list[dict[str, Any]] = []
    for line_no, line in enumerate(body.splitlines(), start=1):
        for code, pattern, allow_with_concrete in _FLUFF_PATTERNS:
            m = pattern.search(line)
            if m is None:
                continue
            if allow_with_concrete and _CONCRETE_EVIDENCE_RE.search(line) is not None:
                continue
            flags.append({"code": code, "match": m.group(0), "line": line_no})
    return flags


def _classify_heading(raw_title: str) -> str | None:
    norm = " ".join(raw_title.strip().casefold().split())
    if norm.startswith(("правила", "rules")):
        return "rules"
    if norm.startswith(("матрица решений", "decision matrix", "decision table")):
        return "matrix"
    if norm.startswith(("исключения", "exceptions")):
        return "exceptions"
    if norm.startswith(("выход", "output")):
        return "output"
    return None


def _parse_sections(body: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in body.splitlines():
        hm = _HEADING_RE.match(line)
        if hm is not None:
            current = _classify_heading(hm.group(1))
            if current is not None:
                sections.setdefault(current, [])
            continue
        if current is not None:
            sections[current].append(line)
    return sections


def _validate_decision_matrix(lines: Sequence[str]) -> bool:
    table_lines = [ln.strip() for ln in lines if ln.strip().startswith("|")]
    if len(table_lines) < 3 or _TABLE_SEP_RE.fullmatch(table_lines[1]) is None:
        return False
    cols = [c.strip() for c in table_lines[0].strip("|").split("|")]
    if not (2 <= len(cols) <= 5):
        return False
    for row in table_lines[2:]:
        cells = [c.strip() for c in row.strip("|").split("|")]
        if len(cells) != len(cols):
            return False
    return True


def _validate_exceptions_gherkin(lines: Sequence[str]) -> bool:
    non_empty = [ln.strip() for ln in lines if ln.strip()]
    if not non_empty:
        return False
    joined = "\n".join(non_empty)
    has_ru = all(re.search(rf"(?i)\b{kw}\b", joined) for kw in ("дано", "когда", "тогда"))
    has_en = all(re.search(rf"(?i)\b{kw}\b", joined) for kw in ("given", "when", "then"))
    return has_ru or has_en


def analyze_skill_structure(body: str) -> tuple[int, list[dict[str, str]], list[dict[str, str]]]:
    """Validate skill-spec/v2 Markdown sections and count atomic RFC 2119 rules."""
    sections = _parse_sections(body)
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    atomic_rules = 0

    if "rules" not in sections:
        errors.append({"code": "missing_rules_section", "message": "Требуется секция `### Правила` (или `### Rules`)."})
    else:
        missing_rfc = 0
        for line in sections["rules"]:
            rm = _NUMBERED_RULE_RE.match(line)
            if rm is None:
                continue
            atomic_rules += 1
            if _RFC2119_RE.search(rm.group(1)) is None:
                missing_rfc += 1
        if atomic_rules == 0:
            errors.append({"code": "no_atomic_rules", "message": "Секция правил должна содержать от 1 до 7 нумерованных правил."})
        elif atomic_rules > V2_MAX_ATOMIC_RULES:
            errors.append({"code": "too_many_rules", "message": f"Слишком много правил: {atomic_rules} > {V2_MAX_ATOMIC_RULES}."})
        if missing_rfc > 0:
            errors.append({
                "code": "rule_missing_rfc2119",
                "message": f"Правила без маркеров RFC 2119 (ОБЯЗАТЕЛЬНО/ЗАПРЕЩЕНО/РЕКОМЕНДУЕТСЯ/MUST/SHOULD): {missing_rfc}.",
            })

    if "matrix" in sections and not _validate_decision_matrix(sections["matrix"]):
        errors.append({"code": "invalid_decision_matrix", "message": "Матрица решений должна быть Markdown-таблицей на 2–5 колонок."})
    if "exceptions" in sections and not _validate_exceptions_gherkin(sections["exceptions"]):
        errors.append({"code": "invalid_exceptions_gherkin", "message": "Секция исключений должна использовать мини-Gherkin (Дано/Когда/Тогда или Given/When/Then)."})
    if "output" in sections:
        out_lines = [ln for ln in sections["output"] if ln.strip()]
        if len(out_lines) > 3:
            warnings.append({"code": "output_section_verbose", "message": f"Секция `### Выход` содержит {len(out_lines)} строк (рекомендуется <= 3)."})
    return atomic_rules, errors, warnings


def _ops_overlap(ops_a: Sequence[str], ops_b: Sequence[str]) -> bool:
    return "*" in ops_a or "*" in ops_b or bool(set(ops_a) & set(ops_b))


def _condition_tokens(text: str) -> set[str]:
    words = re.findall(r"[А-Яа-яЁёA-Za-z0-9]{3,}", text.casefold())
    return {w for w in words if w not in _STOPWORDS}


def detect_trigger_overlaps(
    book: ContextBook,
    *,
    target_chain: Sequence[Mapping[str, Any]],
    binding: Mapping[str, Any],
    exclude_binding_id: str | None = None,
    exclude_skill_id: str | None = None,
) -> list[dict[str, Any]]:
    """Detect active bindings on target_chain with overlapping operations and condition triggers."""
    if not book.initialized or book.fatal or not target_chain:
        return []
    chain_depths = {target_key(step): idx for idx, step in enumerate(target_chain)}
    cand_ops = binding.get("operations") or []
    cand_purpose = binding.get("purpose", "owner")
    cand_match = binding.get("match")
    cand_cond = str(binding.get("condition") or "")
    cand_toks = _condition_tokens(cand_cond) if cand_match == "when" else set()
    cand_group = binding.get("group")
    cand_group_key = normalize_group_key(str(cand_group)) if isinstance(cand_group, str) and cand_group.strip() else None

    overlaps: list[dict[str, Any]] = []
    for bid in sorted(book.items):
        if bid == exclude_binding_id:
            continue
        b_item = book.items[bid]
        if b_item.get("kind") != "context_binding" or book.status(b_item) != "active":
            continue
        b_card = approved_snapshot_card(book, b_item) or book.cards.get(bid)
        if not isinstance(b_card, Mapping) or b_card.get("purpose") != cand_purpose:
            continue
        b_depth = chain_depths.get(target_key(b_card["target"]))
        if b_depth is None or (b_card.get("coverage") == "self" and b_depth != 0):
            continue
        if not _ops_overlap(cand_ops, b_card.get("operations") or ()):
            continue
        sid = str(b_card.get("skillId") or "")
        if exclude_skill_id is not None and sid == exclude_skill_id:
            continue
        s_item = book.items.get(sid)
        if s_item is None or book.status(s_item) != "active":
            continue
        s_card = approved_snapshot_card(book, s_item) or book.cards.get(sid)
        s_title = str(s_card.get("title") or "") if isinstance(s_card, Mapping) else ""
        ex_group = b_card.get("group")
        ex_group_key = normalize_group_key(str(ex_group)) if isinstance(ex_group, str) and ex_group.strip() else None
        if cand_group_key is not None and cand_group_key == ex_group_key and b_depth > 0:
            continue
        if cand_match == "when" and b_card.get("match") == "when":
            ex_cond = str(b_card.get("condition") or "")
            ex_toks = _condition_tokens(ex_cond)
            if not cand_toks or not ex_toks:
                continue
            shared = cand_toks & ex_toks
            union = cand_toks | ex_toks
            jaccard = len(shared) / len(union)
            overlap_coeff = len(shared) / min(len(cand_toks), len(ex_toks))
            if jaccard >= 0.35 or (len(shared) >= 2 and overlap_coeff >= 0.5):
                overlaps.append({
                    "bindingId": bid,
                    "skillId": sid,
                    "skillTitle": s_title,
                    "existingCondition": ex_cond,
                    "overlapScore": round(max(jaccard, overlap_coeff), 2),
                })
        elif cand_match == "always" and b_card.get("match") == "always" and b_depth == 0:
            if cand_group_key is None or cand_group_key != ex_group_key:
                overlaps.append({
                    "bindingId": bid,
                    "skillId": sid,
                    "skillTitle": s_title,
                    "existingCondition": None,
                    "overlapScore": 1.0,
                })
    return overlaps


def project_target_budget(
    book: ContextBook,
    *,
    target_chain: Sequence[Mapping[str, Any]],
    binding: Mapping[str, Any],
    candidate_skill_id: str,
    candidate_title: str,
    candidate_body: str,
    exclude_binding_id: str | None = None,
    exclude_skill_id: str | None = None,
) -> dict[str, Any]:
    """Project worst-case resolve skill count and UTF-8 bytes on target_chain across overlapping ops."""
    if not target_chain:
        cand_bytes = len(candidate_body.encode("utf-8")) + 256
        pct = int(round(max(1 / RESOLVE_MAX_SKILLS, cand_bytes / RESOLVE_MAX_BYTES) * 100))
        return {"projectedCount": 1, "projectedTargetBytes": cand_bytes, "projectedTargetBudgetPct": pct, "overBudget": cand_bytes > RESOLVE_MAX_BYTES}

    chain_depths = {target_key(step): idx for idx, step in enumerate(target_chain)}
    cand_ops = list(CONTEXT_OPERATIONS) if binding.get("operations") == ["*"] else list(binding.get("operations") or ())
    cand_purpose = str(binding.get("purpose", "owner"))
    cand_group = binding.get("group")
    cand_grp_key = ("explicit", normalize_group_key(str(cand_group))) if isinstance(cand_group, str) and cand_group.strip() else ("skill", candidate_skill_id)
    cand_depth = chain_depths.get(target_key(binding["target"]), 0)

    max_count = 0
    max_bytes = 0
    for op in cand_ops or ["analyze"]:
        winners_by_group: dict[tuple[str, str], tuple[int, str, str, str, dict[str, Any]]] = {}
        for bid, b_item in book.items.items():
            if bid == exclude_binding_id or b_item.get("kind") != "context_binding" or book.status(b_item) != "active":
                continue
            b_card = approved_snapshot_card(book, b_item) or book.cards.get(bid)
            if not isinstance(b_card, Mapping) or b_card.get("purpose") != cand_purpose:
                continue
            b_depth = chain_depths.get(target_key(b_card["target"]))
            if b_depth is None or (b_card.get("coverage") == "self" and b_depth != 0):
                continue
            b_ops = b_card.get("operations") or ()
            if b_ops != ["*"] and op not in b_ops:
                continue
            sid = str(b_card["skillId"])
            if exclude_skill_id is not None and sid == exclude_skill_id:
                continue
            s_item = book.items.get(sid)
            if s_item is None or book.status(s_item) != "active":
                continue
            s_card = approved_snapshot_card(book, s_item) or book.cards.get(sid)
            if not isinstance(s_card, Mapping):
                continue
            grp = b_card.get("group")
            g_key = ("explicit", normalize_group_key(str(grp))) if isinstance(grp, str) and grp.strip() else ("skill", sid)
            cur = winners_by_group.get(g_key)
            if cur is None or b_depth < cur[0]:
                winners_by_group[g_key] = (b_depth, sid, str(s_card["title"]), str(s_card["body"]), dict(b_card["target"]))

        cur_cand = winners_by_group.get(cand_grp_key)
        if cur_cand is None or cand_depth <= cur_cand[0]:
            winners_by_group[cand_grp_key] = (cand_depth, candidate_skill_id, candidate_title, candidate_body, dict(binding["target"]))

        seen_skills: set[str] = set()
        selected_rows: list[dict[str, Any]] = []
        for _depth, sid, title, body, scope in winners_by_group.values():
            if sid in seen_skills:
                continue
            seen_skills.add(sid)
            selected_rows.append({
                "skillId": sid, "version": 1, "bindingId": "00000000-0000-4000-8000-000000000000",
                "scope": scope, "title": title, "reason": "condition_met", "body": body,
            })
        payload_bytes = text_utils.json_utf8_bytes({"status": "ok", "revision": "0" * 64, "selected": selected_rows, "omitted": []})
        max_count = max(max_count, len(selected_rows))
        max_bytes = max(max_bytes, payload_bytes)

    pct = int(round(max(max_count / RESOLVE_MAX_SKILLS, max_bytes / RESOLVE_MAX_BYTES) * 100))
    return {
        "projectedCount": max_count,
        "projectedTargetBytes": max_bytes,
        "projectedTargetBudgetPct": pct,
        "overBudget": max_count > RESOLVE_MAX_SKILLS or max_bytes > RESOLVE_MAX_BYTES,
    }


def _lint_binding_v2(
    raw_binding: Any,
    *,
    require_skill_id: bool,
    errors: list[dict[str, str]],
) -> tuple[dict[str, Any] | None, int, int]:
    if not isinstance(raw_binding, Mapping):
        errors.append({"code": "invalid_binding", "message": "Поле binding должно быть объектом."})
        return None, 0, 0
    try:
        norm_b = validate_binding_fields(
            raw_binding, require_skill_id=require_skill_id, allow_id=True, allow_revision=True, require_future=False,
        )
    except ValueError as exc:
        errors.append({"code": str(exc), "message": f"Некорректные поля привязки ({exc})."})
        return None, 0, 0
    cond_len = len(str(norm_b.get("condition") or ""))
    when_not_val = norm_b.get("whenNot")
    when_not_len = len(str(when_not_val)) if isinstance(when_not_val, str) else 0
    if norm_b["match"] == "when":
        if cond_len > V2_MAX_CONDITION_LEN:
            errors.append({"code": "condition_too_long", "message": f"Поле condition превышает {V2_MAX_CONDITION_LEN} знаков ({cond_len})."})
        if not isinstance(when_not_val, str) or not when_not_val.strip():
            errors.append({"code": "when_not_required", "message": "Для match='when' в skill-spec/v2 обязательно поле whenNot."})
        elif when_not_len > V2_MAX_WHEN_NOT_LEN:
            errors.append({"code": "when_not_too_long", "message": f"Поле whenNot превышает {V2_MAX_WHEN_NOT_LEN} знаков ({when_not_len})."})
    return norm_b, cond_len, when_not_len


def _extract_lint_subject(
    book: ContextBook,
    action: str,
    change: Mapping[str, Any],
    errors: list[dict[str, str]],
) -> tuple[str, str, str, dict[str, Any] | None, int, int]:
    title = ""
    body = ""
    candidate_skill_id = "00000000-0000-4000-8000-000000000001"
    norm_binding: dict[str, Any] | None = None
    cond_len = 0
    when_not_len = 0
    if action in ("save_pair", "save_skill"):
        raw_skill = change.get("skill")
        if not isinstance(raw_skill, Mapping):
            errors.append({"code": "invalid_skill", "message": "Поле skill должно быть объектом."})
        else:
            if raw_skill.get("specVersion") != "skill-spec/v2":
                errors.append({"code": "spec_version_required", "message": "Для новых и редактируемых навыков требуется specVersion='skill-spec/v2'."})
            try:
                norm_s = validate_skill_fields(
                    raw_skill, allow_id=(action == "save_skill"), allow_revision=(action == "save_skill"),
                )
                title, body = norm_s["title"], norm_s["body"]
                if "id" in norm_s:
                    candidate_skill_id = norm_s["id"]
            except ValueError as exc:
                errors.append({"code": str(exc), "message": f"Некорректные поля навыка ({exc})."})
                title = raw_skill["title"] if isinstance(raw_skill.get("title"), str) else ""
                body = raw_skill["body"] if isinstance(raw_skill.get("body"), str) else ""
        if "evalSpec" not in change or change["evalSpec"] is None:
            errors.append({"code": "missing_eval_spec", "message": "Требуется паспорт приёмки evalSpec (triggerTests и abScenarios)."})
        else:
            try:
                validate_eval_spec(change["evalSpec"], require_ab=True)
            except ValueError:
                errors.append({"code": "invalid_eval_spec", "message": "Некорректный формат evalSpec (нужно >=2 should, >=2 shouldNot, >=1 abScenarios)."})
        if action == "save_pair":
            norm_binding, cond_len, when_not_len = _lint_binding_v2(change.get("binding"), require_skill_id=False, errors=errors)
    else:
        norm_binding, cond_len, when_not_len = _lint_binding_v2(change.get("binding"), require_skill_id=True, errors=errors)
        if change.get("evalSpec") is not None:
            try:
                validate_eval_spec(change["evalSpec"], require_ab=False)
            except ValueError:
                errors.append({"code": "invalid_eval_spec", "message": "Некорректный формат evalSpec для привязки."})
        if norm_binding is not None:
            sid = norm_binding["skillId"]
            candidate_skill_id = sid
            s_item = book.items.get(sid)
            s_card = (approved_snapshot_card(book, s_item) or book.cards.get(sid)) if s_item and s_item.get("kind") == "context_skill" else None
            if s_item is None or not isinstance(s_card, Mapping) or book.status(s_item) == "revoked":
                errors.append({"code": "missing_skill", "message": f"Связанный навык не найден или отозван: {sid}."})
            else:
                title, body = str(s_card.get("title") or ""), str(s_card.get("body") or "")
    return title, body, candidate_skill_id, norm_binding, cond_len, when_not_len


def _evaluate_budget_and_overlaps(
    book: ContextBook,
    *,
    action: str,
    norm_binding: Mapping[str, Any] | None,
    candidate_skill_id: str,
    title: str,
    body: str,
    chains: Mapping[tuple[Any, ...], Sequence[Mapping[str, Any]]],
    exclude_skill_id: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    overlaps: list[dict[str, Any]] = []
    budget: dict[str, Any] = {"projectedCount": 0, "projectedTargetBytes": 0, "projectedTargetBudgetPct": 0, "overBudget": False}
    if norm_binding is not None:
        chain = chains.get(target_key(norm_binding["target"]), ())
        ex_bid = norm_binding.get("id") if isinstance(norm_binding.get("id"), str) else None
        overlaps = detect_trigger_overlaps(
            book, target_chain=chain, binding=norm_binding,
            exclude_binding_id=ex_bid, exclude_skill_id=exclude_skill_id,
        )
        budget = project_target_budget(
            book, target_chain=chain, binding=norm_binding,
            candidate_skill_id=candidate_skill_id, candidate_title=title, candidate_body=body,
            exclude_binding_id=ex_bid, exclude_skill_id=exclude_skill_id,
        )
    elif action == "save_skill" and candidate_skill_id in book.items:
        for bid, b_item in sorted(book.items.items()):
            if b_item.get("kind") != "context_binding" or book.status(b_item) != "active":
                continue
            b_card = approved_snapshot_card(book, b_item) or book.cards.get(bid)
            if not isinstance(b_card, Mapping) or b_card.get("skillId") != candidate_skill_id:
                continue
            chain = chains.get(target_key(b_card["target"]), ())
            b_proj = project_target_budget(
                book, target_chain=chain, binding=b_card,
                candidate_skill_id=candidate_skill_id, candidate_title=title, candidate_body=body,
                exclude_binding_id=bid, exclude_skill_id=exclude_skill_id,
            )
            if b_proj["projectedTargetBudgetPct"] >= budget["projectedTargetBudgetPct"]:
                budget = b_proj
            if b_proj["overBudget"]:
                budget["overBudget"] = True
    return overlaps, budget


def lint_context_change(
    book: ContextBook,
    change: Any,
    *,
    target_chains: Mapping[tuple[Any, ...], Sequence[Mapping[str, Any]]] | None = None,
    exclude_skill_id: str | None = None,
) -> dict[str, Any]:
    """Run Layer 0 deterministic linter over a save_pair, save_skill, or save_binding change."""
    if not isinstance(change, Mapping) or change.get("action") not in ("save_pair", "save_skill", "save_binding"):
        raise ValueError("invalid_fields")
    action = str(change["action"])
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    title, body, candidate_skill_id, norm_binding, cond_len, when_not_len = _extract_lint_subject(
        book, action, change, errors,
    )
    body_tokens = count_skill_tokens(body)
    body_hash = compute_body_hash(body)
    atomic_rules = 0
    if action in ("save_pair", "save_skill") and body:
        if body_tokens > V2_MAX_BODY_TOKENS:
            errors.append({"code": "body_too_long", "message": f"Размер тела навыка {body_tokens} токенов превышает лимит {V2_MAX_BODY_TOKENS}."})
        elif body_tokens > V2_WARN_BODY_TOKENS:
            warnings.append({"code": "body_near_limit", "message": f"Размер тела навыка {body_tokens} токенов превышает рекомендуемые {V2_WARN_BODY_TOKENS}."})
        atomic_rules, struct_errs, struct_warns = analyze_skill_structure(body)
        errors.extend(struct_errs)
        warnings.extend(struct_warns)
    elif body:
        atomic_rules, _, _ = analyze_skill_structure(body)

    sec_fields: dict[str, str] = {}
    if title:
        sec_fields["skill.title"] = title
    if body:
        sec_fields["skill.body"] = body
    if norm_binding is not None:
        if isinstance(norm_binding.get("condition"), str):
            sec_fields["binding.condition"] = norm_binding["condition"]
        if isinstance(norm_binding.get("whenNot"), str):
            sec_fields["binding.whenNot"] = norm_binding["whenNot"]
    for ef_name, ef_val in _iter_eval_texts(change.get("evalSpec")):
        sec_fields[ef_name] = ef_val

    security_flags = scan_security_flags(sec_fields)
    for sf in security_flags:
        errors.append({"code": sf["code"], "message": f"Запрещённый паттерн ({sf['code']}) в {sf['field']}: {sf['match']}."})
    fluff_flags = scan_fluff_flags(body) if action in ("save_pair", "save_skill") and body else []
    for ff in fluff_flags:
        warnings.append({"code": ff["code"], "message": f"Размытая формулировка без проверяемого действия (строка {ff['line']}): {ff['match']}."})

    trigger_overlaps, budget = _evaluate_budget_and_overlaps(
        book, action=action, norm_binding=norm_binding,
        candidate_skill_id=candidate_skill_id, title=title, body=body,
        chains=target_chains or {}, exclude_skill_id=exclude_skill_id,
    )
    if trigger_overlaps:
        warnings.append({"code": "trigger_overlap", "message": f"Обнаружено пересечение триггеров с активными навыками ({len(trigger_overlaps)})."})
    if budget["overBudget"]:
        errors.append({
            "code": "over_budget",
            "message": f"Превышен бюджет навыков на цели ({budget['projectedCount']}/{RESOLVE_MAX_SKILLS}, {budget['projectedTargetBytes']}/{RESOLVE_MAX_BYTES} Б).",
        })

    return {
        "status": "fail" if errors else "pass",
        "bodyHash": body_hash,
        "metrics": {
            "bodyTokens": body_tokens, "maxTokens": V2_MAX_BODY_TOKENS, "warnTokens": V2_WARN_BODY_TOKENS,
            "atomicRules": atomic_rules, "maxRules": V2_MAX_ATOMIC_RULES,
            "conditionLen": cond_len, "whenNotLen": when_not_len,
            "projectedTargetBudgetPct": int(budget["projectedTargetBudgetPct"]),
            "projectedTargetBytes": int(budget["projectedTargetBytes"]),
            "overBudget": bool(budget["overBudget"]),
        },
        "securityFlags": security_flags, "fluffFlags": fluff_flags,
        "triggerOverlaps": trigger_overlaps, "warnings": warnings, "errors": errors,
    }

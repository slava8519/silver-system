"""RE2-compatible text-v1 detector patterns, validators, and category priorities."""
from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import re

CATEGORY_ORDER: tuple[str, ...] = (
    "SECRET_PRIVATE_KEY",
    "SECRET_CONN_STR",
    "SECRET_BEARER",
    "SECRET_API_KEY",
    "CREDENTIAL_PASSWORD",
    "CREDENTIAL_COOKIE",
    "PII_EMAIL",
    "PII_PHONE",
    "PII_CARD",
    "PII_NATIONAL_ID",
    "PII_IP",
)
CATEGORY_PRIORITY: dict[str, int] = {cat: idx for idx, cat in enumerate(CATEGORY_ORDER)}

# All regexes below strictly obey the RE2-compatible subset:
# no lookarounds, no backreferences, no conditional groups, no atomic/possessive or nested quantifiers.
COMPILED_PATTERNS: dict[str, re.Pattern[str]] = {
    "private_key_header": re.compile(
        r"-----BEGIN (?P<label>[A-Z0-9 ]*PRIVATE KEY|PGP PRIVATE KEY BLOCK)-----"
    ),
    "conn_str": re.compile(
        r"(?:^|[^A-Za-z0-9_])(?P<url>(?:https?|postgres(?:ql)?|mysql|mongodb(?:\+srv)?|rediss?|amqps?)://[^\s\"'<>@:/]*:[^\s\"'<>@/]+@[^\s\"'<>]+)"
    ),
    "bearer_header": re.compile(
        r"(?i)(?:^|[^A-Za-z0-9_-])(?P<key>(?:proxy-)?authorization)[\"']?\s*[:=]\s*(?P<val>\"[^\"\r\n]+\"|'[^'\r\n]+'|[^\r\n,;}\"'\]]+)"
    ),
    "bearer_scheme": re.compile(
        r"(?i)\b(?:bearer|basic)[ \t]+(?P<secret>[A-Za-z0-9._~+/-]+=*)"
    ),
    "jwt": re.compile(
        r"\beyJ[A-Za-z0-9_-]{3,}\.eyJ[A-Za-z0-9_-]{3,}\.[A-Za-z0-9_-]{3,}\b"
    ),
    "api_key_token": re.compile(
        r"\b(?:"
        r"gh[pousr]_[A-Za-z0-9]{20,255}"
        r"|github_pat_[A-Za-z0-9_]{20,255}"
        r"|glpat-[A-Za-z0-9_-]{16,128}"
        r"|sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{16,255}"
        r"|sk-ant-api[0-9]{2}-[A-Za-z0-9_-]{16,255}"
        r"|(?:pk|sk|rk)_(?:live|test)_[A-Za-z0-9]{16,255}"
        r"|(?:AKIA|ASIA)[0-9A-Z]{16}"
        r"|xox[baprs]-[0-9A-Za-z-]{10,255}"
        r"|AIza[0-9A-Za-z_-]{35}"
        r"|hf_[A-Za-z0-9]{20,255}"
        r"|pypi-[A-Za-z0-9_-]{20,255}"
        r"|npm_[A-Za-z0-9]{20,255}"
        r"|SG\.[A-Za-z0-9_-]{16,128}\.[A-Za-z0-9_-]{16,128}"
        r")\b"
    ),
    "api_key_assign": re.compile(
        r"(?i)(?:^|[^A-Za-z0-9_-])(?P<key>api_key|apikey|api-key|x-api-key|token|private_key|private-key)[\"']?\s*(?P<sep>[:=])"
    ),
    "password_assign": re.compile(
        r"(?i)(?:^|[^A-Za-z0-9_-])(?P<key>password|passwd|pwd|secret|access_token|refresh_token|client_secret)[\"']?\s*(?P<sep>[:=])"
    ),
    "cookie_header": re.compile(
        r"(?i)(?:^|[^A-Za-z0-9_-])(?P<key>set-cookie|cookie)[\"']?\s*[:=]\s*(?P<val>\"[^\"\r\n]+\"|'[^'\r\n]+'|[^\r\n]+)"
    ),
    "cookie_named": re.compile(
        r"(?i)(?:^|[^A-Za-z0-9_.-])(?P<key>sessionid|jsessionid|phpsessid|connect\.sid|_session|sid)\s*=\s*(?P<val>\"[^\"\r\n]+\"|'[^'\r\n]+'|[^\s;,\"'}\]]+)"
    ),
    "email": re.compile(
        r"(?:^|[^A-Za-z0-9._%+-])(?P<email>[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24})\b"
    ),
    "phone_intl": re.compile(
        r"(?:^|[^A-Za-z0-9_+])(?P<phone>\+[1-9][0-9() .-]{8,22}[0-9])"
    ),
    "phone_paren": re.compile(
        r"(?:^|[^A-Za-z0-9_+-])(?P<phone>[78]?[ -]?\([0-9]{3,4}\)[ -]?[0-9]{3}[ -]?[0-9]{2}[ -]?[0-9]{2,4})"
    ),
    "phone_dashed": re.compile(
        r"(?:^|[^A-Za-z0-9_+-])(?P<phone>[78][ -][0-9]{3}[ -][0-9]{3}[ -][0-9]{2}[ -][0-9]{2}|[0-9]{3}-[0-9]{3}-[0-9]{4})"
    ),
    "phone_context": re.compile(
        r"(?i)\b(?:tel|phone|mobile|cell|fax|телефон|тел)[\"']?\s*[:=]\s*[\"']?(?P<phone>\+?[0-9][0-9() .-]{8,22}[0-9])"
    ),
    "card": re.compile(
        r"(?:^|[^0-9A-Za-z_-])(?P<card>[23456][0-9 -]{11,23}[0-9])"
    ),
    "snils_formatted": re.compile(
        r"(?:^|[^0-9A-Za-z_-])(?P<snils>[0-9]{3}-[0-9]{3}-[0-9]{3}[ -][0-9]{2})"
    ),
    "snils_context": re.compile(
        r"(?i)(?:^|[^A-Za-zА-Яа-яЁё0-9_])(?:снилс|snils)[\"']?\s*[:=#№-]?\s*[\"']?(?P<snils>[0-9]{11}|[0-9]{3}[ -][0-9]{3}[ -][0-9]{3}[ -][0-9]{2})"
    ),
    "inn_context": re.compile(
        r"(?i)(?:^|[^A-Za-zА-Яа-яЁё0-9_])(?:инн|inn)[\"']?\s*[:=#№-]?\s*[\"']?(?P<inn>[0-9]{10}|[0-9]{12})\b"
    ),
    "ssn_formatted": re.compile(
        r"(?:^|[^0-9A-Za-z_-])(?P<ssn>[0-9]{3}-[0-9]{2}-[0-9]{4})"
    ),
    "ssn_context": re.compile(
        r"(?i)\b(?:ssn|social[_ -]?security(?:[_ -]?number)?)[\"']?\s*[:=#]?\s*[\"']?(?P<ssn>[0-9]{9})\b"
    ),
    "ipv4": re.compile(
        r"(?:^|[^0-9A-Za-z_.])(?P<ip>[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3})"
    ),
    "ipv6": re.compile(
        r"(?:^|[^A-Za-z0-9_:])(?P<ip>[0-9A-Fa-f:.]{2,45})"
    ),
    "diag_hex_id": re.compile(
        r"(?i)(?:^|[^A-Za-z0-9_-])(?P<key>trace_id|traceid|trace-id|span_id|spanid|span-id|commit_sha|commitsha|commit-sha|sha256)[\"']?\s*[:=]\s*[\"']?(?P<hex>[0-9A-Fa-f]{16,64})"
    ),
}
PATTERNS = COMPILED_PATTERNS

SENSITIVE_KEY_CATEGORIES: dict[str, str] = {
    "authorization": "SECRET_BEARER",
    "proxy-authorization": "SECRET_BEARER",
    "api_key": "SECRET_API_KEY",
    "apikey": "SECRET_API_KEY",
    "api-key": "SECRET_API_KEY",
    "x-api-key": "SECRET_API_KEY",
    "token": "SECRET_API_KEY",
    "private_key": "SECRET_API_KEY",
    "private-key": "SECRET_API_KEY",
    "password": "CREDENTIAL_PASSWORD",
    "passwd": "CREDENTIAL_PASSWORD",
    "pwd": "CREDENTIAL_PASSWORD",
    "secret": "CREDENTIAL_PASSWORD",
    "access_token": "CREDENTIAL_PASSWORD",
    "refresh_token": "CREDENTIAL_PASSWORD",
    "client_secret": "CREDENTIAL_PASSWORD",
    "cookie": "CREDENTIAL_COOKIE",
    "set-cookie": "CREDENTIAL_COOKIE",
    "set_cookie": "CREDENTIAL_COOKIE",
    "sessionid": "CREDENTIAL_COOKIE",
    "jsessionid": "CREDENTIAL_COOKIE",
    "phpsessid": "CREDENTIAL_COOKIE",
    "connect.sid": "CREDENTIAL_COOKIE",
    "_session": "CREDENTIAL_COOKIE",
}

DIAGNOSTIC_HEX_LENGTHS: dict[str, int] = {
    "trace_id": 32,
    "traceid": 32,
    "trace-id": 32,
    "span_id": 16,
    "spanid": 16,
    "span-id": 16,
    "commit_sha": 40,
    "commitsha": 40,
    "commit-sha": 40,
    "sha256": 64,
}

VALUE_ONLY_CATEGORIES: frozenset[str] = frozenset({
    "SECRET_PRIVATE_KEY",
    "SECRET_CONN_STR",
    "SECRET_BEARER",
    "SECRET_API_KEY",
    "PII_EMAIL",
    "PII_PHONE",
    "PII_CARD",
    "PII_NATIONAL_ID",
    "PII_IP",
})


@dataclass(frozen=True)
class DetectionSpan:
    start: int
    end: int
    category: str
    priority: int


def compile_custom_key_pattern(custom_key_names: list[str] | tuple[str, ...]) -> re.Pattern[str] | None:
    cleaned = sorted({name.strip() for name in custom_key_names if name.strip()}, key=len, reverse=True)
    if not cleaned:
        return None
    escaped = "|".join(re.escape(name) for name in cleaned)
    return re.compile(rf"(?i)(?:^|[^A-Za-z0-9_-])(?P<key>{escaped})[\"']?\s*(?P<sep>[:=])")


def luhn_valid(digits: str) -> bool:
    total = 0
    reverse_digits = digits[::-1]
    for idx, ch in enumerate(reverse_digits):
        num = ord(ch) - 48
        if idx % 2 == 1:
            num *= 2
            if num > 9:
                num -= 9
        total += num
    return total % 10 == 0


def valid_card_number(raw: str) -> bool:
    if "  " in raw or "--" in raw or " -" in raw or "- " in raw:
        return False
    digits = "".join(ch for ch in raw if ch.isdigit())
    length = len(digits)
    if not (13 <= length <= 19):
        return False
    if " " in raw and "-" in raw:
        return False
    if " " in raw or "-" in raw:
        sep = " " if " " in raw else "-"
        groups = raw.split(sep)
        if not all(groups) or any(len(g) not in (3, 4, 5, 6) for g in groups):
            return False
    prefix2 = int(digits[:2])
    prefix4 = int(digits[:4])
    is_network = (
        (digits.startswith("4") and length in (13, 16, 19))
        or ((51 <= prefix2 <= 55 or 2221 <= prefix4 <= 2720) and length == 16)
        or (prefix2 in (34, 37) and length == 15)
        or ((digits.startswith("6011") or digits.startswith("65") or 644 <= int(digits[:3]) <= 649) and length in (16, 19))
        or (2200 <= prefix4 <= 2204 and 16 <= length <= 19)
        or (digits.startswith("62") and 16 <= length <= 19)
    )
    return is_network and luhn_valid(digits)


def valid_snils(raw: str) -> bool:
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) != 11 or digits[:9] == "000000000":
        return False
    total = sum(int(digits[i]) * (9 - i) for i in range(9))
    expected = (total % 101) % 100
    return expected == int(digits[9:])


def valid_inn(raw: str) -> bool:
    if not raw.isdigit() or len(raw) not in (10, 12) or set(raw) == {"0"}:
        return False
    nums = [int(ch) for ch in raw]
    if len(nums) == 10:
        weights = (2, 4, 10, 3, 5, 9, 4, 6, 8)
        check = (sum(nums[i] * weights[i] for i in range(9)) % 11) % 10
        return check == nums[9]
    w11 = (7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
    w12 = (3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
    c11 = (sum(nums[i] * w11[i] for i in range(10)) % 11) % 10
    c12 = (sum(nums[i] * w12[i] for i in range(11)) % 11) % 10
    return c11 == nums[10] and c12 == nums[11]


def valid_us_ssn(raw: str) -> bool:
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) != 9:
        return False
    area = int(digits[:3])
    group = int(digits[3:5])
    serial = int(digits[5:])
    return area not in (0, 666) and not (900 <= area <= 999) and group != 0 and serial != 0


def valid_email(raw: str) -> bool:
    local, _, domain = raw.partition("@")
    if not local or not domain or ".." in local or ".." in domain:
        return False
    if local.startswith(".") or local.endswith("."):
        return False
    labels = domain.split(".")
    return len(labels) >= 2 and all(label and not label.startswith("-") and not label.endswith("-") for label in labels)


def valid_phone(raw: str) -> bool:
    if "--" in raw or ".." in raw or "  " in raw:
        return False
    if raw.count("(") != raw.count(")"):
        return False
    digits = [ch for ch in raw if ch.isdigit()]
    return 10 <= len(digits) <= 15


def valid_ipv4(raw: str) -> bool:
    parts = raw.split(".")
    if len(parts) != 4 or any(len(p) > 1 and p.startswith("0") for p in parts):
        return False
    try:
        ipaddress.IPv4Address(raw)
        return True
    except ValueError:
        return False


def valid_ipv6(raw: str) -> bool:
    if raw.count(":") < 2:
        return False
    try:
        ipaddress.IPv6Address(raw)
        return True
    except ValueError:
        return False

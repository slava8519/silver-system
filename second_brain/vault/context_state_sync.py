"""Read-only state synchronization diagnostics for situational context skills."""

from __future__ import annotations

import os
from pathlib import Path
import stat
from typing import Any, Callable
import unicodedata

from ..personalization import api as personalization_api
from . import context_targets

_UNREADABLE_GROUP_CONTEXT = "context:unreadable"
_UNREADABLE_GROUP_P5 = "personalization:unreadable"
_DEFAULT_CONTEXT_ISSUE_MSG = "Проверьте настройки ситуативных навыков в разделе «Персонализация»."
_DEFAULT_CONTEXT_UNREADABLE_MSG = "Не удалось прочитать настройки ситуативных навыков в разделе «Персонализация»."


def emit_finding(
    report: Any,
    severity: str,
    code: str,
    path: Path,
    line: int,
    message: str,
    *,
    group: str | None = None,
    area: str | None = None,
) -> None:
    """Emit a finding via grouped Findings.emit when available, or standard Report methods."""
    if hasattr(report, "emit"):
        report.emit(severity, code, path, line, message, group=group, area=area)
    elif severity == "warn":
        if hasattr(report, "warn"):
            report.warn(code, path, line, message)
    else:
        (report.unreadable if severity == "unreadable" else report.add)(code, path, line, message)


def _emit_unreadable(root: Path, report: Any, *, group: str, message: str) -> None:
    emit_finding(
        report,
        "unreadable",
        "state.unreadable",
        root / "Settings",
        0,
        message,
        group=group,
        area="preferences",
    )


def read_regular_bytes(path: Path) -> bytes:
    """Read raw bytes from a non-symlink regular file, raising OSError otherwise."""
    if os.path.islink(path):
        raise OSError("symlink")
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise OSError("not regular")
    return path.read_bytes()


def check_preferences_bucket(
    root: Path,
    ep: Path,
    report: Any,
    *,
    raw_checker: Callable[..., None],
) -> None:
    """Check Settings/State/preferences/ without walking context/ or Settings/Workflows/Context/."""
    if os.path.islink(ep):
        _emit_unreadable(root, report, group=_UNREADABLE_GROUP_P5, message="Недоступный каталог состояния.")
        return
    try:
        with os.scandir(ep) as stream:
            entries = sorted(stream, key=lambda item: unicodedata.normalize("NFC", item.name))
    except OSError:
        _emit_unreadable(root, report, group=_UNREADABLE_GROUP_P5, message="Не удалось прочитать каталог структурированного состояния.")
        return

    if not any(entry.name in ("context", "glossary") for entry in entries):
        raw_checker(
            root,
            ep,
            report,
            area="preferences",
            redact_path=root / "Settings",
            group=_UNREADABLE_GROUP_P5,
        )
        return

    p5_unreadable = False
    for entry in entries:
        if entry.name == ".DS_Store" and not entry.is_symlink():
            continue
        entry_path = Path(entry.path)
        if entry.name == "context":
            if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                _emit_unreadable(root, report, group=_UNREADABLE_GROUP_CONTEXT, message="Недоступный каталог ситуативных навыков.")
            continue
        if entry.name == "glossary":
            if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                _emit_unreadable(root, report, group=_UNREADABLE_GROUP_P5, message="Недоступный каталог словаря.")
            continue
        if p5_unreadable:
            continue
        try:
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                raise OSError("not file")
            read_regular_bytes(entry_path)
        except OSError:
            _emit_unreadable(root, report, group=_UNREADABLE_GROUP_P5, message="Не удалось прочитать файл служебного состояния.")
            p5_unreadable = True


def check_context_sync(root: Path, report: Any) -> None:
    """Run single-pass context-skills integrity diagnostics sharing one TargetResolverSession."""
    session = context_targets.TargetResolverSession(root)
    result = personalization_api.check_context_issues(root, scope_checker=session.scope_checker(), use_lock=False)
    if not result.get("complete", True) or result.get("unreadable", False):
        _emit_unreadable(root, report, group=_UNREADABLE_GROUP_CONTEXT, message=_DEFAULT_CONTEXT_UNREADABLE_MSG)
    for issue in result.get("issues", ()):
        code = str(issue["code"])
        if code == "context.unreadable":
            _emit_unreadable(
                root,
                report,
                group=str(issue.get("group") or _UNREADABLE_GROUP_CONTEXT),
                message=str(issue.get("message") or _DEFAULT_CONTEXT_UNREADABLE_MSG),
            )
            continue
        group = str(issue.get("group") or f"context:{code}")
        message = str(issue.get("message") or _DEFAULT_CONTEXT_ISSUE_MSG)
        emit_finding(
            report,
            "error",
            code,
            root / "Settings",
            0,
            message,
            group=group,
            area=None,
        )
    if personalization_api.count_legacy_p5_files(root) > 0:
        emit_finding(
            report,
            "warn",
            "glossary.legacy_p5",
            root / "Settings",
            0,
            "Обнаружены устаревшие файлы персонализации (P5). Перенесите нужные правила в Ситуативные навыки и архивируйте старые файлы.",
            group="glossary:legacy_p5",
            area=None,
        )

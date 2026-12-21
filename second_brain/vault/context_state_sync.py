"""Read-only state synchronization diagnostics for situational context skills."""

from __future__ import annotations

import os
from pathlib import Path
import stat
from typing import Any, Callable, Mapping
import unicodedata

from ..personalization import api as personalization_api
from . import context_targets

_UNREADABLE_GROUP_CONTEXT = "context:unreadable"
_UNREADABLE_GROUP_P5 = "personalization:unreadable"
_DEFAULT_CONTEXT_ISSUE_MSG = "Проверьте настройки ситуативных навыков в разделе «Персонализация»."
_DEFAULT_CONTEXT_UNREADABLE_MSG = "Не удалось прочитать настройки ситуативных навыков в разделе «Персонализация»."


def _emit_finding(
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
    if hasattr(report, "emit"):
        report.emit(severity, code, path, line, message, group=group, area=area)
    elif severity == "warn":
        if hasattr(report, "warn"):
            report.warn(code, path, line, message)
    else:
        (report.unreadable if severity == "unreadable" else report.add)(code, path, line, message)


def _emit_unreadable(root: Path, report: Any, *, group: str, message: str) -> None:
    _emit_finding(
        report,
        "unreadable",
        "state.unreadable",
        root / "Settings",
        0,
        message,
        group=group,
        area="preferences",
    )


def _read_regular_bytes(path: Path) -> bytes:
    if os.path.islink(path):
        raise OSError("symlink")
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise OSError("not regular")
    return path.read_bytes()


def _check_context_tree_readability(root: Path, folder: Path, report: Any) -> None:
    stack: list[Path] = [folder]
    while stack:
        current = stack.pop()
        if os.path.islink(current):
            _emit_unreadable(root, report, group=_UNREADABLE_GROUP_CONTEXT, message="Недоступный каталог ситуативных навыков.")
            return
        try:
            with os.scandir(current) as stream:
                entries = sorted(stream, key=lambda item: unicodedata.normalize("NFC", item.name))
        except OSError:
            _emit_unreadable(root, report, group=_UNREADABLE_GROUP_CONTEXT, message="Не удалось прочитать каталог ситуативных навыков.")
            return
        for entry in entries:
            if entry.name == ".DS_Store" and not entry.is_symlink():
                continue
            ep = Path(entry.path)
            if entry.is_symlink():
                _emit_unreadable(root, report, group=_UNREADABLE_GROUP_CONTEXT, message="Обнаружена символическая ссылка в разделе ситуативных навыков.")
                return
            if entry.is_dir(follow_symlinks=False):
                stack.append(ep)
                continue
            try:
                if not entry.is_file(follow_symlinks=False):
                    raise OSError("not file")
                _read_regular_bytes(ep)
            except OSError:
                _emit_unreadable(root, report, group=_UNREADABLE_GROUP_CONTEXT, message="Не удалось прочитать файл ситуативных навыков.")
                return


def _check_workflows_context_if_present(root: Path, report: Any) -> None:
    workflows = root / "Settings" / "Workflows"
    try:
        wf_info = os.lstat(workflows)
    except FileNotFoundError:
        return
    except OSError:
        _emit_unreadable(root, report, group=_UNREADABLE_GROUP_CONTEXT, message="Недоступный каталог ситуативных навыков.")
        return
    if stat.S_ISLNK(wf_info.st_mode):
        _emit_unreadable(root, report, group=_UNREADABLE_GROUP_CONTEXT, message="Недоступный каталог ситуативных навыков.")
        return
    if not stat.S_ISDIR(wf_info.st_mode):
        return
    ctx_dir = workflows / "Context"
    try:
        ctx_info = os.lstat(ctx_dir)
    except FileNotFoundError:
        return
    except OSError:
        _emit_unreadable(root, report, group=_UNREADABLE_GROUP_CONTEXT, message="Недоступный каталог ситуативных навыков.")
        return
    if stat.S_ISLNK(ctx_info.st_mode) or not stat.S_ISDIR(ctx_info.st_mode):
        _emit_unreadable(root, report, group=_UNREADABLE_GROUP_CONTEXT, message="Недоступный каталог ситуативных навыков.")
        return
    _check_context_tree_readability(root, ctx_dir, report)


def check_preferences_bucket(
    root: Path,
    ep: Path,
    report: Any,
    *,
    raw_checker: Callable[..., None],
) -> None:
    """Check Settings/State/preferences/ while validating context/ and Settings/Workflows/Context/ recursively."""
    if os.path.islink(ep):
        _emit_unreadable(root, report, group=_UNREADABLE_GROUP_P5, message="Недоступный каталог состояния.")
        return
    try:
        with os.scandir(ep) as stream:
            entries = sorted(stream, key=lambda item: unicodedata.normalize("NFC", item.name))
    except OSError:
        _emit_unreadable(root, report, group=_UNREADABLE_GROUP_P5, message="Не удалось прочитать каталог структурированного состояния.")
        return

    if not any(entry.name == "context" for entry in entries):
        raw_checker(
            root,
            ep,
            report,
            area="preferences",
            redact_path=root / "Settings",
            group=_UNREADABLE_GROUP_P5,
        )
        _check_workflows_context_if_present(root, report)
        return

    p5_unreadable = False
    for entry in entries:
        if entry.name == ".DS_Store" and not entry.is_symlink():
            continue
        entry_path = Path(entry.path)
        if entry.name == "context":
            if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                _emit_unreadable(root, report, group=_UNREADABLE_GROUP_CONTEXT, message="Недоступный каталог ситуативных навыков.")
            else:
                _check_context_tree_readability(root, entry_path, report)
                _check_workflows_context_if_present(root, report)
            continue
        if p5_unreadable:
            continue
        try:
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                raise OSError("not file")
            _read_regular_bytes(entry_path)
        except OSError:
            _emit_unreadable(root, report, group=_UNREADABLE_GROUP_P5, message="Не удалось прочитать файл служебного состояния.")
            p5_unreadable = True


def check_context_sync(root: Path, report: Any) -> None:
    """Run context-skills integrity diagnostics and emit findings without personalization. prefix."""
    _check_workflows_context_if_present(root, report)

    def _scope_checker(target_or_binding: Mapping[str, Any]) -> dict[str, Any]:
        target = (
            target_or_binding["target"]
            if "target" in target_or_binding and "kind" not in target_or_binding
            else target_or_binding
        )
        return context_targets.resolve_target_chain(root, target, use_lock=False)

    result = personalization_api.check_context_issues(root, scope_checker=_scope_checker, use_lock=False)
    if not result.get("complete", True):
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
        _emit_finding(
            report,
            "error",
            code,
            root / "Settings",
            0,
            message,
            group=group,
            area=None,
        )

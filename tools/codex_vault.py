"""Select a local vault for the Second Brain Codex plugin (Python 3.9+)."""

import argparse
import json
import os
from pathlib import Path
import runpy
import sqlite3
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import BadZipFile, ZipFile


ENTRYPOINT = ".runtime/second_brain/__main__.py"
BASELINE = ".runtime/package-manifest.json"
PROJECT_FILES = {"pyproject.toml", "package.json", "Cargo.toml", "go.mod", "setup.py", "CMakeLists.txt"}
DOCUMENTATION = {"agents.md", "claude.md", "readme.md", "changelog.md", "license.md", "roadmap.md"}
VAULT_SKILLS = ("brain-ask", "brain-chat-intake", "brain-intake", "brain-overview", "brain-person", "brain-plan",
                "brain-record", "brain-report", "brain-start", "brain-update", "brain-vault", "brain-weekly-review")


def mode(path):
    """Inspect a selected path without following links or Windows junctions."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return 0
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"Выберите обычный файл или каталог вместо ссылки: {path}")
    return info.st_mode


def has_note(root):
    # Check filenames only. A parent containing a different vault or project is not itself a vault.
    for directory, folders, files in os.walk(root):
        folder = Path(directory)
        if (PROJECT_FILES.intersection(files) or
                folder != root and (".obsidian" in folders or ".runtime" in folders)):
            folders.clear()
            continue
        folders[:] = [name for name in folders if not name.startswith(".") and name not in
                      ("node_modules", "vendor", "__pycache__", "venv") and not (folder / name).is_symlink()
                      and stat.S_ISDIR(mode(folder / name))]
        for name in files:
            if (name.lower().endswith(".md") and not name.startswith(".") and name.lower() not in DOCUMENTATION
                    and not (folder / name).is_symlink() and stat.S_ISREG(mode(folder / name))):
                return True
    return False


def skills_folder(root):
    for relative in (".agents", ".runtime/.agents"):
        base = root / relative
        skills = base / "skills"
        if stat.S_ISDIR(mode(base)) and stat.S_ISDIR(mode(skills)):
            for name in VAULT_SKILLS:
                skill = skills / name
                if stat.S_ISDIR(mode(skill)) and stat.S_ISREG(mode(skill / "SKILL.md")):
                    return skills
    return None


def installation_problem(root):
    runtime = root / ".runtime"
    module = runtime / "second_brain"
    if not stat.S_ISDIR(mode(runtime)) or not stat.S_ISDIR(mode(module)):
        return "Отсутствует каталог программы .runtime/second_brain."
    for name in ("__main__.py", "storage.py", "__init__.py"):
        if not stat.S_ISREG(mode(module / name)):
            return f"Отсутствует файл программы .runtime/second_brain/{name}."
    if not skills_folder(root):
        return "Отсутствуют навыки хранилища."
    baseline_mode = mode(root / BASELINE)
    if not baseline_mode:
        return None  # Manual installations can predate package manifests.
    invalid = f"Не удалось прочитать манифест {BASELINE}."
    if not stat.S_ISREG(baseline_mode):
        return invalid
    try:
        baseline = json.loads((root / BASELINE).read_bytes())
    except ValueError:
        return invalid
    if (not isinstance(baseline, dict) or baseline.get("schema_version") != 1
            or not isinstance(baseline.get("files"), dict) or ENTRYPOINT not in baseline["files"]):
        return invalid
    # Check presence against this installation's own release. Local edits are legitimate.
    for name in baseline["files"]:
        if not name.startswith(".runtime/second_brain/"):
            continue
        parts = name.split("/")[2:]
        if any(not part or part.startswith(".") or "\\" in part or ":" in part for part in parts):
            return invalid
        parent = module
        for part in parts[:-1]:
            parent = parent / part
            if not stat.S_ISDIR(mode(parent)):
                return f"Отсутствует каталог программы {parent.relative_to(root)}."
        if not stat.S_ISREG(mode(parent / parts[-1])):
            return f"Отсутствует файл программы {name}."
    return None


def vault_state(root, *, problems=None):
    if not mode(root):
        return "missing"
    if not root.is_dir():
        raise ValueError(f"Ожидался каталог хранилища: {root}")
    if not any(root.iterdir()):
        return "empty"

    if mode(root / ".runtime"):
        problem = installation_problem(root)
        if problem and problems is not None:
            problems.append(problem + " Восстановите файлы программы установщиком из ZIP вашей версии.")
        return "incomplete" if problem else "installed"

    if ((root / "second_brain/__main__.py").is_file() and (root / "tools/build_package.py").is_file()
            or (root / "install.py").is_file() and (root / "payload").is_dir()):
        return "unrecognized"
    if stat.S_ISDIR(mode(root / ".obsidian")):
        return "obsidian"
    if has_note(root):
        return "markdown"
    return "unrecognized"


def needs_install(action, state):
    if action == "create":
        if state in ("missing", "empty"):
            return True
        raise ValueError("Для создания укажите новую или пустую папку. Для существующего хранилища используйте connect.")
    if state == "installed":
        return False
    if state in ("obsidian", "markdown"):
        return True
    if state in ("missing", "empty"):
        raise ValueError("Для подключения укажите существующее хранилище. Для новой или пустой папки используйте create.")
    if state == "incomplete":
        raise ValueError("Найдена папка .runtime с неполной или неизвестной установкой. Проверьте её перед подключением.")
    raise ValueError("Папка не распознана как хранилище. Укажите каталог Obsidian или папку с заметками Markdown.")


def install_bundle(root, action, package, language="ru"):
    # install.py and the manifest come exclusively from the plugin's own bundled ZIP.
    with TemporaryDirectory(prefix="codex-second-brain-") as temporary:
        staging = Path(temporary)
        with ZipFile(package) as archive:
            installer = staging / "install.py"
            installer.write_bytes(archive.read("install.py"))
            api = runpy.run_path(str(installer))
            manifest = archive.read("manifest.json")
            files = api["manifest"](manifest)["files"]
            api["portable_paths"](files)
            (staging / "manifest.json").write_bytes(manifest)
            for name in files:
                target = staging / "payload" / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read("payload/" + name))

        def should_install(destination, empty):
            if action == "create":
                return needs_install(action, "empty" if empty else "occupied")
            return needs_install(action, vault_state(destination))

        return api["install"](staging, root, should_install=should_install, language=language)["filesChanged"]


def selection_file():
    profile = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    return profile / "second-brain" / "selected-vault.json"


def remember_vault(root):
    path = selection_file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False)
    staged = Path(temporary.name)
    try:
        with temporary:
            json.dump({"vault": str(root)}, temporary, ensure_ascii=False)
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def selected_vault():
    # Starting a chat inside a vault should open that project, even after using another one.
    cwd = Path.cwd()
    for folder in (cwd, *cwd.parents):
        if (folder / ENTRYPOINT).is_file() or (folder / BASELINE).is_file():
            return folder
    try:
        data = json.loads(selection_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError("Выберите хранилище в настройке плагина или укажите путь к нему.") from None
    except (ValueError, OSError) as error:
        raise ValueError(f"Не удалось прочитать выбор хранилища. Укажите его путь. {error}") from error
    vault = data.get("vault") if isinstance(data, dict) else None
    if not isinstance(vault, str) or not Path(vault).is_absolute():
        raise ValueError("В настройке нет полного пути к хранилищу. Выберите папку заново.")
    return Path(vault)


def select_vault(action, folder, *, language="ru"):
    selected = Path(folder)
    if not selected.is_absolute():
        raise ValueError("Укажите абсолютный путь к папке хранилища.")
    mode(selected)
    root = selected.resolve()
    problems = []
    state = vault_state(root, problems=problems)
    if problems and action in ("connect", "open-admin"):
        raise ValueError("Найдена папка с неполной установкой. " + problems[0])
    changes = 0
    if action == "open-admin":
        if state != "installed":
            raise ValueError(f"Для запуска админки выберите подключённое хранилище. Состояние папки: {state}.")
        admin = runpy.run_path(str(Path(__file__).resolve().with_name("codex_admin.py")))
        return {"action": action, "vault": str(root), **admin["open_admin"](root)}
    if action in ("create", "connect") and needs_install(action, state):
        package = Path(__file__).resolve().parents[1] / "runtime/second-brain.zip"
        if not package.is_file():
            raise ValueError(f"В плагине отсутствует установочный пакет: {package}")
        changes = install_bundle(root, action, package, language)
        state = vault_state(root)
        if state != "installed":
            raise ValueError(f"Не удалось подтвердить установку в {root}. Состояние: {state}")
    home = root / "Home.md"
    result = {"action": action, "state": state, "vault": str(root), "filesChanged": changes,
              "runtime": str(root / ".runtime") if state == "installed" else None,
              "skills": str(skills_folder(root)) if state == "installed" else None,
              "home": str(home) if home.is_file() and not home.is_symlink() else None}
    if problems:
        result["problem"] = problems[0]
    if action in ("connect", "create"):
        try:
            remember_vault(root)
        except OSError as error:
            result["selectionWarning"] = f"Хранилище готово. Сохранить выбор для следующего чата не удалось: {error}"
    return result


def main():
    parser = argparse.ArgumentParser(description="Выбрать хранилище «Второго мозга» для Codex.")
    parser.add_argument("action", choices=("inspect", "create", "connect", "open-admin"))
    parser.add_argument("vault", type=Path, nargs="?", help="абсолютный путь к папке хранилища "
                        "(inspect и open-admin по умолчанию используют выбранное хранилище)")
    parser.add_argument("--lang", choices=("ru", "en"), default="ru", help="language for a new installation")
    args = parser.parse_args()
    try:
        if args.vault is None:
            if args.action not in ("inspect", "open-admin"):
                raise ValueError("Укажите абсолютный путь к папке хранилища.")
            args.vault = selected_vault()
        result = select_vault(args.action, args.vault, language=args.lang)
    except (ValueError, OSError, KeyError, BadZipFile, sqlite3.Error, subprocess.CalledProcessError) as error:
        print(json.dumps({"action": args.action, "vault": str(args.vault) if args.vault else None,
                          "error": str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

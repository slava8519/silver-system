"""Build a self-contained local Codex marketplace from the current source tree."""

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__:
    from . import build_package
else:
    import build_package


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = Path("plugins/second-brain")
MARKETPLACE = Path(".agents/plugins/marketplace.json")


def content_id(directory):
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Символическая ссылка внутри плагина: {path}")
        if path.is_file():
            name = path.relative_to(directory).as_posix()
            digest.update(name.encode("utf-8") + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def publish(staging, output):
    metadata = json.loads((staging / MARKETPLACE).read_text(encoding="utf-8"))
    source = metadata["plugins"][0]["source"]
    generation = content_id(staging / PLUGIN)
    source["path"] = "./" + (PLUGIN / generation).as_posix()
    destination = output / PLUGIN / generation
    index = output / MARKETPLACE

    if output.is_symlink() or (output.exists() and not output.is_dir()):
        raise ValueError(f"Для каталога плагина нужна отдельная папка: {output}")
    output.mkdir(exist_ok=True)
    for item in output.iterdir():
        if item.name not in {".agents", "plugins", ".DS_Store"}:
            raise ValueError(f"В каталоге сборки есть посторонний файл: {item}")
    for directory in (output / "plugins", destination.parent, output / ".agents", index.parent):
        if directory.is_symlink():
            raise ValueError(f"Символическая ссылка в каталоге сборки: {directory}")
        directory.mkdir(exist_ok=True)
    if index.is_symlink():
        raise ValueError(f"Символическая ссылка вместо каталога плагинов: {index}")
    if index.exists():
        previous = json.loads(index.read_text(encoding="utf-8"))
        previous_names = [entry.get("name") for entry in previous.get("plugins", [])]
        if previous.get("name") != metadata["name"] or previous_names != [metadata["plugins"][0]["name"]]:
            raise ValueError(f"Файл принадлежит другому каталогу плагинов: {index}")

    # A reader of the old index may still be copying its plugin while we switch.
    # Keep published generations intact and replace only the small index atomically.
    try:
        (staging / PLUGIN).rename(destination)
    except OSError:
        if destination.is_symlink() or not destination.is_dir() or content_id(destination) != generation:
            raise
    ready = staging / MARKETPLACE
    ready.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ready.replace(index)


def build_marketplace(root, output):
    output = output.absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".second-brain-plugin-", dir=output.parent) as temporary:
        staging = Path(temporary) / "new"
        plugin = staging / PLUGIN
        for source, destination in (
            (PLUGIN / "marketplace.json", staging / MARKETPLACE),
            (PLUGIN / "plugin.json", plugin / "plugin.json"),
            (PLUGIN / "skills/brain-setup/SKILL.md", plugin / "skills/brain-setup/SKILL.md"),
            (PLUGIN / "skills/brain-open-admin/SKILL.md", plugin / "skills/brain-open-admin/SKILL.md"),
            (Path(".agents/skills/brain-chat-intake/SKILL.md"), plugin / "skills/brain-chat-intake/SKILL.md"),
            (Path("tools/codex_vault.py"), plugin / "scripts/codex_vault.py"),
            (Path("tools/codex_admin.py"), plugin / "scripts/codex_admin.py"),
        ):
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(build_package.source_bytes(root, source.as_posix()))

        # Older Codex clients read the version and skills from the compatibility manifest.
        manifest = json.loads((plugin / "plugin.json").read_text(encoding="utf-8"))
        compatibility = {key: manifest[key] for key in ("name", "version", "description", "repository")}
        compatibility.update(manifest["extensions"]["com.openai"], skills="./skills/")
        legacy = plugin / ".codex-plugin/plugin.json"
        legacy.parent.mkdir()
        legacy.write_text(json.dumps(compatibility, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        build_package.build_package(root, plugin / "runtime/second-brain.zip")

        publish(staging, output)
    return output


def main():
    parser = argparse.ArgumentParser(description="Собрать локальный каталог плагина Codex «Второй мозг».")
    parser.add_argument("--output", type=Path, default=ROOT / "dist/codex-marketplace",
                        help="отдельная папка для собранного каталога")
    args = parser.parse_args()
    try:
        print(build_marketplace(ROOT, args.output))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Не удалось собрать плагин: {exc}\n")


if __name__ == "__main__":
    main()

"""Build and verify a clean Second Brain wheel without stale build artifacts."""
from __future__ import annotations

import argparse
from email.parser import Parser
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Any
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]

RETIRED_P5_PATHS: tuple[str, ...] = (
    "second_brain/personalization/model.py",
    "second_brain/personalization/owner.py",
    "second_brain/personalization/repository.py",
    "second_brain/personalization/selection.py",
    "second_brain/personalization/transitions.py",
    "second_brain/web/personalization/controls.js",
    "second_brain/web/personalization/labels.js",
    "second_brain/web/personalization/review.js",
)
_FORBIDDEN_PREFIXES: tuple[str, ...] = ("private/", "tests/", "examples/", "plugins/", "tools/", "lab/", "second_brain/web/en/")


def find_uv() -> str | None:
    """Locate the `uv` executable if installed."""
    if found := shutil.which("uv"):
        return found
    for candidate in ("/opt/homebrew/bin/uv", "/usr/local/bin/uv"):
        if Path(candidate).is_file():
            return candidate
    return None


def clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return a clean subprocess environment without leaked Python path overrides."""
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")}
    if extra:
        env.update(extra)
    return env


def clean_stale_build_dirs(source_root: Path) -> list[Path]:
    """Remove stale `build/` and `*.egg-info/` directories under source_root if present."""
    removed: list[Path] = []
    for candidate in [source_root / "build", *sorted(source_root.glob("*.egg-info"))]:
        if candidate.is_dir() and not candidate.is_symlink():
            shutil.rmtree(candidate)
            removed.append(candidate)
    return removed


def stage_clean_source(source_root: Path, dest_dir: Path) -> Path:
    """Copy only distributable package inputs into an isolated directory without `build/`."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    for fname in ("pyproject.toml", "README.md", "LICENSE"):
        shutil.copy2(source_root / fname, dest_dir / fname)
    shutil.copytree(source_root / "second_brain", dest_dir / "second_brain", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(source_root / "docs", dest_dir / "docs")
    shutil.copytree(source_root / ".agents" / "skills", dest_dir / ".agents" / "skills", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return dest_dir


def find_retired_p5_in_wheel(names: set[str] | list[str]) -> list[str]:
    """Return sorted retired P5 file paths found inside a wheel file listing."""
    name_set = set(names)
    return [rel for rel in RETIRED_P5_PATHS if rel in name_set]


def inspect_wheel(wheel_path: Path) -> dict[str, Any]:
    """Verify wheel metadata (`Requires-Dist` is None) and absence of retired P5/dev files."""
    with ZipFile(wheel_path) as archive:
        names = set(archive.namelist())
        metadata_name = next((n for n in names if n.endswith(".dist-info/METADATA")), None)
        if metadata_name is None:
            raise ValueError(f"Missing METADATA in wheel: {wheel_path}")
        metadata = Parser().parsestr(archive.read(metadata_name).decode("utf-8"))
        requires_dist = metadata.get_all("Requires-Dist")
        if requires_dist is not None:
            raise ValueError(f"Unexpected Requires-Dist in wheel metadata: {requires_dist!r}")
        retired = find_retired_p5_in_wheel(names)
        if retired:
            raise ValueError(f"Retired P5 files leaked into wheel: {retired}")
        forbidden = sorted(n for n in names if n.startswith(_FORBIDDEN_PREFIXES))
        if forbidden:
            raise ValueError(f"Forbidden paths leaked into wheel: {forbidden[:5]}")
        return {
            "wheel": str(wheel_path),
            "name": metadata["Name"],
            "version": metadata["Version"],
            "requiresDist": requires_dist,
            "fileCount": len(names),
            "retiredP5Files": retired,
        }


def run_wheel_build(staged_src: Path, tmp_dist: Path) -> Path:
    """Build a wheel from an already-staged source tree using `uv` or offline `pip wheel`."""
    uv = find_uv()
    if uv:
        subprocess.run(
            [uv, "build", "--offline", "--wheel", str(staged_src), "--out-dir", str(tmp_dist)],
            cwd=tmp_dist, env=clean_env(), check=True, capture_output=True, text=True,
        )
        return next(tmp_dist.glob("*.whl"))
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-build-isolation", "--no-deps", "--wheel-dir", str(tmp_dist), str(staged_src)],
        cwd=tmp_dist, env=clean_env(), check=True, capture_output=True, text=True,
    )
    return next(tmp_dist.glob("*.whl"))


def build_clean_wheel(
    source_root: Path = ROOT, out_dir: Path | None = None, *, clean_repo_build: bool = False,
) -> dict[str, Any]:
    """Build a wheel from an isolated staging copy, verify it, and move it into `out_dir`."""
    src_root = Path(source_root).resolve()
    target_dir = (src_root / "dist" if out_dir is None else Path(out_dir)).resolve()
    removed = clean_stale_build_dirs(src_root) if clean_repo_build else []
    with TemporaryDirectory() as raw_tmp:
        tmp = Path(raw_tmp).resolve()
        staged = stage_clean_source(src_root, tmp / "src")
        tmp_dist = tmp / "dist"
        tmp_dist.mkdir(parents=True, exist_ok=True)
        built = run_wheel_build(staged, tmp_dist)
        report = inspect_wheel(built)
        target_dir.mkdir(parents=True, exist_ok=True)
        dest = target_dir / built.name
        shutil.copy2(built, dest)
        report["wheel"] = str(dest)
        report["cleanedRepoDirs"] = [str(p) for p in removed]
        return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Build and verify a clean Second Brain wheel.")
    parser.add_argument("--source", type=Path, default=ROOT, help="source repository root")
    parser.add_argument("--out-dir", type=Path, default=None, help="output directory for the built wheel")
    parser.add_argument("--clean-repo-build", action="store_true", help="remove stale build/ and *.egg-info/ in source")
    parser.add_argument("--verify-only", type=Path, default=None, help="inspect an existing wheel without building")
    parser.add_argument("--json", action="store_true", help="print result as JSON")
    args = parser.parse_args()
    try:
        report = inspect_wheel(args.verify_only.resolve()) if args.verify_only else build_clean_wheel(
            args.source, args.out_dir, clean_repo_build=bool(args.clean_repo_build),
        )
    except (OSError, ValueError, StopIteration, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Clean wheel build failed: {exc}\n")
    print(json.dumps(report, ensure_ascii=False) if args.json else report["wheel"])


if __name__ == "__main__":
    main()

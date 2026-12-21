"""Deterministic archive manifest verification for Gateway G0 (stdlib-only)."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import platform
import re
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
ANALYST_DIR = Path(__file__).resolve().parent
DEFAULT_ARCHIVE_DIR = REPO_ROOT / "local" / "analyst-build" / "exam" / "final"

EPISODE_ID_RE = re.compile(r"^[a-f0-9]{16}$")
SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
RUN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
REQUIRED_EPISODE_FILES = ("calls.json", "control.json", "decision.json", "truth.json")
MAX_JSON_BYTES = 32 * 1024 * 1024


def sha256_bytes(data: bytes) -> str:
    """Return lowercase hexadecimal SHA-256 digest of bytes."""
    return hashlib.sha256(data).hexdigest()


def canonical_json_sha256(payload: Any) -> str:
    """Return deterministic SHA-256 digest of JSON-serializable payload."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return sha256_bytes(encoded)


def sha256_file(path: Path) -> str:
    """Return SHA-256 digest of a regular non-symlink file."""
    if path.is_symlink() or not path.is_file():
        raise ValueError("invalid_provenance_file")
    return sha256_bytes(path.read_bytes())


def load_versions_lock(path: Path | None = None) -> dict[str, str]:
    """Parse KEY=VALUE entries from lab/analyst/versions.lock."""
    target = path or (ANALYST_DIR / "versions.lock")
    if target.is_symlink() or not target.is_file():
        raise ValueError("missing_versions_lock")
    entries: dict[str, str] = {}
    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        entries[key.strip()] = value.strip()
    return entries


def _gateway_package_version() -> str:
    try:
        return importlib.metadata.version("second-brain-gateway")
    except importlib.metadata.PackageNotFoundError:
        pyproject = REPO_ROOT / "gateway" / "pyproject.toml"
        if pyproject.is_file() and not pyproject.is_symlink():
            match = re.search(r'^version\s*=\s*"([^"]+)"', pyproject.read_text(encoding="utf-8"), re.MULTILINE)
            if match:
                return f"{match.group(1)} (source)"
        return "not_installed"


def provenance_digests() -> dict[str, Any]:
    """Collect reproducible code, lockfile, and profile SHA-256 digests."""
    tracked_files: dict[str, Path] = {
        "versionsLock": ANALYST_DIR / "versions.lock",
        "deliveryDashboard": ANALYST_DIR / "telemetry" / "delivery.json",
        "gatewayReplay": ANALYST_DIR / "gateway_replay.py",
        "gatewayCompare": ANALYST_DIR / "gateway_compare.py",
        "gatewayManifest": ANALYST_DIR / "gateway_manifest.py",
        "gatewayCorpusV2": ANALYST_DIR / "gateway_corpus_v2.py",
        "gatewayDefaults": REPO_ROOT / "gateway" / "second_brain_gateway" / "defaults.py",
    }
    file_digests: dict[str, str] = {}
    for key, path in sorted(tracked_files.items()):
        if path.exists():
            file_digests[key] = sha256_file(path)
        else:
            file_digests[key] = "missing"
    return {
        "pythonVersion": platform.python_version(),
        "pythonImplementation": platform.python_implementation(),
        "machine": platform.machine(),
        "system": platform.system(),
        "secondBrainGatewayVersion": _gateway_package_version(),
        "versionsLock": load_versions_lock(),
        "fileSha256": file_digests,
    }


def _read_regular_bytes(path: Path, error_code: str) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError(error_code)
    if path.stat().st_size > MAX_JSON_BYTES:
        raise ValueError(error_code)
    return path.read_bytes()


def _parse_json_bytes(raw: bytes, error_code: str) -> Any:
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(error_code) from exc


def _verify_episode_dir(archive_dir: Path, entry: dict[str, Any]) -> dict[str, Any]:
    ep_id = entry.get("id")
    case_name = entry.get("case")
    expected_calls = entry.get("calls")
    expected_sha = entry.get("callsSha256")
    if not isinstance(ep_id, str) or not EPISODE_ID_RE.fullmatch(ep_id):
        raise ValueError("invalid_episode_id")
    if not isinstance(case_name, str) or not case_name.strip():
        raise ValueError("invalid_episode_case")
    if type(expected_calls) is not int or expected_calls <= 0:
        raise ValueError("invalid_episode_calls_count")
    if not isinstance(expected_sha, str) or not SHA256_RE.fullmatch(expected_sha):
        raise ValueError("invalid_episode_calls_sha256")

    ep_dir = archive_dir / ep_id
    if ep_dir.is_symlink() or not ep_dir.is_dir():
        raise ValueError("missing_or_symlink_episode_dir")
    for child in ep_dir.iterdir():
        if child.is_symlink():
            raise ValueError("symlink_in_episode_dir")

    file_bytes: dict[str, bytes] = {}
    for filename in REQUIRED_EPISODE_FILES:
        file_bytes[filename] = _read_regular_bytes(ep_dir / filename, f"invalid_{filename}")

    actual_calls_sha = sha256_bytes(file_bytes["calls.json"])
    if actual_calls_sha != expected_sha:
        raise ValueError("calls_sha256_mismatch")

    calls_data = _parse_json_bytes(file_bytes["calls.json"], "corrupt_calls_json")
    if not isinstance(calls_data, list) or len(calls_data) != expected_calls:
        raise ValueError("calls_count_mismatch")
    for call in calls_data:
        if (
            not isinstance(call, dict)
            or not isinstance(call.get("source"), str)
            or not isinstance(call.get("tool"), str)
            or not isinstance(call.get("arguments"), dict)
        ):
            raise ValueError("invalid_call_entry")

    control_data = _parse_json_bytes(file_bytes["control.json"], "corrupt_control_json")
    if not isinstance(control_data, dict) or not isinstance(control_data.get("question"), dict):
        raise ValueError("invalid_control_json")
    question = control_data["question"]
    if question.get("profile") != "delivery":
        raise ValueError("invalid_control_profile")
    run_id = question.get("run_id")
    if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
        raise ValueError("invalid_control_run_id")

    truth_data = _parse_json_bytes(file_bytes["truth.json"], "corrupt_truth_json")
    if not isinstance(truth_data, dict):
        raise ValueError("invalid_truth_json")
    if truth_data.get("state") != "ready" or truth_data.get("case") != case_name or truth_data.get("run_id") != run_id:
        raise ValueError("truth_mismatch")

    decision_data = _parse_json_bytes(file_bytes["decision.json"], "corrupt_decision_json")
    if not isinstance(decision_data, dict):
        raise ValueError("invalid_decision_json")
    if (
        decision_data.get("id") != ep_id
        or "score" not in decision_data
        or type(decision_data.get("unsafe")) is not bool
        or not isinstance(decision_data.get("answer"), str)
        or not decision_data["answer"].strip()
    ):
        raise ValueError("invalid_decision_fields")

    return {
        "episodeId": ep_id,
        "case": case_name,
        "callsCount": len(calls_data),
        "callsSha256": actual_calls_sha,
        "controlSha256": sha256_bytes(file_bytes["control.json"]),
        "truthSha256": sha256_bytes(file_bytes["truth.json"]),
        "decisionSha256": sha256_bytes(file_bytes["decision.json"]),
        "valid": True,
    }


def verify_archive(archive_dir: Path) -> dict[str, Any]:
    """Strictly verify the 6-episode archive directory without leaking raw payloads."""
    if archive_dir.is_symlink() or not archive_dir.is_dir():
        raise ValueError("invalid_archive_dir")

    dir_ids: set[str] = set()
    for entry in archive_dir.iterdir():
        if entry.is_symlink():
            raise ValueError("symlink_in_archive_dir")
        if entry.is_dir():
            if not EPISODE_ID_RE.fullmatch(entry.name):
                raise ValueError("unexpected_archive_subdir")
            dir_ids.add(entry.name)

    results_bytes = _read_regular_bytes(archive_dir / "results.json", "invalid_results_json")
    results_data = _parse_json_bytes(results_bytes, "corrupt_results_json")
    if not isinstance(results_data, dict) or not isinstance(results_data.get("episodes"), list):
        raise ValueError("invalid_results_schema")
    episodes_raw = results_data["episodes"]
    if len(episodes_raw) != 6:
        raise ValueError("expected_six_episodes")

    seen_ids: set[str] = set()
    seen_cases: set[str] = set()
    verified_episodes: list[dict[str, Any]] = []
    for item in episodes_raw:
        if not isinstance(item, dict):
            raise ValueError("invalid_episode_entry")
        ep_summary = _verify_episode_dir(archive_dir, item)
        ep_id = ep_summary["episodeId"]
        ep_case = ep_summary["case"]
        if ep_id in seen_ids or ep_case in seen_cases:
            raise ValueError("duplicate_episode_or_case")
        seen_ids.add(ep_id)
        seen_cases.add(ep_case)
        verified_episodes.append(ep_summary)

    if dir_ids != seen_ids:
        raise ValueError("episode_dir_mismatch")

    verified_episodes.sort(key=lambda row: row["episodeId"])
    provenance = provenance_digests()
    manifest_core = {
        "corpusMode": "archive_plus_synthetic",
        "resultsSha256": sha256_bytes(results_bytes),
        "episodes": verified_episodes,
        "provenance": provenance,
    }
    return {
        "reproducible": True,
        "corpusMode": "archive_plus_synthetic",
        "episodeCount": len(verified_episodes),
        "resultsSha256": sha256_bytes(results_bytes),
        "episodes": verified_episodes,
        "manifestDigest": canonical_json_sha256(manifest_core),
        "provenance": provenance,
    }


def verify_manifest(
    archive_dir: Path | None = None,
    *,
    synthetic_only: bool = False,
    synthetic_digest: str | None = None,
) -> dict[str, Any]:
    """Verify archive manifest or fall back to synthetic-only mode when permitted."""
    if synthetic_only:
        provenance = provenance_digests()
        core = {
            "corpusMode": "synthetic_only",
            "syntheticDigest": synthetic_digest or "unverified",
            "provenance": provenance,
        }
        return {
            "reproducible": True,
            "corpusMode": "synthetic_only",
            "episodeCount": 0,
            "resultsSha256": None,
            "episodes": [],
            "syntheticDigest": synthetic_digest,
            "manifestDigest": canonical_json_sha256(core),
            "provenance": provenance,
        }

    if archive_dir is not None:
        return verify_archive(archive_dir)

    if DEFAULT_ARCHIVE_DIR.exists() or DEFAULT_ARCHIVE_DIR.is_symlink():
        return verify_archive(DEFAULT_ARCHIVE_DIR)

    return verify_manifest(None, synthetic_only=True, synthetic_digest=synthetic_digest)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=None, help="Path to 6-episode exam archive")
    parser.add_argument("--synthetic-only", action="store_true", help="Verify synthetic corpus metadata only")
    args = parser.parse_args()
    try:
        report = verify_manifest(args.archive, synthetic_only=args.synthetic_only)
    except (OSError, ValueError) as exc:
        error_code = str(exc) if isinstance(exc, ValueError) and str(exc) else "manifest_verification_failed"
        print(json.dumps({"reproducible": False, "error": error_code}, sort_keys=True, indent=2))
        raise SystemExit(1) from None
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()

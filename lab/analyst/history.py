"""Pair one synthetic episode with and without sourced project history.

The two clients query a fresh example vault. No paths or credentials in the
input packet are ever used to open files, invoke commands or select a vault.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import secrets
import sys
import tempfile
import time
from typing import Any

if __package__:
    from .bridge import Stdio, instant, validate
    from .runtime import write
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from bridge import Stdio, instant, validate
    from runtime import write

from examples.analyst_vault import generate as create_vault
from second_brain.core import api as core
from second_brain.project_records import api as projects

Packet = dict[str, Any]
OBSERVATIONS = ("question", "observedAt", "metrics", "sampledOrders", "pricingForOneRequest", "releases", "code")
PRIOR = (
    (28, "Разбор старого эпизода", "При прошлом замедлении POST /orders подозревали перегрузку pricing. "
     "Для проверки гипотезы тогда не сохранили измерения."),
    (7, "Правило проверки магазина", "Для одного интервала сравниваем группы корзин по экземплярам. "
     "Сверяем число вызовов зависимости на заказ и длительность отдельного вызова. "
     "Попытку выпуска проверяем по готовности и реально обслуженным запросам."),
)


def _observations(data: Packet) -> Packet:
    if not {"shop-lab", "environment/v1"} <= set(data["environment"]["aliases"]):
        raise ValueError("Expected the synthetic shop-lab")
    if data.get("warnings") or data.get("errors") or not data["metrics"] or not data["sampledOrders"]:
        raise ValueError("Expected an unmodified episode with orders and metrics")
    start, end = [instant(data["question"][name]) for name in ("start", "end")]
    for field in ("sampledOrders", "pricingForOneRequest", "releases"):
        for event in data[field]:
            if event["environment"] != "shop-lab" or not start <= instant(event["timestamp"]) < end:
                raise ValueError("Observation outside shop-lab or the episode")
    if data["code"].get("repo", "shop/orders") != "shop/orders":
        raise ValueError("Unexpected repository")
    return {key: data[key] for key in OBSERVATIONS}


def _digest(data: Packet) -> str:
    canonical = json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return sha256(canonical.encode()).hexdigest()


def _seed(vault: Path, start: datetime) -> tuple[str, str]:
    ids = create_vault(vault)
    direction = ids["directions"]["it"]
    records = (core.read_record(path) for path in (vault / "Projects").glob("*.md"))
    project, = [rec["id"] for rec in records if "Маяк" in rec["aliases"] and rec["direction"] == direction]
    for days, title, text in PRIOR:
        date = (start.astimezone(timezone.utc).date() - timedelta(days=days)).isoformat()
        quote = f"{date} · {text}"
        path = core.create(vault, "note", title, quote, direction=direction)
        citation = dict(path=path.relative_to(vault).as_posix(), line=core.read_record(path)["body_start"], quote=quote)
        rev = projects.read_updates(vault, project)["revision"]
        projects.write_update(vault, project, revision=rev, field="event", date=date, text=quote, sources=[citation])
    return ids["environments"]["shop-lab"], project


def _context(vault: Path, env_id: str, project: str, include: bool) -> tuple[Packet, Packet]:
    calls = []
    with Stdio([sys.executable, "-B", "-m", "second_brain.mcp_server", "--vault", str(vault)]) as client:
        client.discover()

        def fetch(tool: str, **args: Any) -> Packet:
            validate("second-brain", tool, args)
            began = time.perf_counter_ns()
            reply = client.call(tool, **args)
            elapsed = time.perf_counter_ns() - began
            calls.append(dict(tool=tool, elapsedMs=round(elapsed / 1e6, 3), textBytes=len(reply.encode())))
            return json.loads(reply)

        page = fetch("record_get", type="note", match="shop-lab", limit=5)
        if page["truncated"] or [item["id"] for item in page["items"]] != [env_id]:
            raise ValueError("Ambiguous environment")
        card = fetch("record_get", id=env_id)
        card.pop("_path", None)
        if project not in card["body"] or not {"environment/v1", "shop-lab"} <= set(card["aliases"]):
            raise ValueError("Unexpected environment mapping")
        context: Packet = {"environment": card}
        checked = 0
        if include:
            history = fetch("plan_read", action="project_updates", id=project, limit=3)
            events = history["events"]
            if history["truncated"] or history["id"] != project or len(events) != 3:
                raise ValueError("Incomplete history")
            lines = []
            for event in events:
                source, = event["sources"]
                lines.append(dict(path=source["path"], start=source["line"], end=source["line"]))
            result = fetch("read_lines", items=lines, numbered=False)
            if result["errors"] or len(result["items"]) != len(lines):
                raise ValueError("Missing source")
            for event, ref, row in zip(events, lines, result["items"]):
                if row["text"] != event["text"] or any(row[key] != value for key, value in ref.items()):
                    raise ValueError("Source coordinates or text differ from the event")
                checked += 1
            context["projectHistory"] = history
    return context, dict(reads=len(calls), verifiedLines=checked, calls=calls,
                         elapsedMs=round(sum(c["elapsedMs"] for c in calls), 3),
                         textBytes=sum(c["textBytes"] for c in calls))


def generate(source: Path, destination: Path) -> dict[str, Any]:
    """Publish a pair and separate measurements after both MCP reads succeed."""
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("Choose a new output directory")
    if source.is_symlink() or not source.is_file() or source.stat().st_size > 2**21:
        raise ValueError("Expected an ordinary evidence file up to 2 MiB")
    raw = source.read_bytes()
    observations = _observations(json.loads(raw))
    start = instant(observations["question"]["start"])
    packets, measures = {}, {}
    with tempfile.TemporaryDirectory() as directory:
        vault = Path(directory).resolve() / "shop"
        env_id, project = _seed(vault, start)
        for include in (False, True):
            context, stats = _context(vault, env_id, project, include)
            name = secrets.token_hex(12) + ".json"
            packets[name] = dict(observations, **context)
            measures[name] = dict(withHistory=include, **stats)
    plain, enriched = packets.values()
    if plain != {k: v for k, v in enriched.items() if k != "projectHistory"}:
        raise ValueError("Control and treatment differ outside history")
    report = dict(sourceSha256=sha256(raw).hexdigest(), observationsSha256=_digest(observations),
                  scope="Second Brain tools/call only, UTF-8 reply text, excluding setup, discovery and inference",
                  sameExceptHistory=True, packets=measures)
    destination.mkdir(mode=0o700)
    for folder in ("packets", "private"):
        (destination / folder).mkdir(mode=0o700)
    for name in sorted(packets):
        path = destination / "packets" / name
        write(path, packets[name])
        content = path.read_bytes()
        measures[name].update(packetBytes=len(content), packetSha256=sha256(content).hexdigest())
    write(destination / "private/report.json", report)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path, help="Pre-redacted synthetic shop-lab evidence.json")
    parser.add_argument("destination", type=Path, help="New directory under an existing parent")
    args = parser.parse_args()
    try:
        generate(args.evidence, args.destination)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as exc:
        print(f"Check synthetic evidence, destination and MCP ({type(exc).__name__})", file=sys.stderr)
        return 2
    print(json.dumps({"packets": 2, "reviewer": "private/report.json"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

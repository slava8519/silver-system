"""Private checks that a successful load test is actually observable over MCP."""
from __future__ import annotations

import math
from typing import Any

if __package__:
    from .bridge import instant
    from .evidence import collect
    from .runtime import Lab, read, write
else:
    from bridge import instant
    from evidence import collect
    from runtime import Lab, read, write


def check_signals(packet: dict[str, Any], truth: dict[str, Any]) -> None:
    """Compare samples against the controller's independent counter snapshots."""
    if any(packet["question"][key] != truth[key] for key in ("start", "end")):
        raise ValueError("The packet belongs to another episode")
    panels = {row["panel"]: row["series"] for row in packet["metrics"]}
    orders, hops = packet["sampledOrders"], packet["pricingForOneRequest"]
    hidden = truth["case"] == "unknown"
    if hidden and (packet["releases"] or packet["code"].get("files") or
                   any(row.get("commit_sha") for row in orders + hops)):
        raise ValueError("Version information exposed in the unknown case")
    if not any(row["pricing_calls"] == len(hops) > 0 and
               all(h["request_id"] == row["request_id"] and h["service"] == "pricing" for h in hops)
               for row in orders):
        raise ValueError("No matching pricing calls")
    for number, phase in enumerate(truth["phases"]):
        start, end = (instant(phase[key]).timestamp() for key in ("start", "end"))
        # Scrapes and direct counter reads differ at process transitions.
        # Require a matching sample inside each stable phase and each group.
        for title, size, expected in (
            ("Orders · p95", "1", phase["control_p95_ms"] / 1000),
            ("Orders · p95", "8", phase["p95_ms"] / 1000),
            ("Pricing calls per successful order", "1", 1),
            ("Pricing calls per successful order", "8", phase["calls_per_order"]),
        ):
            values = [value for series in panels.get(title, []) if series["metric"].get("cart_size") == size
                      for timestamp, value in series["values"] if start <= timestamp < end]
            if not any(isinstance(v, (int, float)) and math.isclose(v, expected, rel_tol=0.25) for v in values):
                raise ValueError(f"No matching {title} sample for group {size}, phase {number + 1}")
        records = [row for row in orders if start <= instant(row["timestamp"]).timestamp() < end]
        if not records or any(r["service"] != "orders" or r["environment"] != "shop-lab" or
                              r["cart_size"] != 8 or r["pricing_calls"] != phase["calls_per_order"] for r in records):
            raise ValueError("Missing or unexpected order sample")
        if hidden:
            continue
        if any(row.get("commit_sha") != phase["sha"] for row in records):
            raise ValueError("Wrong serving revision")
        # Initial readiness precedes the requested time range.
        if number and not any(event.get("status") == "ready" and event.get("commit_sha") == phase["sha"]
                              and event.get("instance") == records[0]["instance"]
                              and event.get("pricing_delay_ms") == phase["delay_ms"]
                              and instant(event["timestamp"]).timestamp() <= start for event in packet["releases"]):
            raise ValueError("Missing readiness event for the serving instance")
        if not any(file["sha"] == phase["sha"] and file["path"] == "orders.py" and file["lines"]
                   for file in packet["code"].get("files", [])):
            raise ValueError("Missing source for a serving revision")


def capture(lab: Lab) -> dict[str, Any]:
    packet = collect(lab.path)
    check_signals(packet, read(lab.path / "truth.json"))
    path = lab.path / "evidence.json"
    write(path, packet)
    return {"path": str(path), "bytes": path.stat().st_size, "sampledOrders": len(packet["sampledOrders"])}


def publish(lab: Lab, question: dict[str, str]) -> None:
    """Only hand the question to the caller after a successful MCP readback."""
    path = lab.path / "question.json"
    write(path, question)
    try:
        capture(lab)
    except BaseException:
        path.unlink(missing_ok=True)
        truth = lab.path / "truth.json"
        write(truth, dict(read(truth), state="failed"))
        raise

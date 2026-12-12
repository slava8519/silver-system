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


def check_rollout(packet: dict[str, Any], phase: dict[str, Any], records: list[dict[str, Any]],
                  panels: dict[str, Any], number: int, case: str) -> None:
    start, end = (instant(phase[key]).timestamp() for key in ("start", "end"))
    events = [ev for ev in packet["releases"] if instant(ev["timestamp"]).timestamp() <= start]
    if "failed_sha" in phase:
        failed = phase["failed_sha"]
        rows = [r for r in panels["Order traffic by target"] if r["metric"].get("instance") == "orders-peer:8080"]
        coverage = [v for r in rows if r["metric"].get("panel_ref") == "availability"
                    for t, v in r["values"] if start + 15 <= t < end]
        traffic = [v for r in rows if "cart_size" in r["metric"]
                   for t, v in r["values"] if start + 15 <= t < end]
        if not coverage or any(v != 1 for v in coverage) or any(v != 0 for v in traffic):
            raise ValueError("Missing scrape coverage or observed traffic on the rejected target")
        if (not any(ev.get("commit_sha") == failed and ev["status"] == "failed"
                    and ev.get("http_status") == 503 and ev.get("instance") == phase["failed_instance"]
                    for ev in events) or any(row.get("commit_sha") == failed for row in packet["sampledOrders"])
                or any(ev.get("commit_sha") == failed and ev["status"] == "ready" for ev in events)):
            raise ValueError("Rejected build not distinguished from a live instance")
    peers = "peer_sha" in phase
    expected = {phase["instance"]: (phase["sha"], phase.get("primary_calls", phase["calls_per_order"]))}
    if peers:
        expected[phase["peer_instance"]] = phase["peer_sha"], phase["peer_calls"]
    if set(expected) != {row["instance"] for row in records}:
        raise ValueError("Missing or unknown serving instance")
    for row in records:
        instance = row["instance"]
        sha, calls = expected[instance]
        if (row["commit_sha"], row["pricing_calls"]) != (sha, calls):
            raise ValueError("Wrong per-instance version or call count")
        # A long-lived primary is already ready at the beginning of the window.
        secondary = peers and instance == phase["peer_instance"]
        if number and (secondary or case in ("duplicate", "combined")):
            target = "orders-peer:8080" if secondary else "orders:8080"
            if not any(ev.get("instance") == instance and ev["commit_sha"] == sha and ev["status"] == "ready"
                       and ev.get("target") == target and ev["pricing_delay_ms"] == phase["delay_ms"] for ev in events):
                raise ValueError("No matching successful rollout")
        files = {f["path"]: f["lines"] for f in packet["code"]["files"] if f["sha"] == sha}
        if not files.get("orders.py") or not files.get("service.py"):
            raise ValueError("Missing serving source")
        if phase["revision"] == "D" and not any(line["line"] == 116 and line["content"].strip() == "price_cart(items, quote)"
                                               for line in files["service.py"]):
            raise ValueError("Could not verify the repeated call on its serving SHA")
    if peers:
        for prefix, target in (("primary", "orders:8080"), ("peer", "orders-peer:8080")):
            for name, value in (("Order traffic by target", phase[prefix + "_count"] / (end - start)),
                                ("Orders · p95 by target", phase[prefix + "_p95_ms"] / 1000)):
                series = panels[name]
                if not any(isinstance(v, (int, float)) and math.isclose(value, v, rel_tol=0.25)
                           for row in series if row["metric"].get("instance") == target and
                           row["metric"].get("cart_size") == "8" for t, v in row["values"] if start + 15 <= t < end):
                    raise ValueError(f"{name} missing for {target}")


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
        # All rate[15s] windows must fit entirely inside the measured phase.
        # A collection of values from different timestamps cannot pass.
        matching = []
        for title, size, expected in (
            ("Orders · p95", "1", phase["control_p95_ms"] / 1000),
            ("Orders · p95", "8", phase["p95_ms"] / 1000),
            ("Pricing calls per successful order", "1", phase.get("control_calls", 1)),
            ("Pricing calls per successful order", "8", phase["calls_per_order"]),
        ):
            times = {t for series in panels.get(title, []) if series["metric"].get("cart_size") == size
                     for t, v in series["values"] if start + 15 <= t < end and
                     isinstance(v, (int, float)) and math.isclose(v, expected, rel_tol=0.25)}
            if not times:
                raise ValueError(f"No matching {title} sample for group {size}, phase {number + 1}")
            matching.append(times)
        if not set.intersection(*matching):
            raise ValueError("No simultaneous measurements for the two groups")
        records = [row for row in orders if start <= instant(row["timestamp"]).timestamp() < end]
        if not records or any(r["service"] != "orders" or r["environment"] != "shop-lab" or
                              r["cart_size"] != 8 for r in records):
            raise ValueError("Missing or unexpected order sample")
        if "instance" in phase:
            check_rollout(packet, phase, records, panels, number, truth["case"])
            continue
        if any(r["pricing_calls"] != phase["calls_per_order"] for r in records):
            raise ValueError("Unexpected call count")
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

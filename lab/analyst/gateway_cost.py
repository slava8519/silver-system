"""Operator-only synthetic measurements of engine work. Never accept a URL or query from a packet."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta
from http.client import HTTPConnection
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

if TYPE_CHECKING or __package__:
    from .runtime import Lab, read
else:
    from runtime import Lab, read

Row = dict[str, Any]


def fetch(lab: Lab, service: str, path: str, **params: Any) -> Row:
    """Only these generated loopback ports. No proxy environment, credentials or redirects."""
    port = lab.data["ports"][service]
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("Invalid lab port")
    http = HTTPConnection("127.0.0.1", port, timeout=8)
    try:
        http.request("GET", path + "?" + urlencode(params))
        reply = http.getresponse()
        if reply.status != 200:
            raise ValueError(f"{service} HTTP {reply.status}")
        raw = reply.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("Unexpected response size")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError("Unexpected response")
        return result
    finally:
        http.close()


def window(lab: Lab, question: Row) -> tuple[str, str, str]:
    if not lab.delivery or question.get("profile") != "delivery" or question["run_id"] != lab.project:
        raise ValueError("Expected a matching delivery episode")
    start, end = [datetime.fromisoformat(question[k].replace("Z", "+00:00")) for k in ("start", "end")]
    if not start.tzinfo or not end.tzinfo or not 30 <= (end - start).total_seconds() <= 600:
        raise ValueError("Only a bounded delivery episode is supported")
    return question["start"], question["end"], (start + timedelta(seconds=30)).isoformat().replace("+00:00", "Z")


def count(value: Any) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("Invalid engine counter")
    return value


def optional_count(value: Any) -> int | None:
    return count(value) if value is not None else None


def samples(lab: Lab, selector: str, start: str, end: str, step: int) -> Row:
    # Both aggregates usually return one series. Count backend work independently of the answer.
    expr = "sum(delivery_operations_total" + selector + ")"
    data = fetch(lab, "prometheus", "/api/v1/query_range",
                 start=start, end=end, query=expr, step=step, stats="all")["data"]
    stats = data["stats"]["samples"]
    points = sum(len(series["values"]) for series in data["result"])
    if not points or count(stats["totalQueryableSamples"]) == 0:
        raise ValueError("Empty calibration metric")
    return {"series": len(data["result"]), "points": points, "queryable": stats["totalQueryableSamples"],
            "peak": count(stats["peakSamples"]), "samplesRead": optional_count(stats.get("samplesRead"))}


def scan(lab: Lab, selector: str, start: str, end: str) -> Row:
    # A missing literal forces a scan. Even a single-row response cap gives no bound on that work.
    query = selector + ' |= "no-such-event-in-synthetic-delivery"'
    data = fetch(lab, "loki", "/loki/api/v1/query_range", query=query, start=start, end=end, limit=1)["data"]
    stats = data["stats"]["summary"]
    if data["result"] or count(stats["totalLinesProcessed"]) == 0:
        raise ValueError("Expected a non-empty scan and zero matching rows")
    return {"bytes": count(stats["totalBytesProcessed"]), "lines": stats["totalLinesProcessed"], "matches": 0}


def measure(lab: Lab) -> Row:
    lab.vault_path()
    start, end, brief = window(lab, read(lab.path / "question.json"))
    scope = 'environment="shop-lab",run_id="' + lab.project + '"'
    all_services = "{" + scope + "}"
    one = "{" + scope + ',service="assembly"}'
    return {
        "metrics": {"all": samples(lab, all_services, start, end, 5),
                    "assembly": samples(lab, one, start, end, 5),
                    "assembly15s": samples(lab, one, start, end, 15)},
        "logs": {"all": scan(lab, all_services, start, end), "assembly": scan(lab, one, start, end),
                 "first30s": scan(lab, one, start, brief)},
        "estimatedAssemblyBytes": optional_count(fetch(
            lab, "loki", "/loki/api/v1/index/stats", query=one, start=start, end=end,
        ).get("bytes")),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True)
    print(json.dumps(measure(Lab(parser.parse_args().run)), indent=2))

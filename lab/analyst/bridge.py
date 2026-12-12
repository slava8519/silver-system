"""Read-only stdio facade over one synthetic lab connection, never a production MCP."""
from __future__ import annotations

import json
import os
import re
import select
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any

if __package__:
    from .runtime import ROOT, Lab, read
else:
    from runtime import ROOT, Lab, read

TOOLS = {
    "second-brain": {"record_get", "vault_search", "read_lines", "plan_read"},
    "metrics-lab": {"get_dashboard_panel_queries", "query_prometheus"},
    "logs-lab": {"query_loki_logs", "query_loki_stats"},
    "code-lab": {"commit_read", "get_file_contents"},
}
LIMITS = {"metrics-lab": (7, 48), "logs-lab": (8, 48), "code-lab": (5, 32)}
DELIVERY_TOOLS = {**TOOLS, "traces-lab": {"get_tempo_trace"}}
DELIVERY_LIMITS = {**LIMITS, "metrics-lab": (12, 96), "logs-lab": (10, 96), "traces-lab": (5, 120)}
TIME_KEYS = {"metrics-lab": ("startTime", "endTime"), "logs-lab": ("startRfc3339", "endRfc3339")}


def upstream(lab: Lab, source: str) -> tuple[list[str], dict[str, str]]:
    if source not in (DELIVERY_TOOLS if lab.delivery else TOOLS):
        raise ValueError("Unknown lab source")
    env = os.environ.copy()
    if source == "second-brain":
        return [sys.executable, "-m", "second_brain.mcp_server", "--vault", str(lab.vault_path())], env
    secret = (lab.path / "secrets" / source.split("-")[0]).read_text().strip()
    if source == "code-lab":
        values = dict(GITEA_ACCESS_TOKEN=secret, GITEA_HOST="http://gitea:3000")
        entry, image = "/app/gitea-mcp", "GITEA_MCP_IMAGE"
        flags = ["-r", "--tools", "commit_read,get_file_contents"]
    else:
        values = dict(GRAFANA_SERVICE_ACCOUNT_TOKEN=secret, GRAFANA_URL="http://grafana:3000",
                      GRAFANA_USAGE_STATS="disabled")
        entry, image = "/app/mcp-grafana", "GRAFANA_MCP_IMAGE"
        tools = {"logs-lab": "loki", "traces-lab": "tempo", "metrics-lab": "dashboard,prometheus"}
        flags = ["--enabled-tools", tools[source], "--disable-write"]
    command = ["docker", "run", "--rm", "-i", "--network", lab.project + "_default",
               "--label", "sb.reader=" + lab.project, "--cap-drop=ALL", "--security-opt=no-new-privileges",
               "--read-only", "--tmpfs", "/tmp:rw,noexec,size=16m", "--entrypoint", entry]
    for key in values:
        command.extend(["-e", key])
    return command + [lab.data["images"][image], "-t", "stdio", *flags], dict(env, **values)


class Stdio:
    """Small synchronous client for the lab's pinned newline-delimited servers."""

    def __init__(self, command: list[str], env: dict[str, str] | None = None) -> None:
        self.proc = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, env=env, bufsize=0)
        self.pending = b""
        self.seq = 0

    def __enter__(self) -> Stdio:
        return self

    def __exit__(self, *exc: object) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        if self.proc.stdout:
            self.proc.stdout.close()

    def send(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode())
        if "id" not in msg:
            return None
        deadline = time.monotonic() + 15
        while True:
            while b"\n" not in self.pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([self.proc.stdout], [], [], remaining)[0]:
                    raise TimeoutError("MCP response timeout")
                block = os.read(self.proc.stdout.fileno(), 65536)
                if not block:
                    raise RuntimeError("MCP ended without a reply")
                self.pending += block
                if len(self.pending) > 2**20:
                    raise ValueError("MCP response exceeds 1 MiB")
            line, self.pending = self.pending.split(b"\n", 1)
            reply = json.loads(line)
            if reply.get("id") == msg["id"]:
                return reply

    def rpc(self, method: str, **params: Any) -> dict[str, Any]:
        self.seq += 1
        response = self.send(dict(jsonrpc="2.0", id=self.seq, method=method, params=params))
        if response is None or response.get("error"):
            raise RuntimeError(str((response or {}).get("error")))
        result = response["result"]
        if result.get("isError"):
            raise RuntimeError(str(result["content"])[:400])
        return result

    def discover(self) -> list[dict[str, Any]]:
        self.rpc("initialize", protocolVersion="2025-03-26", capabilities={},
                 clientInfo=dict(name="shop-check", version="1"))
        self.send(dict(jsonrpc="2.0", method="notifications/initialized"))
        result, seen, args = [], set(), {}
        for _ in range(10):
            page = self.rpc("tools/list", **args)
            result += page["tools"]
            cursor = page.get("nextCursor")
            if not cursor:
                return result
            if cursor in seen:
                raise RuntimeError("Repeated MCP cursor")
            seen.add(cursor)
            args = {"cursor": cursor}
        raise RuntimeError("Incomplete MCP catalog")

    def call(self, name: str, **arguments: Any) -> str:
        result = self.rpc("tools/call", name=name, arguments=arguments)
        return "\n".join(row["text"] for row in result["content"] if row["type"] == "text")


def instant(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("Use absolute RFC3339 timestamps")
    when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not when.tzinfo:
        raise ValueError("Timezone required")
    return when


def validate(source: str, name: str, args: dict[str, Any], window: dict[str, Any] | None = None) -> None:
    delivery = bool(window and window.get("profile") == "delivery")
    if name not in (DELIVERY_TOOLS if delivery else TOOLS).get(source, set()):
        raise ValueError("Not an allowed lab read")
    if source == "traces-lab":
        if (not window or args.get("datasourceUid") != "shop-tempo"
                or set(args) != {"datasourceUid", "trace_id", "start", "end"}
                or not re.fullmatch(r"[a-f0-9]{32}", args["trace_id"])
                or not instant(window["start"]) <= instant(args["start"]) < instant(args["end"]) <= instant(window["end"])):
            raise ValueError("Use shop-tempo, full trace ID and the supplied interval")
        return
    if source == "second-brain":
        if name == "plan_read" and args.get("action") != "project_updates":
            raise ValueError("Only project_updates is in scope")
        return
    if source == "code-lab":
        if (args.get("owner"), args.get("repo")) != ("shop", "orders"):
            raise ValueError("Use shop/orders")
        if name == "commit_read" and args.get("method") not in {"compare", "get"}:
            raise ValueError("Only get and compare by SHA")
        keys = ("base", "head") if name == "commit_read" and args["method"] == "compare" else ("sha",)
        if "ref" in args or any(not re.fullmatch("[0-9a-f]{40}", args.get(k, "")) for k in keys):
            raise ValueError("Use sha (not ref) for a file or commit, base/head for compare. Use full 40-digit SHAs.")
        if name == "get_file_contents" and not re.fullmatch(r"[a-zA-Z0-9_-]+(?:\.(?:py|md))?", args.get("path", "")):
            raise ValueError("Use a shop source file")
        if name == "get_file_contents" and args.get("with_lines") and args["path"] in ("service.py", "telemetry.py"):
            start, end = args.get("start_line", 1), args.get("end_line")
            if type(start) is not int or type(end) is not int or not 1 <= start <= end < start + 60:
                raise ValueError("For long numbered files request start_line and end_line, at most 60 lines per call")
        return
    if name == "get_dashboard_panel_queries":
        if args.get("uid") != ("delivery-flow" if delivery else "orders-latency"):
            raise ValueError("Use only this environment's dashboard")
        return
    if args.get("datasourceUid") != ("shop-prom" if source == "metrics-lab" else "shop-loki"):
        raise ValueError("Unexpected datasource")
    start, end = [instant(args.get(k, "")) for k in TIME_KEYS[source]]
    if not 0 < (end - start).total_seconds() <= 1800:
        raise ValueError("Use an interval of at most 30 minutes")
    if window and (start < instant(window["start"]) or end > instant(window["end"])):
        raise ValueError("Use only the supplied episode interval")
    if source == "logs-lab" and name == "query_loki_logs" and not 1 <= args.get("limit", 0) <= 50:
        raise ValueError("Supply limit between 1 and 50")
    if source == "metrics-lab" and (args.get("stepSeconds", 0) < 5 or args.get("queryType") != "range"):
        raise ValueError("Use queryType=range and stepSeconds >= 5")


def check_trace_response(result: dict[str, Any], args: dict[str, Any], window: dict[str, Any]) -> None:
    """Tempo can return an entire trace when only its lookup range was bounded."""
    content = result["content"]
    if len(content) != 1 or content[0]["type"] != "text":
        raise ValueError("Unexpected trace format")
    trace = json.loads(content[0]["text"])
    data = result["structuredContent"]
    spans = [s for service in trace["services"] for s in service["spans"]]
    if (trace["traceId"] != args["trace_id"] or data["traceId"] != args["trace_id"]
            or data["datasourceUid"] != "shop-tempo" or not spans
            or {s["spanId"] for s in spans} != {s["id"] for s in data["spans"]}):
        raise ValueError("Unexpected trace")
    start, end = [instant(args[k]).timestamp() * 1000 for k in ("start", "end")]
    for span in spans + data["spans"]:
        at = span["startTimeMs"]
        if (span["attributes"]["run_id"] != window["run_id"] or not start <= at < end
                or not at <= at + span["durationMs"] <= end):
            raise ValueError("Trace crosses the episode boundary")


def exam_lookback(expr: str) -> int:
    """Keep range selectors inside this exercise, including the first rate sample."""
    if not isinstance(expr, str) or re.search(r"@|\boffset\b", expr, re.IGNORECASE):
        raise ValueError("No PromQL time modifiers in an exam")
    selectors = re.findall(r"\[([1-9]|1[0-5])s\]", expr)
    if expr.count("[") != len(selectors) or expr.count("]") != len(selectors):
        raise ValueError("Use simple PromQL ranges of 1 to 15 seconds only")
    return max(map(int, selectors), default=0)


def exam_question(lab: Lab, episode: str) -> dict[str, Any]:
    """Resolve only a published question in this delivery lab, never its private key."""
    if not lab.delivery or not re.fullmatch(r"[a-f0-9]{16}", episode):
        raise ValueError("Invalid delivery episode")
    path = lab.path / "exam" / episode / "question.json"
    if path.resolve() != path or not path.is_file():
        raise ValueError("Missing or linked episode")
    task = read(path)
    if (task.get("profile") != "delivery" or task.get("run_id") != lab.project
            or not 0 < (instant(task["end"]) - instant(task["start"])).total_seconds() <= 1800):
        raise ValueError("Wrong delivery environment or interval")
    return task


class Reader:
    def __init__(self, lab: Lab, source: str, client: Stdio, episode: str | None = None) -> None:
        self.client, self.source = client, source
        self.tools = DELIVERY_TOOLS if lab.delivery else TOOLS
        self.limits = DELIVERY_LIMITS if lab.delivery else LIMITS
        self.calls, self.used, self.started = 0, 0, None
        self.lab, self.episode = lab, episode
        self.window = self.current_question()

    def current_question(self) -> dict[str, Any] | None:
        if self.episode is not None:
            return exam_question(self.lab, self.episode)
        path = self.lab.path / "question.json"
        return read(path) if path.is_file() else None

    def handle(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg["method"]
        if method not in {"initialize", "notifications/initialized", "ping", "tools/list", "tools/call"}:
            if "id" not in msg:
                return None
            return dict(jsonrpc="2.0", id=msg["id"], error=dict(code=-32601, message="Lab tools only"))
        if method == "tools/call":
            params = msg["params"]
            current = self.current_question()
            if self.window != current:
                raise ValueError("Lab episode changed. Reconnect in a new session.")
            if not current and self.source != "second-brain":
                raise ValueError("No current episode. Run a scenario, then reconnect.")
            validate(self.source, params["name"], params.get("arguments", {}), self.window)
            if params["name"] == "query_prometheus":
                # The pinned MCP parses whole RFC3339 seconds. Round inward so
                # clipping to a challenge never broadens the requested scope.
                args = params["arguments"]
                if self.episode:
                    first = instant(current["start"]) + timedelta(seconds=exam_lookback(args.get("expr")))
                    args["startTime"] = max(first, instant(args["startTime"])).isoformat()
                for key in TIME_KEYS[self.source]:
                    when = instant(args[key]).astimezone(timezone.utc)
                    if key == "startTime" and when.microsecond:
                        when += timedelta(seconds=1)
                    if key == "endTime" and not when.microsecond:
                        when -= timedelta(seconds=1)
                    args[key] = when.strftime("%Y-%m-%dT%H:%M:%SZ")
                if args["startTime"] > args["endTime"]:
                    raise ValueError("No complete seconds in this interval")
            self.calls += 1
            if self.started is None:
                self.started = time.monotonic()
            if self.source in self.limits and (self.calls > self.limits[self.source][0] or time.monotonic() - self.started > 300):
                raise ValueError("Reading budget exhausted")
        reply = self.client.send(msg)
        if reply is None or "result" not in reply:
            return reply
        result = reply["result"]
        if method == "initialize":
            result["capabilities"] = {"tools": {}}
            result["instructions"] = ("Read-only synthetic shop-lab. Events use UTC, service=orders, pricing, release. "
                                      "Dashboard orders-latency, shop-prom (range, stepSeconds>=5), shop-loki "
                                      "(limit<=50), shop/orders (sha for files, base/head for compare, 40 hex digits). "
                                      "For long numbered files use start_line and end_line (up to 60 lines). "
                                      "Use only the requested interval.")
            if self.tools is DELIVERY_TOOLS:
                result["instructions"] = ("Read-only delivery-lab, UTC. Grafana delivery-flow, shop-prom (range, "
                    "stepSeconds>=5), shop-loki (limit<=50), shop-tempo (trace_id, start, end), shop/orders "
                    "(40-digit sha). Use only the requested interval.")
        elif method == "tools/list":
            result["tools"] = [t for t in result["tools"] if t["name"] in self.tools[self.source]]
        elif method == "tools/call" and self.source in self.limits:
            if self.source == "traces-lab" and not result.get("isError"):
                check_trace_response(result, msg["params"]["arguments"], self.window or {})
            self.used += len(json.dumps(result, ensure_ascii=False).encode())
            if self.used > self.limits[self.source][1] * 1024:
                raise ValueError("Byte budget exhausted")
        return reply


def main() -> None:
    lab, source = Lab(sys.argv[1]), sys.argv[2]
    episode = sys.argv[3] if len(sys.argv) > 3 else None
    if episode is not None:
        exam_question(lab, episode)
    with Stdio(*upstream(lab, source)) as upstream_client:
        server = Reader(lab, source, upstream_client, episode)
        for line in sys.stdin:
            msg = json.loads(line)
            try:
                reply = server.handle(msg)
            except (ValueError, KeyError, TypeError, RuntimeError, OSError) as exc:
                reply = dict(jsonrpc="2.0", id=msg.get("id"), error=dict(code=-32602, message=str(exc)[:240]))
            if reply is not None:
                print(json.dumps(reply, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()

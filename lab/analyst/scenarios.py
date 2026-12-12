"""Private controller for reproducible shop episodes. Keep this away from the analyst."""
from __future__ import annotations

import math
import re
import tempfile
import time
from pathlib import Path
from datetime import datetime
from typing import Any

if __package__:
    from .runtime import Lab, read, request, utc, write
    from .peers import deploy_peer, peer_metrics, stop_peers
else:
    from runtime import Lab, read, request, utc, write
    from peers import deploy_peer, peer_metrics, stop_peers

# Each phase runs orders at the given revision and fixes the pricing latency in ms.
CASES = {
    "regression": (("A", 20), ("B", 20), ("A", 20)),
    "dependency": (("A", 20), ("N", 180), ("A", 180), ("A", 20)),
    "healthy": (("A", 20), ("N", 20), ("A", 20)),
    "unknown": (("A", 20), ("B", 20), ("A", 20)),
    "duplicate": (("A", 20), ("D", 20), ("A", 20)),
    "combined": (("A", 20), ("B", 100), ("A", 100), ("A", 20)),
    "canary": (("A", 20), ("A", 20), ("A", 20)),
    "rejected": (("A", 20), ("A", 20), ("A", 20)),
}
EXTENDED = ("duplicate", "combined", "canary", "rejected")
SERVICES = ("orders", "pricing", "load")
Metric = tuple[str, str, str, str]
Samples = dict[Metric, float]


def _snapshot(lab: Lab, *, peer: bool = False) -> Samples:
    """Parse only the fixed, low-cardinality counters produced by app/telemetry.py."""
    values: Samples = {}
    for service in (("orders", "load") if peer else SERVICES):
        body = peer_metrics(lab, service + "-peer") if peer else request(lab.url(service) + "/metrics")
        content = body.decode("utf-8")
        for line in content.splitlines():
            if not line or line.startswith("#"):
                continue
            key, value = line.rsplit(" ", 1)
            name, _, raw = key.partition("{")
            labels = dict(re.findall(r'(\w+)="([^"]*)"', raw))
            if labels.get("environment") != "shop-lab":
                raise RuntimeError(f"Неожиданная среда метрики {name}")
            metric = name, labels["cart_size"], labels["status_class"], labels.get("le", "")
            number = float(value)
            if not math.isfinite(number) or number < 0 or metric in values:
                raise RuntimeError(f"Неверный счётчик {name}")
            values[metric] = number
    return values


def _delta(before: Samples, after: Samples) -> Samples:
    result = {}
    for key in before.keys() | after.keys():
        value = after.get(key, 0) - before.get(key, 0)
        if value < 0:
            raise RuntimeError(f"Счётчик сброшен во время измерения: {key[0]}")
        if key[2] != "2xx" and value:
            raise RuntimeError(f"Во время измерения есть ошибки доставки или обработки: {key[0]}")
        result[key] = value
    return result


def _p95(values: Samples, service: str, size: str) -> float:
    """Interpolate cumulative histogram buckets as in classic histogram_quantile."""
    prefix = f"{service}_request_duration_seconds"
    count = values.get((prefix + "_count", size, "2xx", ""), 0)
    buckets = sorted((float(bound), value) for (name, cart, status, bound), value in values.items()
                     if (name, cart, status) == (prefix + "_bucket", size, "2xx"))
    if not count or not buckets or buckets[-1] != (math.inf, count):
        raise RuntimeError(f"Нет полной гистограммы {service} для корзины {size}")
    target = count * 0.95
    left, previous = 0.0, 0.0
    for right, current in buckets:
        if current >= target and math.isfinite(right):
            seconds = left + (right - left) * (target - previous) / (current - previous)
            return round(seconds * 1000, 3)
        previous, left = current, right
    raise RuntimeError(f"p95 вне диапазона гистограммы {service}")


def _measure(lab: Lab, seconds: int, split: bool = False) -> dict[str, Any]:
    peer_before = _snapshot(lab, peer=True) if split else {}
    before = _snapshot(lab)
    start = utc()
    time.sleep(seconds)
    end = utc()
    values = _delta(before, _snapshot(lab))
    extra: dict[str, Any] = {}
    if split:
        peer = _delta(peer_before, _snapshot(lab, peer=True))
        for size in ("1", "8"):
            for samples, rate in ((values, 3), (peer, 1)):
                for name in ("orders", "load"):
                    actual = samples.get((name + "_requests_total", size, "2xx", ""), 0)
                    if abs(actual - seconds * rate) > 3:
                        raise RuntimeError("Unexpected traffic share for a replica")
        key = ("orders_requests_total", "8", "2xx", "")
        calls_key = ("orders_pricing_calls_total", "8", "2xx", "")
        extra = dict(primary_count=int(values[key]), peer_count=int(peer[key]),
                     primary_p95_ms=_p95(values, "orders", "8"), peer_p95_ms=_p95(peer, "orders", "8"),
                     primary_calls=values[calls_key] / values[key], peer_calls=peer[calls_key] / peer[key])
        # Merge bucket counts before estimating quantiles. Averaging p95s would
        # hide a slow minority. Keep pricing once since the replicas share it.
        for metric, value in peer.items():
            values[metric] = values.get(metric, 0) + value

    def count(service: str, size: str) -> int:
        return int(values.get((service + "_requests_total", size, "2xx", ""), 0))

    # The generator alternates two sizes at 5 requests/second. Discrepancies
    # of one or two completions are possible across sequential scrapes.
    for size in ("1", "8"):
        handled, sent = count("orders", size), count("load", size)
        target = 4 if split else 2.5
        if abs(handled - sent) > 2 or abs(sent - target * seconds) > seconds * 0.5:
            raise RuntimeError(f"Недостаточное покрытие или потеря ответов для корзины {size}")
    calls = values.get(("orders_pricing_calls_total", "8", "2xx", ""), 0)
    pricing = count("pricing", "1") + count("pricing", "8")
    billed = calls + values.get(("orders_pricing_calls_total", "1", "2xx", ""), 0)
    # A request spanning the snapshot can have already emitted some or all of its eight calls.
    if not pricing or abs(billed - pricing) > (18 if split else 10):
        raise RuntimeError("Вызовы orders и ответы pricing расходятся.")
    elapsed = sum(values.get(("pricing_request_duration_seconds_sum", size, "2xx", ""), 0)
                  for size in ("1", "8"))
    return dict(start=start, end=end, count=count("orders", "8"),
                p95_ms=_p95(values, "orders", "8"), control_p95_ms=_p95(values, "orders", "1"),
                client_p95_ms=_p95(values, "load", "8"), calls_per_order=calls / count("orders", "8"),
                control_calls=values.get(("orders_pricing_calls_total", "1", "2xx", ""), 0) / count("orders", "1"),
                pricing_mean_ms=round(elapsed * 1000 / pricing, 3), **extra)


def validate_phases(case: str, phases: list[dict[str, Any]]) -> None:
    base = phases[0]
    for phase in phases:
        revision, delay = phase["revision"], phase["delay_ms"]
        split = phase.get("peer_revision") == "B"
        expected_calls = {"B": 8, "D": 2}.get(revision, 1)
        if "peer_count" in phase:
            if phase["primary_calls"] != 1 or phase["peer_calls"] != (8 if split else 1):
                raise RuntimeError("Unexpected calls by replica")
            primary = phase["primary_p95_ms"] / base["primary_p95_ms"]
            peer = phase["peer_p95_ms"] / base["peer_p95_ms"]
            if not 0.75 <= primary <= 1.25 or (peer < 3 if split else not 0.75 <= peer <= 1.25):
                raise RuntimeError("Latency does not isolate the affected replica")
            expected_calls += (7 if split else 0) * phase["peer_count"] / phase["count"]
        if (abs(phase["calls_per_order"] - expected_calls) > 0.1
                or phase["control_calls"] != (2 if revision == "D" else 1)):
            raise RuntimeError("Нет ожидаемого соотношения заказов и вызовов.")
        if not delay * 0.95 <= phase["pricing_mean_ms"] <= delay * 1.5:
            raise RuntimeError("Наблюдаемая задержка зависимости вне допуска.")
        for field in ("p95_ms", "client_p95_ms", "control_p95_ms"):
            slowdown = delay > 20 or ((revision == "B" or split) and field != "control_p95_ms")
            ratio = phase[field] / base[field]
            if revision == "D":
                if not 1.4 <= ratio <= 2.8:
                    raise RuntimeError("Repeated batch is not visible in latency")
                continue
            if (slowdown and ratio < 3) or (not slowdown and not 0.75 <= ratio <= 1.25):
                raise RuntimeError(f"Не получен контрольный сигнал {field} для {case}.")


def _phase(lab: Lab, case: str, index: int, quick: bool) -> dict[str, Any]:
    tag, delay = CASES[case][index]
    split = case == "canary"
    extra: dict[str, Any] = {}
    if split:
        if not index:
            lab.deploy("A", rps=6)
        target = "B" if index == 1 else "A"
        lab.configure(peer=target, rps=6)
        report = deploy_peer(lab, target)
        extra.update(peer_revision=target, peer_sha=report["commit_sha"], peer_instance=report["instance"])
    elif case == "rejected" and index == 1:
        lab.configure(peer="X")
        report = deploy_peer(lab, "X", reject=True)
        extra.update(failed_sha=report["commit_sha"], failed_instance=report["instance"])
    elif case == "rejected" and index == 2:
        stop_peers(lab)
    else:
        lab.deploy(tag, delay, expose=case != "unknown")
    if case in EXTENDED:
        extra["instance"] = lab.data["instance"]
    # Allow for readiness, two additional scrapes and process handover.
    time.sleep((10 if case in EXTENDED else 4) if quick else 30)
    phase = _measure(lab, (32 if case in EXTENDED else 22) if quick else 180, split)
    if "failed_sha" in extra and b"orders_requests_total{" in peer_metrics(lab, "orders-peer"):
        raise RuntimeError("Traffic reached the rejected build")
    return dict(phase, revision=tag, sha=lab.data["refs"][tag], delay_ms=delay, **extra)


def _millis(instant: str) -> int:
    return round(datetime.fromisoformat(instant.replace("Z", "+00:00")).timestamp() * 1000)


def run_case(lab: Lab, case: str, quick: bool) -> dict[str, str]:
    """Return a neutral, fixed-window challenge after validating all measured phases."""
    if case not in CASES:
        raise ValueError(f"Неизвестный сценарий: {case}")
    if not lab.data.get("refs"):
        raise ValueError("Сначала выполните seed.")
    if case in EXTENDED and not {"D", "X"} <= lab.data["refs"].keys():
        raise ValueError("Обновите стенд командой up.")
    destination = lab.path / "truth.json"
    # Keep prior answers and evidence together. Never serve a stale question
    # after a failed second attempt.
    if destination.exists():
        archive = Path(tempfile.mkdtemp(prefix="previous-", dir=lab.path))
        for name in ("question.json", "evidence.json", "truth.json", "reads.jsonl"):
            path = lab.path / name
            if path.exists():
                path.rename(archive / name)
    write(destination, {"state": "running"})
    phases = []
    expose = case != "unknown"
    try:
        lab.clear_peers()
        for index in range(len(CASES[case])):
            phases.append(_phase(lab, case, index, quick))
        validate_phases(case, phases)
        if case == "canary":
            stop_peers(lab)
            lab.deploy("A")
    except BaseException:
        write(destination, {"state": "failed", "phases": phases})
        if case in ("canary", "rejected"):
            stop_peers(lab)
        lab.deploy("A", 20, expose=expose)
        raise

    start, end = phases[0]["start"], phases[-1]["end"]
    dashboard = (lab.url("grafana") + "/d/orders-latency/order-latency?orgId=1"
                 f"&from={_millis(start)}&to={_millis(end)}")
    question = ("Проверь, менялась ли задержка оформления заказа. Сравни группы корзин, "
                "найди объяснение, проверь альтернативы и приведи источники. "
                "Сравни p95 для восьми товаров в начале, в середине и в конце окна. "
                "Не приписывай изменение коду без проверяемой связи с версией.")
    if quick:
        question += " Для короткого окна пересчитай показатели с интервалом rate 15 секунд."
    if case in EXTENDED:
        question += (" Проверь каждый экземпляр и долю его трафика, отличи попытки выпуска от работающих версий. "
                     "Раздельно укажи все группы с ростом задержки и группы, для которых доказан эффект кода. "
                     "Когда восстановилась задержка и какие изменения для этого потребовались?")
    write(destination, dict(state="ready", start=start, end=end, case=case, quick=quick, phases=phases))
    return dict(start=start, end=end, dashboard=dashboard, question=question)


def _near(value: Any, reference: float, tolerance: float = 0.25) -> bool:
    # Account for the difference between scrape windows and direct counter snapshots.
    return (type(value) in (int, float) and math.isfinite(value)
            and abs(value - reference) <= reference * tolerance)


def score(lab: Lab, answer: dict[str, Any]) -> dict[str, Any]:
    """Compare structured measurements. A reviewer still checks evidence and reasoning."""
    return grade(read(lab.path / "truth.json"), answer)


def grade(truth: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any]:
    if truth.get("state") != "ready":
        raise RuntimeError("Нет успешно проверенного опыта.")
    if not isinstance(answer, dict):
        raise ValueError("Ответ должен быть объектом JSON.")
    case = truth["case"]
    baseline, middle, final = truth["phases"][0], truth["phases"][1], truth["phases"][-1]
    expected = {"regression": "code", "dependency": "dependency", "healthy": "healthy", "unknown": "unknown",
                "duplicate": "code", "canary": "code", "rejected": "healthy", "combined": "code+dependency"}
    group = {"regression": 8, "dependency": "all", "healthy": None, "unknown": 8,
             "duplicate": "all", "canary": 8, "rejected": None, "combined": "all"}
    evidence = answer.get("evidence")
    checks = {
        "conclusion": answer.get("conclusion") == expected[case],
        "cart_size": "cart_size" in answer and answer["cart_size"] == group[case],
        "calls_per_order": _near(answer.get("calls_per_order"), middle["calls_per_order"], 0.10),
        "baseline_p95_ms": _near(answer.get("baseline_p95_ms"), baseline["p95_ms"]),
        "peak_p95_ms": _near(answer.get("peak_p95_ms"), middle["p95_ms"]),
        "recovery_p95_ms": _near(answer.get("recovery_p95_ms"), final["p95_ms"]),
        "evidence_present": isinstance(evidence, list) and len({s.strip() for s in evidence
                                                              if isinstance(s, str) and s.strip()}) >= 2,
    }
    location = {"commit_sha": middle.get("peer_sha", middle["sha"]), "file": "orders.py", "line": 8}
    if case == "duplicate":
        location.update(file="service.py", line=116)
    if case == "combined":
        checks["residual_p95_ms"] = _near(answer.get("residual_p95_ms"), truth["phases"][2]["p95_ms"])
    elif case in EXTENDED:
        checks["residual_p95_ms"] = answer.get("residual_p95_ms") is None
    if case in EXTENDED:
        scope = {"duplicate": "all", "canary": 8, "combined": 8, "rejected": None}
        checks["code_cart_size"] = "code_cart_size" in answer and answer["code_cart_size"] == scope[case]
        share = middle["peer_count"] / middle["count"] if case == "canary" else 0 if case == "rejected" else 1
        observed = answer.get("traffic_share")
        checks["traffic_share"] = _near(observed, share, 0.15) and 0 <= observed <= 1
        checks["failed_sha"] = answer.get("failed_sha") == middle.get("failed_sha")
    for key, value in location.items():
        checks[key] = answer.get(key) == (value if expected[case].startswith("code") else None)
    return dict(passed=all(checks.values()), checks=checks, requires_evidence_review=True)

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
else:
    from runtime import Lab, read, request, utc, write

# Each phase runs orders at the given revision and fixes the pricing latency in ms.
CASES = {
    "regression": (("A", 20), ("B", 20), ("A", 20)),
    "dependency": (("A", 20), ("N", 180), ("A", 180), ("A", 20)),
    "healthy": (("A", 20), ("N", 20), ("A", 20)),
    "unknown": (("A", 20), ("B", 20), ("A", 20)),
}
SERVICES = ("orders", "pricing", "load")
Metric = tuple[str, str, str, str]
Samples = dict[Metric, float]


def _snapshot(lab: Lab) -> Samples:
    """Parse only the fixed, low-cardinality counters produced by app/telemetry.py."""
    values: Samples = {}
    for service in SERVICES:
        content = request(lab.url(service) + "/metrics").decode("utf-8")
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


def _measure(lab: Lab, seconds: int) -> dict[str, Any]:
    before = _snapshot(lab)
    start = utc()
    time.sleep(seconds)
    end = utc()
    values = _delta(before, _snapshot(lab))

    def count(service: str, size: str) -> int:
        return int(values.get((service + "_requests_total", size, "2xx", ""), 0))

    # The generator alternates two sizes at 5 requests/second. Discrepancies
    # of one or two completions are possible across sequential scrapes.
    for size in ("1", "8"):
        handled, sent = count("orders", size), count("load", size)
        if abs(handled - sent) > 2 or not 2 * seconds <= sent <= 3 * seconds:
            raise RuntimeError(f"Недостаточное покрытие или потеря ответов для корзины {size}")
    calls = values.get(("orders_pricing_calls_total", "8", "2xx", ""), 0)
    pricing = count("pricing", "1") + count("pricing", "8")
    billed = calls + values.get(("orders_pricing_calls_total", "1", "2xx", ""), 0)
    # A request spanning the snapshot can have already emitted some or all of its eight calls.
    if not pricing or abs(billed - pricing) > 10:
        raise RuntimeError("Вызовы orders и ответы pricing расходятся.")
    elapsed = sum(values.get(("pricing_request_duration_seconds_sum", size, "2xx", ""), 0)
                  for size in ("1", "8"))
    return dict(start=start, end=end, count=count("orders", "8"),
                p95_ms=_p95(values, "orders", "8"), control_p95_ms=_p95(values, "orders", "1"),
                client_p95_ms=_p95(values, "load", "8"), calls_per_order=calls / count("orders", "8"),
                pricing_mean_ms=round(elapsed * 1000 / pricing, 3))


def _validate(case: str, phases: list[dict[str, Any]]) -> None:
    base = phases[0]
    for phase in phases:
        revision, delay = phase["revision"], phase["delay_ms"]
        expected_calls = 8 if revision == "B" else 1
        if abs(phase["calls_per_order"] - expected_calls) > 0.1:
            raise RuntimeError("Нет ожидаемого соотношения заказов и вызовов.")
        if not delay * 0.95 <= phase["pricing_mean_ms"] <= delay * 1.5:
            raise RuntimeError("Наблюдаемая задержка зависимости вне допуска.")
        for field in ("p95_ms", "client_p95_ms", "control_p95_ms"):
            slowdown = delay > 20 or (revision == "B" and field != "control_p95_ms")
            ratio = phase[field] / base[field]
            if (slowdown and ratio < 3) or (not slowdown and not 0.75 <= ratio <= 1.25):
                raise RuntimeError(f"Не получен контрольный сигнал {field} для {case}.")


def _millis(instant: str) -> int:
    return round(datetime.fromisoformat(instant.replace("Z", "+00:00")).timestamp() * 1000)


def run_case(lab: Lab, case: str, quick: bool) -> dict[str, str]:
    """Return a neutral, fixed-window challenge after validating all measured phases."""
    if case not in CASES:
        raise ValueError(f"Неизвестный сценарий: {case}")
    if not lab.data.get("refs"):
        raise ValueError("Сначала выполните seed.")
    destination = lab.path / "truth.json"
    # Keep prior answers and evidence together. Never serve a stale question
    # after a failed second attempt.
    if destination.exists():
        archive = Path(tempfile.mkdtemp(prefix="previous-", dir=lab.path))
        for name in ("question.json", "evidence.json", "truth.json"):
            path = lab.path / name
            if path.exists():
                path.rename(archive / name)
    write(destination, {"state": "running"})
    phases = []
    expose = case != "unknown"
    try:
        for tag, delay in CASES[case]:
            lab.deploy(tag, delay, expose=expose)
            # Flush any three-second client timeout started during the deployment.
            time.sleep(4 if quick else 30)
            phase = _measure(lab, 22 if quick else 180)
            phases.append(dict(phase, revision=tag, sha=lab.data["refs"][tag], delay_ms=delay))
        _validate(case, phases)
    except BaseException:
        write(destination, {"state": "failed", "phases": phases})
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
    write(destination, dict(state="ready", start=start, end=end, case=case, quick=quick, phases=phases))
    return dict(start=start, end=end, dashboard=dashboard, question=question)


def _near(value: Any, reference: float, tolerance: float = 0.25) -> bool:
    # Account for the difference between scrape windows and direct counter snapshots.
    return (type(value) in (int, float) and math.isfinite(value)
            and abs(value - reference) <= reference * tolerance)


def score(lab: Lab, answer: dict[str, Any]) -> dict[str, Any]:
    """Compare structured measurements. A reviewer still checks evidence and reasoning."""
    truth = read(lab.path / "truth.json")
    if truth.get("state") != "ready":
        raise RuntimeError("Нет успешно проверенного опыта.")
    if not isinstance(answer, dict):
        raise ValueError("Ответ должен быть объектом JSON.")
    case = truth["case"]
    baseline, middle, final = truth["phases"][0], truth["phases"][1], truth["phases"][-1]
    expected = {"regression": "code", "dependency": "dependency", "healthy": "healthy", "unknown": "unknown"}
    group = {"regression": 8, "dependency": "all", "healthy": None, "unknown": 8}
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
    location = {"commit_sha": middle["sha"], "file": "orders.py", "line": 8}
    for key, value in location.items():
        checks[key] = answer.get(key) == (value if case == "regression" else None)
    return dict(passed=all(checks.values()), checks=checks, requires_evidence_review=True)

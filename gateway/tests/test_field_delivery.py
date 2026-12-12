"""A delayed delivery needs a successful SQL write on the same courier attempt."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    from lab.analyst import gateway_field as field

RUN = "sba-delivery-12345678"
WINDOW = {"start": "2026-01-01T10:00:00Z", "end": "2026-01-01T10:00:28Z"}
SHA = "a" * 40


def event(span: str, parent: str, service: str, operation: str, status: int = 200, **extra: object) -> dict:
    return dict(span_id=span, parent_span_id=parent, service=service, operation=operation,
                status=status, timestamp="2026-01-01T10:00:20Z", run_id=RUN, order_id="order",
                trace_id="1" * 32, commit_sha=SHA, shop_id=2, item_count=8, environment="shop-lab", **extra)


def admitted() -> list[dict]:
    return [
        event("root", "", "master-api", "POST /orders", 202),
        event("shop", "root", "shops", "POST /shops"),
        event("check", "root", "products", "POST /products"),
        event("publish", "root", "master-api", "orders publish"),
    ]


def attempt(key: str, status: int, *, late: bool) -> list[dict]:
    events = [
        event(key, "publish", "assembly", "orders consume", status, product_calls=1, queue_ms=1200),
        event(key + "-pick", key, "products", "POST /products"),
        event(key + "-delivery", key, "courier", "POST /deliver", status),
        event(key + "-write", key + "-delivery", "courier", "INSERT deliveries", status),
    ]
    if status == 200:
        events[2].update(assembly_sha=SHA, replay=False)
    if late:
        for row in events:
            row["timestamp"] = "2026-01-01T10:00:30Z"
    return events


def sample(rows: list[dict]) -> dict:
    # Each 503 is corroborated by the second source. Matching IDs alone cannot prove a delivery.
    spans = [dict(id=r["span_id"], name=r["operation"], parentSpanId=r["parent_span_id"],
                  attributes={k: r[k] for k in ("commit_sha", "status", "order_id", "run_id")}) for r in rows]
    return field.sample(rows[0], rows, dict(traceId=rows[0]["trace_id"], spans=spans), WINDOW, RUN)


class DeliveryEvidenceTests(unittest.TestCase):
    def test_failed_attempt_cannot_establish_late_delivery(self) -> None:
        failed = admitted() + attempt("first", 503, late=True)
        with self.assertRaises(ValueError):
            sample(failed)
        for index in (0, 2, 3):
            events = attempt("first", 200, late=True)
            events[index]["status"] = 503
            with self.subTest(operation=events[index]["operation"]), self.assertRaises(ValueError):
                sample(admitted() + events)

    def test_insert_and_delivery_must_be_related_to_successful_assembly(self) -> None:
        changes = [(2, dict(service="shops")), (2, dict(parent_span_id="publish")),
                   (3, dict(service="products")), (3, dict(operation="SELECT deliveries")),
                   (3, dict(parent_span_id="first")), (2, dict(assembly_sha="b" * 40))]
        for index, change in changes:
            rows = attempt("first", 200, late=True)
            rows[index].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                sample(admitted() + rows)
        with self.assertRaises(ValueError):
            sample(admitted() + attempt("first", 200, late=True)[:-1])

    def test_admission_checks_cannot_disappear_in_a_retry(self) -> None:
        for index in (1, 2, 3):
            rows = admitted()
            rows.pop(index)
            with self.subTest(index=index), self.assertRaises(ValueError):
                sample(rows + attempt("first", 503, late=False) + attempt("second", 200, late=True))

    def test_only_the_completed_attempt_is_counted_even_if_rows_are_out_of_order(self) -> None:
        failed = attempt("first", 503, late=False)
        failed[0].update(commit_sha="b" * 40, queue_ms=15)
        success = attempt("second", 200, late=True)
        for events in (success, failed + success, list(reversed(failed + success))):
            with self.subTest(size=len(events)):
                result = sample(admitted() + events)
                self.assertEqual(result["productCalls"], 1)
                self.assertEqual(result["assemblySha"], SHA)
                self.assertEqual(result["queueMs"], 1200)
                self.assertTrue(result["delayed"])
        self.assertFalse(sample(admitted() + attempt("first", 200, late=False))["delayed"])
        with self.assertRaises(ValueError):
            sample(admitted() + attempt("first", 200, late=False) + success)

    def test_late_consumer_ack_does_not_make_an_on_time_delivery_late(self) -> None:
        events = attempt("first", 200, late=False)
        events[0]["timestamp"] = "2026-01-01T10:00:31Z"
        self.assertFalse(sample(admitted() + events)["delayed"])

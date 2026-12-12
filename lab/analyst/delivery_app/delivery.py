"""The master publishes once. The courier commits before assembly acknowledges."""
from __future__ import annotations

import json
import os
import socket
import time
from typing import Any, Iterator

STREAM = "orders"
GROUP = "assembly"
# Compare the payload on duplicate submissions, including concurrent HTTP retries.
PUBLISH = """
local previous = redis.call('GET', KEYS[2])
if previous then return previous end
redis.call('XADD', KEYS[1], '*', 'order', ARGV[1])
redis.call('SET', KEYS[2], ARGV[2])
return ARGV[2]
"""


class Orders:
    def __init__(self) -> None:
        import redis

        self.client = redis.Redis(host=os.getenv("REDIS_HOST", "redis"), password=os.environ["REDIS_PASSWORD"],
                                  decode_responses=True, socket_timeout=3, socket_connect_timeout=2)
        self.consumer = socket.gethostname()

    def join(self) -> None:
        import redis

        try:
            self.client.xgroup_create(STREAM, GROUP, "0-0", mkstream=True)
        except redis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    def depth(self) -> int:
        # Keep pending messages in the stream until the transaction below.
        return self.client.xlen(STREAM)

    def receipt(self, order_id: str) -> dict | None:
        raw = self.client.get(f"receipt:{order_id}")
        return json.loads(raw) if raw else None

    def publish(self, order: dict) -> dict:
        receipt = {key: order[key] for key in ("trace_id", "shop_id", "items")}
        saved = self.client.eval(PUBLISH, 2, STREAM, f"receipt:{order['order_id']}",
                                 json.dumps(order), json.dumps(receipt))
        return json.loads(saved)

    def deliveries(self) -> Iterator[tuple[str, dict] | None]:
        # A dead consumer may have committed in PostgreSQL but not yet acked.
        # Retry with the same order and trace. Never trim uncommitted entries.
        cursor, check_at = "0-0", 0.0
        while True:
            if time.monotonic() >= check_at:
                result = self.client.xautoclaim(STREAM, GROUP, self.consumer, 20000, cursor, count=1)
                cursor = result[0]
                check_at = time.monotonic() + (1 if cursor == "0-0" else 0)
                if result[1]:
                    key, fields = result[1][0]
                    yield key, json.loads(fields["order"])
                    continue
            rows = self.client.xreadgroup(GROUP, self.consumer, {STREAM: ">"}, count=1, block=500)
            if not rows:
                yield None
                continue
            key, fields = rows[0][1][0]
            yield key, json.loads(fields["order"])

    def complete(self, key: str) -> None:
        with self.client.pipeline(transaction=True) as batch:
            batch.xack(STREAM, GROUP, key)
            batch.xdel(STREAM, key)
            batch.execute()


class Deliveries:
    """An order ID identifies one committed handoff, even on consumer replay."""

    def connect(self) -> Any:
        import psycopg

        return psycopg.connect(connect_timeout=3, options="-c statement_timeout=3000 -c lock_timeout=1500")

    def initialize(self) -> None:
        with self.connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS deliveries (
                  order_id text PRIMARY KEY, payload jsonb NOT NULL,
                  received_at timestamptz NOT NULL DEFAULT clock_timestamp()
                )
            """)

    def ping(self) -> None:
        with self.connect() as conn:
            conn.execute("SELECT 1 FROM deliveries LIMIT 1")

    def fetch(self, order_id: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute("SELECT payload FROM deliveries WHERE order_id = %s", (order_id,)).fetchone()
        return row[0] if row else None

    def commit(self, order: dict) -> tuple[dict, bool]:
        """Return the persisted receipt and whether this handoff is a replay."""
        result = {k: order[k] for k in ("order_id", "trace_id", "shop_id", "product_calls",
                                        "assembly_sha", "queue_ms")}
        result.update(status="delivered", item_count=len(order["items"]))
        with self.connect() as conn:
            result["latency_ms"] = elapsed(order["start_ns"])
            inserted = conn.execute("INSERT INTO deliveries (order_id, payload) VALUES (%s, %s::jsonb) "
                                    "ON CONFLICT (order_id) DO NOTHING RETURNING payload",
                                    (order["order_id"], json.dumps(result))).fetchone()
            if inserted is not None:
                return inserted[0], False
            # A separate statement sees the winner of a concurrent insert.
            saved = conn.execute("SELECT payload FROM deliveries WHERE order_id = %s",
                                 (order["order_id"],)).fetchone()[0]
            if saved["trace_id"] != order["trace_id"]:
                raise ValueError("Order ID already belongs to a different trace")
        return saved, True


def elapsed(start_ns: int) -> float:
    return round((time.time_ns() - start_ns) / 1e6, 3)

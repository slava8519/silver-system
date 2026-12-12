"""Reversible PostgreSQL write faults for a private delivery exercise."""
from __future__ import annotations

if __package__:
    from .cluster import Cluster
    from .delivery_load import inside
else:
    from cluster import Cluster
    from delivery_load import inside


# Runs in the courier Pod, using its local driver and existing database access.
# The two DDL changes and the optional installation commit as one transaction.
# A failed change rolls back, so callers must always restore normal in finally.
SWITCH = """
from delivery import Deliveries
from hashlib import sha256
import json, os, sys

project, mode = sys.argv[1:]
expected = dict(RUN_ID=project, PGHOST="postgres", PGDATABASE="shop", PGUSER="shop")
if any(os.getenv(k) != v for k, v in expected.items()):
    raise RuntimeError("Unexpected delivery database context")
effects = {
    "normal": "",
    "slow": "PERFORM pg_catalog.pg_sleep(0.145);",
    "reject": "RAISE EXCEPTION USING ERRCODE = '55000', MESSAGE = 'Delivery write unavailable';",
}
effect = effects[mode]
# Identifiers contain only the fixed prefix and a digest of this lab's ID.
name = "sb_delivery_exam_" + sha256(project.encode()).hexdigest()[:24]
with Deliveries().connect() as conn:
    if conn.execute("SELECT current_database(), current_user").fetchone() != ("shop", "shop"):
        raise RuntimeError("Unexpected database or role")
    conn.execute(f"DROP TRIGGER IF EXISTS {name} ON public.deliveries")
    conn.execute(f"DROP FUNCTION IF EXISTS public.{name}()")
    if effect:
        conn.execute(f"CREATE FUNCTION public.{name}() RETURNS trigger LANGUAGE plpgsql "
                     f"AS $$ BEGIN {effect} RETURN NEW; END; $$")
        conn.execute(f"CREATE TRIGGER {name} BEFORE INSERT ON public.deliveries "
                     f"FOR EACH ROW EXECUTE FUNCTION public.{name}()")
print(json.dumps(mode))
"""


def set_mode(cluster: Cluster, mode: str) -> None:
    """Set a write-only fault, or remove this project's trigger and function."""
    if mode not in ("normal", "slow", "reject"):
        raise ValueError("Unknown delivery database mode")
    if not isinstance(cluster, Cluster) or not cluster.lab.delivery or cluster.name != cluster.lab.project:
        raise ValueError("A dedicated delivery cluster is required")
    if inside(cluster, "courier", SWITCH, cluster.name, mode) != mode:
        raise RuntimeError("Delivery database mode was not confirmed")

"""Look up a picking list using the products API."""
from __future__ import annotations

from typing import Callable


def picking_list(items: list[int], fetch: Callable[[list[int]], list[dict]]) -> list[dict]:
    return fetch(items)

"""Prices in whole cents."""
from __future__ import annotations

from typing import Callable


def price_cart(items: list[int], quote: Callable[[list[int]], int]) -> int:
    return quote(items)

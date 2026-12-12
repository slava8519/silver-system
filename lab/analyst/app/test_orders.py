from __future__ import annotations

import unittest

from orders import price_cart


class OrderTests(unittest.TestCase):
    def test_total_in_cents(self) -> None:
        for cart in ([1], [1, 2, 1], list(range(1, 9))):
            with self.subTest(cart=cart):
                total = price_cart(cart, lambda items: sum(100 * sku for sku in items))
                self.assertEqual(total, sum(cart) * 100)


if __name__ == "__main__":
    unittest.main()

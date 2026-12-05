import unittest

from main import main
from orders import make_quote


class CheckoutTest(unittest.TestCase):
    def test_invoice_flow(self):
        self.assertEqual(main(), {"quote": "20.00", "invoice": {"total_cents": 2200, "label": "22.00"}})

    def test_negative_price(self):
        with self.assertRaises(ValueError):
            make_quote([-1])

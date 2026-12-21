import unittest

from cart import Cart

PRICES = {"apple": 0.5, "pear": 0.75}


class CartTest(unittest.TestCase):
    def test_add_accumulates(self):
        cart = Cart(PRICES)
        cart.add("apple")
        cart.add("apple", 2)
        self.assertEqual(cart.items, {"apple": 3})
        self.assertAlmostEqual(cart.total(), 1.5)

    def test_unknown_sku(self):
        with self.assertRaises(KeyError):
            Cart(PRICES).add("plum")

    def test_remove_lowers_then_drops(self):
        cart = Cart(PRICES)
        cart.add("pear", 3)
        cart.remove("pear")
        self.assertEqual(cart.items, {"pear": 2})
        cart.remove("pear", 5)
        self.assertEqual(cart.items, {})

    def test_remove_missing(self):
        with self.assertRaises(KeyError):
            Cart(PRICES).remove("apple")


if __name__ == "__main__":
    unittest.main()

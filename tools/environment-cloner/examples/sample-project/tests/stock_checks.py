import unittest

from inventory import Stock


class StockTests(unittest.TestCase):
    def test_add_and_remove(self):
        s = Stock()
        self.assertEqual(s.add("apple", 3), 3)
        self.assertEqual(s.remove("apple", 2), 1)

    def test_cannot_oversell(self):
        s = Stock()
        s.add("pear")
        with self.assertRaises(ValueError):
            s.remove("pear", 5)


if __name__ == "__main__":
    unittest.main()

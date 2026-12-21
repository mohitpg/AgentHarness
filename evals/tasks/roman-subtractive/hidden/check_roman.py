import unittest

from roman import from_roman


class RomanTest(unittest.TestCase):
    def test_subtractive(self):
        self.assertEqual(from_roman("XIV"), 14)
        self.assertEqual(from_roman("MCMXCIV"), 1994)

    def test_additive(self):
        self.assertEqual(from_roman("MMXXVIII"), 2028)

    def test_lowercase(self):
        self.assertEqual(from_roman("iv"), 4)

    def test_invalid(self):
        for bad in ("", "ABC", "X1"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                from_roman(bad)


if __name__ == "__main__":
    unittest.main()

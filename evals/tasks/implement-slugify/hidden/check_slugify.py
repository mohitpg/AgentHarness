import unittest

from text_utils import slugify


class SlugifyTest(unittest.TestCase):
    def test_words(self):
        self.assertEqual(slugify("Hello, World!"), "hello-world")

    def test_accents_and_spaces(self):
        self.assertEqual(slugify("  Café au lait  "), "cafe-au-lait")

    def test_separators_collapse(self):
        self.assertEqual(slugify("a--b__c"), "a-b-c")

    def test_digits(self):
        self.assertEqual(slugify("2024 Plan v2"), "2024-plan-v2")

    def test_nothing_left(self):
        self.assertEqual(slugify("!!!"), "")


if __name__ == "__main__":
    unittest.main()

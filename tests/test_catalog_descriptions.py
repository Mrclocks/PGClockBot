import unittest
from types import SimpleNamespace as NS

from app.services.catalog_descriptions import category_intro, category_picker_body, category_plans_body, describe_items, with_category_intro, with_descriptions


class CatalogDescriptionTests(unittest.TestCase):
    def test_items_without_description_are_skipped(self) -> None:
        items = [NS(name="A", description=" "), NS(name="B", description=None)]
        self.assertEqual(with_descriptions("body", items), "body")

    def test_description_is_escaped_and_listed_under_name(self) -> None:
        text = with_descriptions("body", [NS(name="Gold <1>", description="<b>x</b>")])
        self.assertIn("<b>Gold &lt;1&gt;</b>\n&lt;b&gt;x&lt;/b&gt;", text)

    def test_long_description_is_clipped(self) -> None:
        self.assertLess(len(describe_items([NS(name="A", description="x" * 5000)])), 400)

    def test_category_intro_shows_escaped_name_and_description(self) -> None:
        intro = category_intro(NS(name="VIP <x>", description="<i>fast</i>", description_rich=None))
        self.assertEqual(intro, "<b>VIP &lt;x&gt;</b>\n&lt;i&gt;fast&lt;/i&gt;")

    def test_category_intro_without_description_shows_only_the_name(self) -> None:
        self.assertEqual(with_category_intro(NS(name="VIP", description=" "), "body"), "<b>VIP</b>\n\nbody")

    def test_a_long_category_description_is_whole_in_the_category_and_clipped_in_the_list(self) -> None:
        text = "خط اول\n\n• خط دوم\n" + "x" * 900 + "پایان"
        category = NS(name="VIP", description=text, description_rich=None)
        self.assertIn(text, category_intro(category))
        self.assertIn(text, category_plans_body(category, [], prompt="p"))
        listed = category_picker_body([category])
        self.assertIn("خط اول\n\n• خط دوم", listed)
        self.assertNotIn("پایان", listed)
        self.assertIn("…", listed)


if __name__ == "__main__":
    unittest.main()

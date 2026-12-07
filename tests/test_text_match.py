import unittest

from llm_test_support import ROOT  # noqa: F401

from tailoring.text_match import contains_term, number_appears, numbers_in_text


class ContainsTermTests(unittest.TestCase):
    def test_plain_terms_match_case_insensitively(self):
        self.assertTrue(contains_term("We use postgresql daily", "PostgreSQL"))
        self.assertTrue(contains_term("Experience with AWS", "aws"))

    def test_terms_do_not_match_inside_longer_words(self):
        self.assertFalse(contains_term("Strong JavaScript skills", "Java"))
        self.assertFalse(contains_term("Customers use Google Cloud", "Go"))
        self.assertFalse(contains_term("Trust and safety", "Rust"))

    def test_c_does_not_match_inside_c_sharp_or_c_plus_plus(self):
        self.assertFalse(contains_term("C# and C++ developers", "C"))
        self.assertTrue(contains_term("Embedded C and C++", "C"))

    def test_symbol_terms(self):
        self.assertTrue(contains_term("Strong C# skills", "C#"))
        self.assertTrue(contains_term("C++, Linux and Qt", "C++"))
        self.assertTrue(contains_term("C# and .NET experience", ".NET"))
        self.assertTrue(contains_term("Backend in Node.js.", "Node.js"))

    def test_terms_at_the_end_of_a_sentence_or_in_punctuation(self):
        self.assertTrue(contains_term("Experience with Go.", "Go"))
        self.assertTrue(contains_term("Languages (Go), tools", "Go"))
        self.assertTrue(contains_term("Go, Rust or Zig", "Go"))
        self.assertTrue(contains_term("Java/Kotlin services", "Java"))

    def test_hyphenated_compounds_do_not_match(self):
        self.assertFalse(contains_term("Go-to-market experience", "Go"))
        self.assertFalse(contains_term("C-level communication", "C"))

    def test_multi_word_terms_ignore_spacing(self):
        self.assertTrue(contains_term("Spring\n  Boot services", "Spring Boot"))
        self.assertFalse(contains_term("Springboot services", "Spring Boot"))

    def test_short_title_case_names_need_exact_casing(self):
        self.assertFalse(contains_term("we go live next week", "Go"))
        self.assertTrue(contains_term("Go services", "Go"))
        self.assertTrue(contains_term("Experience with Qt", "Qt"))
        # Short all-capital or lower-case names are not ordinary words, so casing is relaxed.
        self.assertTrue(contains_term("experience with sql", "SQL"))
        self.assertTrue(contains_term("Modelling in dbt", "dbt"))

    def test_empty_term_never_matches(self):
        self.assertFalse(contains_term("anything", ""))
        self.assertFalse(contains_term("anything", "   "))


class NumberTests(unittest.TestCase):
    def test_thousands_separators(self):
        self.assertEqual(numbers_in_text("$140,000 - $170,000"), {140000.0, 170000.0})

    def test_k_suffix_expands(self):
        self.assertEqual(numbers_in_text("$190K - $230K USD"), {190000.0, 230000.0})
        self.assertIn(150000.0, numbers_in_text("up to 150k"))

    def test_range_shorthand_expands_both_ends(self):
        found = numbers_in_text("120-150k")
        self.assertIn(120000.0, found)
        self.assertIn(150000.0, found)

    def test_plain_and_decimal_amounts(self):
        self.assertEqual(numbers_in_text("$85 to $100 per hour"), {85.0, 100.0})
        self.assertIn(85.5, numbers_in_text("$85.50 per hour"))

    def test_digits_glued_to_letters_or_dots_are_ignored(self):
        self.assertEqual(numbers_in_text("p99 latency on v1.5"), set())

    def test_k_must_be_a_unit_not_the_start_of_a_word(self):
        self.assertEqual(numbers_in_text("5 kids"), {5.0})

    def test_millions_and_billions_in_every_spelling_agree(self):
        for text in ("4.5M", "4.5 million", "4.5 Million", "4,500,000", "$4.5M"):
            with self.subTest(text=text):
                self.assertEqual(numbers_in_text(text), {4500000.0})
        self.assertEqual(numbers_in_text("2B users"), {2000000000.0})
        self.assertEqual(numbers_in_text("1.5 billion"), {1500000000.0})
        self.assertEqual(numbers_in_text("50 thousand"), {50000.0})
        self.assertEqual(numbers_in_text("10M+ users"), {10000000.0})

    def test_changing_the_unit_changes_the_number(self):
        self.assertNotEqual(numbers_in_text("4.5M"), numbers_in_text("4.5B"))
        self.assertNotEqual(numbers_in_text("4.5K"), numbers_in_text("4.5M"))

    def test_lowercase_m_and_b_and_glued_units_are_not_scales(self):
        self.assertEqual(numbers_in_text("5MB of logs"), {5.0})
        self.assertEqual(numbers_in_text("5 mb and 3b"), {5.0, 3.0})
        self.assertEqual(numbers_in_text("12 members"), {12.0})

    def test_scaled_ranges(self):
        found = numbers_in_text("1-2M requests")
        self.assertTrue({1000000.0, 2000000.0} <= found)

    def test_number_appears_uses_expanded_values(self):
        self.assertTrue(number_appears("Pay is $140,000 a year", 140000))
        self.assertTrue(number_appears("Pay is 140k a year", 140000))
        self.assertFalse(number_appears("Pay is $150,000 a year", 140000))


if __name__ == "__main__":
    unittest.main()

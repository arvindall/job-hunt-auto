import unittest

from llm_test_support import ROOT  # noqa: F401

from tailoring.tokens import TOKEN_DERIVATION, derive_numbers, tokenize


class TokenizeTests(unittest.TestCase):
    def test_symbol_names_survive(self):
        tokens = tokenize("Built services in C++ and C#, on .NET and Node.js.")
        for expected in ("c++", "c#", ".net", "node.js"):
            self.assertIn(expected, tokens)

    def test_c_is_not_confused_with_c_sharp_or_c_plus_plus(self):
        tokens = tokenize("Strong C# and C++ skills")
        self.assertNotIn("c", tokens)

    def test_joined_terms_stay_whole(self):
        tokens = tokenize("CI/CD pipelines and front-end work, plus C/C++ drivers")
        for expected in ("ci/cd", "front-end", "c/c++"):
            self.assertIn(expected, tokens)

    def test_sentence_punctuation_is_not_part_of_a_token(self):
        self.assertEqual(tokenize("Used Kafka."), ("kafka", "used"))
        self.assertIn("kafka", tokenize("(Kafka), RabbitMQ; Redis!"))

    def test_casing_is_folded(self):
        self.assertEqual(tokenize("PostgreSQL postgresql POSTGRESQL"), ("postgresql",))

    def test_tokens_must_contain_a_letter(self):
        tokens = tokenize("99.9% uptime, 50,000 users, 5+ years, 2019")
        self.assertEqual(tokens, ("uptime", "users", "years"))

    def test_alphanumeric_names_are_tokens(self):
        self.assertIn("ec2", tokenize("Ran jobs on EC2"))
        self.assertIn("p99", tokenize("Cut p99 latency"))

    def test_output_is_sorted_unique_and_deterministic(self):
        text = "Zeta alpha Alpha beta zeta"
        self.assertEqual(tokenize(text), ("alpha", "beta", "zeta"))
        self.assertEqual(tokenize(text), tokenize(text))

    def test_empty_and_symbol_only_text(self):
        self.assertEqual(tokenize(""), ())
        self.assertEqual(tokenize("--- ... ###"), ())

    def test_curly_apostrophe_joins_like_a_straight_one(self):
        self.assertIn("it\u2019s", tokenize("it\u2019s fine"))


class DeriveNumbersTests(unittest.TestCase):
    def test_shorthand_and_separators_agree(self):
        self.assertEqual(derive_numbers("10K requests"), derive_numbers("10,000 requests"))
        self.assertEqual(derive_numbers("10K requests"), (10000.0,))

    def test_version_and_label_numbers_glued_to_letters_are_ignored(self):
        self.assertEqual(derive_numbers("p99 latency on v1.5"), ())

    def test_sorted_unique(self):
        self.assertEqual(derive_numbers("3 services, 12 engineers, 3 regions"), (3.0, 12.0))

    def test_scales_are_expanded_so_unit_inflation_is_visible(self):
        self.assertEqual(derive_numbers("4.5M events"), derive_numbers("4.5 million events"))
        self.assertEqual(derive_numbers("4.5M events"), (4500000.0,))
        self.assertNotEqual(derive_numbers("4.5M events"), derive_numbers("4.5B events"))

    def test_version_names_the_current_rules(self):
        self.assertEqual(TOKEN_DERIVATION, "tokens-v2")


if __name__ == "__main__":
    unittest.main()

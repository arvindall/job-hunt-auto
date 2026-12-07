import time
import unittest

from llm_test_support import ROOT  # noqa: F401

from tailoring.skills import (
    AMBIGUOUS_WORDS,
    requirement_alternatives,
    satisfied_by,
    skill_keys,
)
from tailoring.tokens import surface_tokens, tokenize

# Gates fixed before the first run. Never loosen one to make a result pass: fix the matcher, or
# show that a label is wrong. The labelled set below is synthetic and was written alongside the
# matcher, so passing it guards against regressions and covers the known traps; it is not a
# measure of accuracy on real postings.
MIN_PRECISION = 0.95
MIN_RECALL = 0.90

# Skills the labelled cases are scored on: the matcher's output is compared with the label only
# for these, since every other word in a sentence also becomes a key.
PROBES = frozenset(
    """go java javascript typescript python c c# c++ r react spark nodejs swift ruby rails rust
    kafka postgresql redis sql mysql aws gcp kubernetes ci/cd .net docker terraform""".split()
)

# (context, text, probe skills that are really there)
LABELLED = [
    ("prose", "Worked at Google building JavaScript and Node.js tools with CI/CD on AWS/GCP.",
     {"javascript", "nodejs", "ci/cd", "aws", "gcp"}),
    ("prose", "Must go live faster and react to incidents without letting problems spark outages.", set()),
    ("prose", "Developed microservices in Go and React backed by PostgreSQL and Redis.",
     {"go", "react", "postgresql", "redis"}),
    ("prose", "Implemented C# and .NET worker services plus C++ bindings and Kubernetes operators.",
     {"c#", ".net", "c++", "kubernetes"}),
    ("prose", "Trained statistical models in R and built PySpark ETL jobs.", {"r", "spark"}),
    ("prose", "Our team must react quickly, go live on schedule, spark interest across units, and "
              "ensure swift delivery of every node in the workflow.", set()),
    ("prose", "Built services in Go, shipped Spark jobs and Swift iOS apps.", {"go", "spark", "swift"}),
    ("prose", "Frontend work in JavaScript and React.", {"javascript", "react"}),
    ("prose", "R&D partnerships and Plan C budgeting.", set()),
    ("prose", "Embedded C and C++ firmware.", {"c", "c++"}),
    ("prose", "Wrote Rust, Go-to-market plans and Ruby on Rails apps.", {"rust", "rails", "ruby"}),
    ("prose", "Moved to Spark and Kafka streaming.", {"spark", "kafka"}),
    ("prose", "Led the Go migration.", {"go"}),
    ("prose", "Customers use Google Cloud and we integrate with it.", {"gcp"}),
    ("prose", "Strong C# skills and some C++ are required.", {"c#", "c++"}),
    ("prose", "Sparked interest in Swiftly changing markets.", set()),
    ("prose", "Wrote Java and JavaScript services and avoided TypeScript.", {"java", "javascript", "typescript"}),
    ("prose", "Used Python, Go & Rust.", {"python", "go", "rust"}),
    ("prose", "Wrote JS tooling.", set()),
    ("list", "Go, Python, C/C++, SQL (Postgres, MySQL)", {"go", "python", "c", "c++", "sql", "postgresql", "mysql"}),
    ("list", "AWS, Kubernetes, Docker, CI/CD, Terraform", {"aws", "kubernetes", "docker", "ci/cd", "terraform"}),
    ("list", "Node, React, Spark, Swift, Ruby, R, C", {"nodejs", "react", "spark", "swift", "ruby", "r", "c"}),
    ("list", "JS, TS, Py", {"javascript", "typescript", "python"}),
    ("list", "Golang, K8s, Postgres", {"go", "kubernetes", "postgresql"}),
    ("list", "Java, JavaScript", {"java", "javascript"}),
]


class LabelledMatchingTests(unittest.TestCase):
    def test_precision_and_recall_meet_the_pre_set_gates(self):
        true_pos = false_pos = false_neg = 0
        misses = []
        for context, text, expected in LABELLED:
            found = skill_keys(text, context) & PROBES
            true_pos += len(found & expected)
            false_pos += len(found - expected)
            false_neg += len(expected - found)
            if found != expected:
                misses.append((text[:50], sorted(found ^ expected)))
        precision = true_pos / (true_pos + false_pos)
        recall = true_pos / (true_pos + false_neg)
        self.assertGreaterEqual(precision, MIN_PRECISION, misses)
        self.assertGreaterEqual(recall, MIN_RECALL, misses)

    def test_every_ambiguous_word_has_labelled_coverage_both_ways(self):
        positives = {k for _, _, expected in LABELLED for k in expected}
        wanted = {"go", "react", "spark", "swift", "ruby", "r", "c", "nodejs"}
        self.assertTrue(wanted <= positives)
        self.assertEqual(AMBIGUOUS_WORDS, {"go", "react", "spark", "node", "swift", "ruby", "r", "c"})


class SubstringAndEnglishTrapTests(unittest.TestCase):
    """Each trap must be right every time, not just on average."""

    def test_java_is_not_found_inside_javascript(self):
        self.assertNotIn("java", skill_keys("Strong JavaScript skills", "prose"))
        self.assertNotIn("java", skill_keys("JavaScript, TypeScript", "list"))

    def test_go_is_not_found_inside_google_or_go_to_market(self):
        self.assertNotIn("go", skill_keys("Customers use Google Cloud", "prose"))
        self.assertNotIn("go", skill_keys("Go-to-market experience", "prose"))
        self.assertNotIn("go", skill_keys("Google, Goldman", "list"))

    def test_c_is_not_found_inside_c_sharp_or_c_plus_plus(self):
        for context in ("prose", "list"):
            self.assertNotIn("c", skill_keys("C# and C++", context))

    def test_rust_and_intern_are_not_found_inside_longer_words(self):
        self.assertNotIn("rust", skill_keys("Trust and safety", "prose"))
        self.assertNotIn("intern", skill_keys("Internal tools", "prose"))

    def test_the_english_word_node_is_not_nodejs_even_though_node_aliases_to_it(self):
        # The policy runs on the word as written, before the alias: checking the alias
        # instead would never fire for this word.
        self.assertNotIn("nodejs", skill_keys("every node in the workflow", "prose"))
        self.assertIn("nodejs", skill_keys("Node.js services", "prose"))
        self.assertIn("nodejs", skill_keys("Node", "list"))

    def test_react_to_incidents_is_not_react(self):
        self.assertNotIn("react", skill_keys("Wrote runbooks so teams can react to incidents faster.", "prose"))
        self.assertNotIn("react", skill_keys("React to incidents quickly", "prose"))
        self.assertIn("react", skill_keys("Built dashboards in React", "prose"))

    def test_in_a_skill_list_every_word_counts(self):
        self.assertTrue({"go", "react", "r", "c"} <= skill_keys("Go, React, R, C", "list"))

    def test_sentence_initial_ambiguous_words_need_a_technical_noun(self):
        self.assertNotIn("go", skill_keys("Go live next week.", "prose"))
        self.assertIn("go", skill_keys("Go services handled the traffic.", "prose"))

    def test_unknown_context_is_rejected(self):
        with self.assertRaises(ValueError):
            skill_keys("Go", "other")


class AliasTests(unittest.TestCase):
    def test_aliases_collapse_spellings(self):
        self.assertIn("go", skill_keys("Golang", "list"))
        self.assertIn("postgresql", skill_keys("Postgres and PostgreSQL", "prose"))
        self.assertIn("kubernetes", skill_keys("K8s", "list"))
        self.assertIn("gcp", skill_keys("Google Cloud Platform", "prose"))
        self.assertIn("aws", skill_keys("Amazon Web Services", "prose"))
        self.assertIn("spark", skill_keys("Apache Spark", "prose"))
        self.assertIn(".net", skill_keys("ASP.NET", "prose"))

    def test_short_forms_are_trusted_only_in_lists(self):
        self.assertIn("javascript", skill_keys("JS", "list"))
        self.assertNotIn("javascript", skill_keys("JS", "prose"))

    def test_slash_terms_split_unless_they_are_one_thing(self):
        self.assertTrue({"aws", "gcp"} <= skill_keys("AWS/GCP", "prose"))
        self.assertTrue({"c", "c++"} <= skill_keys("C/C++", "list"))
        keys = skill_keys("CI/CD pipelines", "prose")
        self.assertIn("ci/cd", keys)
        self.assertNotIn("ci", keys)
        self.assertNotIn("cd", keys)

    def test_a_slash_pair_with_a_clear_technology_vouches_for_an_ambiguous_word_in_prose(self):
        self.assertTrue({"c", "c++"} <= skill_keys("Wrote drivers in C/C++", "prose"))

    def test_bracketed_examples_on_the_resume_side_all_count(self):
        keys = skill_keys("SQL (Postgres, MySQL)", "list")
        self.assertTrue({"sql", "postgresql", "mysql"} <= keys)

    def test_results_are_deterministic_and_immutable(self):
        first = skill_keys("Go, Python and Kafka", "list")
        self.assertEqual(first, skill_keys("Go, Python and Kafka", "list"))
        self.assertIsInstance(first, frozenset)


class RequirementTests(unittest.TestCase):
    def test_alternatives(self):
        cases = {
            "AWS/GCP": ("aws", "gcp"),
            "Go or Rust": ("go", "rust"),
            "CI/CD": ("ci/cd",),
            "C/C++": ("c", "c++"),
            "SQL (Postgres, MySQL)": ("sql",),
            "Node.js": ("nodejs",),
            "Node": ("nodejs",),
            "Golang": ("go",),
            "Google Cloud": ("gcp",),
            "Spring Boot": ("spring boot",),
            "REST APIs": ("rest apis",),
            "JS": ("javascript",),
            "TCP/IP": ("tcp/ip",),
            "  Python  ": ("python",),
            ".NET": (".net",),  # a leading dot is part of the name; it used to be stripped to "net"
            "ASP.NET": (".net",),
            "dotnet": (".net",),
            "Go.": ("go",),  # a trailing full stop is punctuation
            "Node.js.": ("nodejs",),
        }
        for skill, expected in cases.items():
            with self.subTest(skill=skill):
                self.assertEqual(requirement_alternatives(skill), expected)

    def test_a_skill_written_in_a_skills_list_satisfies_the_same_requirement(self):
        # The two halves of matching (what a resume provides, what a job asks for) must agree on
        # every spelling, or a skill the candidate has is reported as a gap.
        for label in (
            "Go", "Python", "C#", "C++", ".NET", "ASP.NET", "Node.js", "CI/CD", "Postgres", "K8s",
            "Google Cloud", "Terraform", "SQL (Postgres, MySQL)", "AWS/GCP",
        ):
            with self.subTest(label=label):
                alternatives = requirement_alternatives(label)
                self.assertTrue(satisfied_by(alternatives, skill_keys(label, "list"), label), alternatives)

    def test_any_one_alternative_is_enough(self):
        self.assertTrue(satisfied_by(("aws", "gcp"), frozenset({"gcp"}), "gcp"))
        self.assertFalse(satisfied_by(("aws", "gcp"), frozenset({"azure"}), "azure"))

    def test_a_multi_word_requirement_can_be_met_by_the_literal_phrase(self):
        self.assertTrue(satisfied_by(("rest apis",), frozenset(), "Designed REST APIs for billing"))
        self.assertFalse(satisfied_by(("rest apis",), frozenset(), "Designed rest of the billing apis"))

    def test_a_single_word_requirement_is_never_met_by_a_substring(self):
        self.assertFalse(satisfied_by(("java",), skill_keys("JavaScript", "prose"), "JavaScript"))


class SurfaceTokenTests(unittest.TestCase):
    def test_surface_tokens_agree_with_tokenize_and_keep_case_and_position(self):
        text = "Built C++ and Node.js services in Go. Used CI/CD, v1.5 and .NET."
        surface = surface_tokens(text)
        self.assertEqual(
            tuple(sorted({t.surface.casefold() for t in surface if any(c.isalpha() for c in t.surface)})),
            tokenize(text),
        )
        go = next(t for t in surface if t.surface == "Go")
        self.assertEqual(text[go.start : go.end], "Go")


class HostileInputTests(unittest.TestCase):
    SLOW_SECONDS = 2.0

    def assert_fast(self, text, context="prose"):
        start = time.perf_counter()
        skill_keys(text, context)
        self.assertLess(time.perf_counter() - start, self.SLOW_SECONDS)

    def test_long_inputs_are_matched_quickly(self):
        self.assert_fast("Go " * 40_000)  # every word is ambiguous and needs context
        self.assert_fast("in Go and R, " * 10_000)
        self.assert_fast("a" * 100_000)
        self.assert_fast("a/" * 50_000)
        self.assert_fast("C " * 40_000, "list")


if __name__ == "__main__":
    unittest.main()

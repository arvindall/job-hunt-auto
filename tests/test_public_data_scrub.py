import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_public_data.py"
sys.path.insert(0, str(SCRIPT.parent))

from check_public_data import DEFAULT_TERMS_FILE, configured_terms, findings_for_text, normalise_term, scan


class PublicDataScrubTests(unittest.TestCase):
    def test_allows_non_personal_text(self) -> None:
        self.assertEqual(findings_for_text("A public synthetic fixture.", []), [])

    def test_detects_email_address(self) -> None:
        email = "candidate" + "@" + "example.org"
        self.assertEqual(
            findings_for_text(f"Contact {email}", []),
            ["email address"],
        )

    def test_allows_warp_attribution_address(self) -> None:
        email = "agent" + "@" + "warp.dev"
        self.assertEqual(findings_for_text(f"Author {email}", []), [])

    def test_detects_north_american_phone_number(self) -> None:
        phone = "604" + "-555-0100"
        self.assertEqual(
            findings_for_text(f"Call {phone}", []),
            ["phone number"],
        )

    def test_detects_credential_signature(self) -> None:
        token = "gsk_" + ("x" * 20)
        self.assertEqual(
            findings_for_text(f"Token {token}", []),
            ["credential signature"],
        )

    def test_detects_configured_term_case_insensitively_and_names_it_by_number(self) -> None:
        # The finding says which term matched by position, never by text: a real name must not
        # reach terminal output or logs. (It used to print the term itself.)
        findings = findings_for_text("Candidate Name", ["something else", "candidate name"])
        self.assertEqual(findings, ["configured personal term #2"])
        self.assertNotIn("candidate", " ".join(findings).casefold())


class WordTermTests(unittest.TestCase):
    """`word:<term>` matches a term only as a whole word, in any case. A plain line matches anywhere,
    so a short term (a company's core name) floods the scan with hits inside ordinary words."""

    def hits(self, text: str, *lines: str) -> list[str]:
        terms = [term for term in map(normalise_term, lines) if term]
        return findings_for_text(text, terms)

    def test_a_whole_word_matches_in_any_case_and_next_to_punctuation(self) -> None:
        for text in ("ant", "Ant colony", "an ANT.", "(ant)", "ant-farm", "red,ant,black", "the\nant\n", "x ant"):
            with self.subTest(text=text):
                self.assertEqual(self.hits(text, "word:ant"), ["configured personal term #1"])

    def test_the_same_letters_inside_a_longer_word_do_not_match(self) -> None:
        # An underscore, a digit and an accented letter all count as part of a word.
        for text in ("pantry", "giant", "antler", "ant_farm", "_ant", "ant2", "2ant", "Plants", "\u00e9ant"):
            with self.subTest(text=text):
                self.assertEqual(self.hits(text, "word:ant"), [])

    def test_a_plain_line_still_matches_inside_words(self) -> None:
        self.assertEqual(self.hits("pantry", "ant"), ["configured personal term #1"])

    def test_numbering_counts_word_and_plain_lines_together(self) -> None:
        lines = ("word:ant", "zebra", "word:Bee")
        self.assertEqual(self.hits("Ant, zebra, BEE", *lines), [f"configured personal term #{n}" for n in (1, 2, 3)])
        self.assertEqual(self.hits("plants, zebras", *lines), ["configured personal term #2"])  # plain matches inside zebras
        self.assertEqual(self.hits("a bee", *lines), ["configured personal term #3"])

    def test_punctuation_in_a_word_is_literal(self) -> None:
        self.assertEqual(self.hits("Acme Ltd.", "word:ltd."), ["configured personal term #1"])
        self.assertEqual(self.hits("Acme Ltd. is hiring", "word:ltd."), ["configured personal term #1"])
        self.assertEqual(self.hits("Acme Ltdx", "word:ltd."), [])  # a dot is a dot, not any character
        self.assertEqual(self.hits("Acme Ltd.com", "word:ltd."), [])  # followed by a word character
        self.assertEqual(self.hits("a+b", "word:a+b"), ["configured personal term #1"])
        self.assertEqual(self.hits("aab", "word:a+b"), [])  # a plus is a plus, not a repeat

    def test_a_word_line_may_hold_several_words(self) -> None:
        self.assertEqual(self.hits("The ACME Corp.", "word:acme corp"), ["configured personal term #1"])
        self.assertEqual(self.hits("Acme Corporation", "word:acme corp"), [])

    def test_the_prefix_is_case_insensitive_and_spaces_around_the_word_are_ignored(self) -> None:
        self.assertEqual(normalise_term("Word:Ant"), "word:ant")
        self.assertEqual(normalise_term("  WORD:   Bee   "), "word:bee")
        self.assertEqual(normalise_term("word:cat"), "word:cat")
        self.assertEqual(self.hits("a bee", "  WORD:   Bee   "), ["configured personal term #1"])

    def test_an_empty_word_is_dropped_and_never_matches_everything(self) -> None:
        self.assertIsNone(normalise_term("word:"))
        self.assertIsNone(normalise_term("WORD:   "))
        self.assertIsNone(normalise_term("   "))
        self.assertEqual(self.hits("anything at all", "word:", "word:   "), [])

    def test_only_a_leading_prefix_counts(self) -> None:
        self.assertEqual(normalise_term("keyword:ant"), "keyword:ant")  # a plain line that happens to contain it
        self.assertEqual(normalise_term("sword:fish"), "sword:fish")
        self.assertEqual(self.hits("xkeyword:antx", "keyword:ant"), ["configured personal term #1"])

    def test_words_are_read_from_the_file_and_from_the_environment_variable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "terms.txt"
            path.write_text("# a comment\nWord:Ant\n\nplain Term\nword:\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"PUBLIC_SCRUB_TERMS": "word:Cat, dog,word:"}, clear=True):
                self.assertEqual(configured_terms(path), ["word:cat", "dog", "word:ant", "plain term"])


class TermsFileTests(unittest.TestCase):
    """The git-ignored terms file is read by default. It used to be read only with --terms-file,
    which nothing passed, so the personal-term check silently never ran."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, capture_output=True)
        self.env = {key: value for key, value in os.environ.items() if key != "PUBLIC_SCRUB_TERMS"}

    def track(self, name: str, text: str) -> None:
        (self.root / name).write_text(text, encoding="utf-8")
        subprocess.run(["git", "-C", str(self.root), "add", "--", name], check=True, capture_output=True)

    def terms(self, text: str) -> None:
        (self.root / DEFAULT_TERMS_FILE).write_text(text, encoding="utf-8")  # untracked, like the real one

    def run_script(self, *args: str, env=None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--repo-root", str(self.root), *args],
            capture_output=True, text=True, env=env or self.env,
        )

    def test_the_default_file_is_read_without_any_flag(self) -> None:
        self.track("notes.md", "Worked with Candidate Name at Past Employer.")
        self.terms("Candidate Name\nPast Employer\n")
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(scan(self.root), {Path("notes.md"): ["configured personal term #1", "configured personal term #2"]})

    def test_a_clean_tree_passes_and_says_how_many_terms_were_checked(self) -> None:
        self.track("notes.md", "Only synthetic text here.")
        self.terms("Candidate Name\n")
        result = self.run_script()
        self.assertEqual(result.returncode, 0)
        self.assertIn("Public-data scrub passed (1 personal term checked).", result.stdout)
        self.assertEqual(result.stderr, "")

    def test_a_match_fails_the_script_without_printing_the_term(self) -> None:
        self.track("notes.md", "Written by Candidate Name.")
        self.terms("Candidate Name\n")
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("notes.md: configured personal term #1", result.stderr)
        self.assertNotIn("candidate", (result.stdout + result.stderr).casefold())

    def test_with_no_terms_configured_the_scan_passes_but_warns_loudly(self) -> None:
        self.track("notes.md", "Written by Candidate Name.")  # not caught, and the scan must say so
        result = self.run_script()
        self.assertEqual(result.returncode, 0)
        self.assertIn("0 personal terms checked", result.stdout)
        self.assertIn("names and employers were NOT checked", result.stderr)
        self.assertIn(DEFAULT_TERMS_FILE, result.stderr)

    def test_comments_and_blank_lines_are_not_terms(self) -> None:
        self.track("notes.md", "A comment about terms, and a note.")
        self.terms("# one term per line\n\n   \n  # an indented comment\nCandidate Name\n")
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(configured_terms(self.root / DEFAULT_TERMS_FILE), ["candidate name"])
            self.assertEqual(scan(self.root), {})

    def test_the_environment_variable_still_works_alongside_the_file(self) -> None:
        self.track("notes.md", "Mentions Employer One and Employer Two.")
        self.terms("Employer Two\n")
        with mock.patch.dict(os.environ, {**self.env, "PUBLIC_SCRUB_TERMS": "Employer One, "}, clear=True):
            self.assertEqual(configured_terms(self.root / DEFAULT_TERMS_FILE), ["employer one", "employer two"])
            self.assertEqual(scan(self.root), {Path("notes.md"): ["configured personal term #1", "configured personal term #2"]})

    def test_an_explicit_terms_file_replaces_the_default(self) -> None:
        self.track("notes.md", "Mentions Alpha and Beta.")
        self.terms("Alpha\n")
        other = self.root / "elsewhere.txt"
        other.write_text("Beta\n", encoding="utf-8")
        with mock.patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(scan(self.root, other), {Path("notes.md"): ["configured personal term #1"]})

    def test_a_tracked_terms_file_is_a_failure_because_it_would_publish_the_terms(self) -> None:
        self.track(DEFAULT_TERMS_FILE, "Candidate Name\n")
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"{DEFAULT_TERMS_FILE}: the personal-terms file is tracked by git", result.stderr)
        self.assertNotIn("candidate", (result.stdout + result.stderr).casefold())

    def test_a_word_line_flags_the_whole_word_and_not_the_same_letters_inside_other_words(self) -> None:
        self.track("hit.md", "A Zebra crossing.")
        self.track("quiet.md", "Zebras graze and the zebrafish swim.")
        self.terms("word:Zebra\n")
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("hit.md: configured personal term #1", result.stderr)
        self.assertNotIn("quiet.md", result.stderr)
        self.assertNotIn("zebra", (result.stdout + result.stderr).casefold())

    def test_a_tree_with_the_letters_only_inside_other_words_passes_and_the_word_line_is_counted(self) -> None:
        self.track("quiet.md", "Zebras graze.")
        self.terms("word:zebra\n")
        result = self.run_script()
        self.assertEqual(result.returncode, 0)
        self.assertIn("Public-data scrub passed (1 personal term checked).", result.stdout)
        self.assertEqual(result.stderr, "")

    def test_a_terms_file_of_empty_word_lines_checks_nothing_and_says_so(self) -> None:
        self.track("notes.md", "Anything at all.")
        self.terms("word:\nWORD:   \n")  # an empty pattern would match every file, so these are dropped
        result = self.run_script()
        self.assertEqual(result.returncode, 0)
        self.assertIn("0 personal terms checked", result.stdout)
        self.assertIn("names and employers were NOT checked", result.stderr)

    def test_the_real_repository_ignores_the_terms_file_and_its_backups_and_does_not_track_it(self) -> None:
        repo = SCRIPT.parents[1]
        ignored = subprocess.run(["git", "-C", str(repo), "check-ignore", "-q", "--", DEFAULT_TERMS_FILE]).returncode
        backup_ignored = subprocess.run(["git", "-C", str(repo), "check-ignore", "-q", "--", DEFAULT_TERMS_FILE + ".bak"]).returncode
        tracked = subprocess.run(["git", "-C", str(repo), "ls-files", "--error-unmatch", DEFAULT_TERMS_FILE], capture_output=True).returncode
        self.assertEqual(ignored, 0)
        self.assertEqual(backup_ignored, 0)  # a copy of the terms must never show up as publishable
        self.assertNotEqual(tracked, 0)


if __name__ == "__main__":
    unittest.main()

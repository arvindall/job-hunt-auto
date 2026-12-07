import contextlib
import io
from pathlib import Path
import shutil
import stat
import subprocess
from tempfile import TemporaryDirectory
import unittest

from llm_test_support import ROOT

import build_fact_inventory as cli
from tailoring import facts

FIXTURES = ROOT / "tests" / "fixtures" / "resume"
EXAMPLE = ROOT / "resume-tailoring" / "examples" / "facts.example.json"


def always_private(path, root):
    return True


class CliCase(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        base = self.root / "resume-tailoring"
        base.mkdir()
        shutil.copy(FIXTURES / "master_resume.synthetic.md", base / "master_resume.md")
        shutil.copy(FIXTURES / "project_inventory.synthetic.md", base / "project_inventory.md")
        self.base = base
        self.private = base / "private"

    def run_cli(self, *argv, is_private=always_private):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.run(list(argv), project_root=self.root, is_private=is_private)
        return code, out.getvalue(), err.getvalue()


class BuildTests(CliCase):
    def test_writes_facts_and_review_that_load_back(self):
        code, out, _ = self.run_cli()
        self.assertEqual(code, 0)
        store = facts.load(self.private / "facts.json")
        self.assertEqual(len(store.facts), 35)
        self.assertEqual(sorted(store.sources), ["master_resume.md", "project_inventory.md"])
        review = (self.private / "facts_review.md").read_text(encoding="utf-8")
        self.assertIn("Cut p99 latency", review)
        self.assertIn("wrote", out)

    def test_output_files_are_owner_only(self):
        self.run_cli()
        for name in ("facts.json", "facts_review.md"):
            mode = stat.S_IMODE((self.private / name).stat().st_mode)
            self.assertEqual(mode, 0o600, name)

    def test_terminal_output_has_counts_and_line_numbers_but_no_fact_text(self):
        _, out, err = self.run_cli()
        self.assertIn("35 facts", out)
        self.assertIn("unknown_section", out)
        self.assertIn("project_inventory.md:24 unknown_label", out)
        for fragment in ("Cut p99", "Northwind", "Kubernetes", "Raft", "Order Event Pipeline"):
            self.assertNotIn(fragment, out + err)

    def test_building_twice_gives_identical_bytes(self):
        self.run_cli()
        first = (self.private / "facts.json").read_bytes()
        self.run_cli()
        self.assertEqual(first, (self.private / "facts.json").read_bytes())

    def test_no_review_flag_skips_the_review_file(self):
        self.run_cli("--no-review")
        self.assertTrue((self.private / "facts.json").exists())
        self.assertFalse((self.private / "facts_review.md").exists())

    def test_missing_source_is_a_clean_error_and_writes_nothing(self):
        (self.base / "project_inventory.md").unlink()
        code, _, err = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("cannot read", err)
        self.assertFalse(self.private.exists())

    def test_explicit_paths_override_the_defaults(self):
        other = self.root / "elsewhere"
        other.mkdir()
        shutil.copy(FIXTURES / "master_resume.synthetic.md", other / "my_resume.md")
        shutil.copy(FIXTURES / "project_inventory.synthetic.md", other / "my_projects.md")
        code, _, _ = self.run_cli(
            "--resume", str(other / "my_resume.md"),
            "--inventory", str(other / "my_projects.md"),
            "--out-dir", str(self.root / "out"),
        )
        self.assertEqual(code, 0)
        store = facts.load(self.root / "out" / "facts.json")
        self.assertEqual(sorted(store.sources), ["my_projects.md", "my_resume.md"])


class PrivacyGuardTests(CliCase):
    def test_refuses_a_location_that_is_not_private_and_writes_nothing(self):
        code, _, err = self.run_cli(is_private=lambda path, root: False)
        self.assertEqual(code, 1)
        self.assertIn("refusing to write personal facts", err)
        self.assertFalse(self.private.exists())

    def test_the_default_check_uses_git_ignore_and_allows_paths_outside_the_repo(self):
        if shutil.which("git") is None:
            self.skipTest("git is not installed")
        repo = self.root / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
        (repo / ".gitignore").write_text("private/\n", encoding="utf-8")
        self.assertTrue(cli.is_private_location(repo / "private" / "facts.json", repo))
        self.assertFalse(cli.is_private_location(repo / "public" / "facts.json", repo))
        self.assertFalse(cli.is_private_location(repo / "facts.json", repo))
        self.assertTrue(cli.is_private_location(self.root / "outside" / "facts.json", repo))

    def test_the_real_repositorys_private_directory_is_ignored(self):
        if shutil.which("git") is None:
            self.skipTest("git is not installed")
        self.assertTrue(
            cli.is_private_location(ROOT / "resume-tailoring" / "private" / "facts.json", ROOT)
        )
        self.assertFalse(
            cli.is_private_location(ROOT / "resume-tailoring" / "examples" / "facts.json", ROOT)
        )


class CheckTests(CliCase):
    def test_a_fresh_build_is_up_to_date(self):
        self.run_cli()
        code, out, _ = self.run_cli("--check")
        self.assertEqual(code, 0)
        self.assertIn("up to date: 35 facts", out)

    def test_a_changed_source_is_reported_as_stale(self):
        self.run_cli()
        resume = self.base / "master_resume.md"
        resume.write_text(resume.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        code, _, err = self.run_cli("--check")
        self.assertEqual(code, 1)
        self.assertIn("stale: master_resume.md", err)

    def test_a_missing_facts_file_is_reported(self):
        code, _, err = self.run_cli("--check")
        self.assertEqual(code, 1)
        self.assertIn("no facts file", err)

    def test_a_tampered_facts_file_is_reported_without_echoing_text(self):
        self.run_cli()
        path = self.private / "facts.json"
        path.write_text(path.read_text(encoding="utf-8").replace("Mentored 4", "Mentored 40"), encoding="utf-8")
        code, _, err = self.run_cli("--check")
        self.assertEqual(code, 1)
        self.assertIn("not usable", err)
        self.assertNotIn("Mentored", err)


class ExampleTests(unittest.TestCase):
    def test_the_tracked_example_matches_the_synthetic_fixtures(self):
        self.assertEqual(
            EXAMPLE.read_text(encoding="utf-8"),
            cli.example_text(ROOT),
            "facts.example.json is out of date; run: python3 scripts/build_fact_inventory.py --refresh-example",
        )

    def test_the_tracked_example_loads_and_contains_only_synthetic_data(self):
        store = facts.load(EXAMPLE)
        self.assertGreater(len(store.facts), 30)
        self.assertEqual(
            sorted(store.sources), ["master_resume.synthetic.md", "project_inventory.synthetic.md"]
        )

    def test_refresh_example_writes_the_example_into_the_project(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            shutil.copytree(FIXTURES, root / "tests" / "fixtures" / "resume")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.run(["--refresh-example"], project_root=root)
            self.assertEqual(code, 0)
            written = root / "resume-tailoring" / "examples" / "facts.example.json"
            self.assertEqual(written.read_text(encoding="utf-8"), cli.example_text(root))
            self.assertIn("synthetic data only", out.getvalue())


if __name__ == "__main__":
    unittest.main()

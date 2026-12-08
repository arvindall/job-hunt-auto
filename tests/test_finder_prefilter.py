"""Tests for the n8n job finder's JavaScript prefilter and scorer.

Run just these with:

    python3 -m unittest discover -s tests -p "test_finder_prefilter.py" -v

The workflow's Code nodes are JavaScript, so `tests/finder_prefilter/harness.js` runs them over the
synthetic cases in `tests/finder_prefilter/cases.json`. The harness needs Node. This file uses `node`
from PATH, or else the Node inside the local n8n image (the same engine production uses), started
with networking off. It never pulls an image. If neither exists the harness tests are SKIPPED and say
so; the static checks on the workflow file still run.

    FINDER_TEST_IMAGE   the image to use instead of n8nio/n8n:latest
"""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest

from llm_test_support import ROOT

HARNESS = ROOT / "tests" / "finder_prefilter" / "harness.js"
CASES = ROOT / "tests" / "finder_prefilter" / "cases.json"
WORKFLOW = ROOT / "workflows" / "job_finder_scrorer_v2" / "job_finder_scrorer_v2.json"
IMAGE = os.environ.get("FINDER_TEST_IMAGE", "n8nio/n8n:latest")

EXPECTED_NODES = [
    "Every 5h", "Manual Trigger", "Generate Searches", "Adzuna Job Finder", "Merge Search Metadata",
    "Normalize + Filter", "Dedupe Jobs", "Score Jobs", "Build Apply Search URL", "If Shortlisted",
    "Map Sheets Row", "Append to job_finder Sheet", "Top 5 Shortlist", "Build Digest HTML",
]


def find_runner():
    """('node', None), ('docker', image) or None. Never pulls anything."""
    if shutil.which("node"):
        return ("node", None)
    if shutil.which("docker"):
        try:
            done = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if done.returncode == 0:
            return ("docker", IMAGE)
    return None


def run_harness(workflow=WORKFLOW, mode="check", cases=CASES):
    """Run the harness; returns (exit_code, parsed_json_or_None, stderr). Raises SkipTest without a runner."""
    runner = find_runner()
    if runner is None:
        raise unittest.SkipTest(
            "finder prefilter harness did NOT run: no `node` on PATH and no local Docker image "
            f"{IMAGE} (install Node, or have the n8n image available; nothing is pulled)"
        )
    kind, image = runner
    workflow, cases = Path(workflow).resolve(), Path(cases).resolve()
    if kind == "node":
        cmd = ["node", str(HARNESS), "--mode", mode, "--workflow", str(workflow), "--cases", str(cases)]
    else:
        def inside(path):
            try:
                return "/repo/" + str(path.relative_to(ROOT))
            except ValueError:
                return "/alt/" + path.name  # a file outside the repository, such as a mutated copy
        mounts = ["-v", f"{ROOT}:/repo:ro"]
        if workflow.parent != ROOT and ROOT not in workflow.parents:
            mounts += ["-v", f"{workflow.parent}:/alt:ro"]
        cmd = [
            "docker", "run", "--rm", "--network", "none", "--user", f"{os.getuid()}:{os.getgid()}", *mounts,
            "--entrypoint", "node", image, "/repo/tests/finder_prefilter/harness.js",
            "--mode", mode, "--workflow", inside(workflow), "--cases", inside(cases),
        ]
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    try:
        parsed = json.loads(done.stdout)
    except json.JSONDecodeError:
        parsed = None
    return done.returncode, parsed, done.stderr


class FinderHarnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code, cls.report, cls.stderr = run_harness()

    def test_the_harness_ran_and_every_case_matches_its_expectation(self):
        self.assertIsNotNone(self.report, f"no JSON from the harness: {self.stderr[:300]}")
        self.assertEqual(self.report["failures"], [], "cases differ from cases.json (expected vs actual above)")
        self.assertEqual(self.code, 0)
        self.assertEqual(self.report["cases"], len(json.loads(CASES.read_text())["cases"]))

    def test_the_known_false_rejects_are_fixed(self):
        results = self.report["results"]
        self.assertTrue(results["internal-is-not-intern"]["kept"])  # 'intern' inside 'internal'
        self.assertTrue(results["support-our-customers"]["kept"])  # 'support' in prose, not in the title
        self.assertFalse(results["javascript-is-not-java-in-the-gate"]["kept"])  # 'java' inside 'javascript'
        self.assertEqual(results["javascript-does-not-score-as-java"]["skill_score"], 0)

    STAYS_REJECTED = (
        "intern-in-the-title", "interns-plural-in-the-title", "internship-in-the-description",
        "junior-in-the-title", "students-plural-in-the-title", "support-in-the-title", "qa-in-the-title",
        "administrator-in-the-title", "entry-level-in-the-description", "coop-hyphenated-in-the-description",
        "ios-in-the-title", "asp-net-in-the-description", "csharp-in-the-description",
        "php-in-the-description", "cobol-in-the-description", "android-in-the-description",
        "salesforce-in-the-description", "company-tcs", "company-wipro", "company-hcl", "company-cognizant",
        "default-list-survives-a-missing-variable", "default-list-survives-blocked-environment-access",
    )

    def test_what_should_stay_rejected_stays_rejected(self):
        results = self.report["results"]
        for case_id in self.STAYS_REJECTED:
            with self.subTest(case=case_id):
                self.assertFalse(results[case_id]["kept"])

    def test_decision_thresholds_are_unchanged(self):
        results = self.report["results"]
        self.assertEqual(results["strong-posting-is-still-apply"]["decision"], "apply")
        self.assertEqual(results["decent-posting-is-still-maybe"]["decision"], "maybe")

    def test_no_kept_job_changes_decision_between_the_original_and_the_fixed_workflow(self):
        # Review aid: the cases record both behaviours; a decision flip would be a real change for the owner.
        for case in json.loads(CASES.read_text())["cases"]:
            before, after = case["expect_before"], case["expect"]
            if before["kept"] and after["kept"]:
                with self.subTest(case=case["id"]):
                    self.assertEqual(before["decision"], after["decision"])


class FinderWorkflowFileTests(unittest.TestCase):
    """Static checks on the tracked workflow file. These need no Node."""

    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")
        cls.doc = json.loads(cls.text)
        cls.nodes = {node["name"]: node for node in cls.doc["nodes"]}

    def test_the_node_names_are_the_ones_the_connections_and_docs_use(self):
        self.assertEqual([node["name"] for node in self.doc["nodes"]], EXPECTED_NODES)

    def test_no_long_token_or_sheet_id_is_hard_coded(self):
        # A Google Sheet id or an API key is a long run of letters, digits, hyphens and underscores.
        self.assertEqual(re.findall(r"[A-Za-z0-9_-]{40,}", self.text), [])
        url = self.nodes["Adzuna Job Finder"]["parameters"]["url"]
        self.assertIn("$env.Adzuna_App_ID", url)
        self.assertIn("$env.Adzuna_App_Key", url)

    def test_the_sheet_and_the_blocked_companies_come_from_the_environment(self):
        sheet = self.nodes["Append to job_finder Sheet"]["parameters"]["documentId"]
        self.assertEqual((sheet["mode"], sheet["value"]), ("id", "={{ $env.JOB_FINDER_SHEET_ID }}"))
        for name in ("Normalize + Filter", "Score Jobs"):
            self.assertIn("$env.JOB_FINDER_BLOCKED_COMPANIES", self.nodes[name]["parameters"]["jsCode"])

    def test_both_nodes_match_whole_words_not_substrings(self):
        for name in ("Normalize + Filter", "Score Jobs"):
            code = self.nodes[name]["parameters"]["jsCode"]
            with self.subTest(node=name):
                self.assertIn("function hasTerm(", code)
                self.assertNotIn(".includes(", code)  # every includes() was replaced by hasTerm()/hasAny()

    def test_the_sheet_columns_node_is_untouched_by_this_change(self):
        # Its column names are pinned in cases.json (checked by the harness); here, only that it exists.
        self.assertIn("Map Sheets Row", self.nodes)

    def test_adzuna_is_not_asked_to_exclude_support_on_its_own(self):
        # Adzuna drops any ad that contains an excluded keyword anywhere in its text, so "support" removed
        # postings that only say "support our customers". what_exclude takes space-separated keywords: a
        # phrase would be read as separate words, so only single words belong here.
        code = self.nodes["Generate Searches"]["parameters"]["jsCode"]
        excludes = dict(re.findall(r"const (\w+Exclude) = '([^']*)';", code))
        self.assertEqual(set(excludes), {"baseExclude", "backendExclude"})
        for name, value in excludes.items():
            with self.subTest(list=name):
                words = value.split()
                self.assertNotIn("support", words)
                self.assertTrue({"php", ".net", "c#", "cobol"} <= set(words))
        added = set(excludes["backendExclude"].split()) - set(excludes["baseExclude"].split())
        self.assertEqual(added, {"qa", "sdet"})


if __name__ == "__main__":
    unittest.main()

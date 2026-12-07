import copy
import json
from pathlib import Path
import time
import unittest

from llm_test_support import ROOT

from tailoring import facts as fx
from tailoring.tokens import derive_numbers, tokenize

FIXTURES = ROOT / "tests" / "fixtures" / "resume"
RESUME = (FIXTURES / "master_resume.synthetic.md").read_text(encoding="utf-8")
INVENTORY = (FIXTURES / "project_inventory.synthetic.md").read_text(encoding="utf-8")

# Contact-shaped values are built in pieces so the public-data scan stays quiet.
EMAIL = "alex.example" + "@" + "example.org"
PHONE = "604" + "-555-" + "0100"
PROFILE = "https://www." + "linkedin.com/in/" + "alex-example"


def parse_resume(text=RESUME):
    return fx.parse_master_resume(text)


def parse_inventory(text=INVENTORY):
    return fx.parse_project_inventory(text)


def codes(result):
    return [(issue.code, issue.line) for issue in result.issues]


def by_text(result, fragment):
    matches = [fact for fact in result.facts if fragment in fact.text]
    assert len(matches) == 1, (fragment, len(matches))
    return matches[0]


class DateTests(unittest.TestCase):
    def test_ranges_points_and_open_ranges(self):
        cases = {
            "Jan 2021 - Present": ("2021-01", "present"),
            "Mar 2018 \u2013 Dec 2020": ("2018-03", "2020-12"),
            "2011 - 2013": ("2011", "2013"),
            "May 2018": ("2018-05", None),
            "Sept 2019 to Current": ("2019-09", "present"),
            "June 2020 - July 2021": ("2020-06", "2021-07"),
            "2022": ("2022", None),
            "Fall 2023": ("2023", None),
            "Spring 2022 - Summer 2022": ("2022", "2022"),
            "Autumn 2019 to Winter 2020": ("2019", "2020"),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(fx.parse_dates(text), expected)

    def test_non_dates_are_rejected(self):
        for text in ("Exampletown, EX", "Q3 2020", "Example State University", "", "13 2020"):
            with self.subTest(text=text):
                self.assertIsNone(fx.parse_dates(text))

    def test_academic_terms_collapse_to_the_year_and_keep_the_raw_text(self):
        text = "## Academic Projects\n### Robot Arm\nSome University | Summer 2024\n- Built an arm controller.\n"
        entry = fx.parse_master_resume(text).entries[0]
        self.assertEqual((entry.start, entry.end, entry.dates_raw), ("2024", None, "Summer 2024"))
        self.assertEqual(entry.meta, ("Some University",))


class SplitItemsTests(unittest.TestCase):
    def test_commas_inside_brackets_do_not_split(self):
        self.assertEqual(
            fx.split_items("Go, SQL (Postgres, MySQL), C/C++"),
            ("Go", "SQL (Postgres, MySQL)", "C/C++"),
        )

    def test_semicolons_and_trailing_periods_and_blanks(self):
        self.assertEqual(fx.split_items("a; b, , c."), ("a", "b", "c"))
        self.assertEqual(fx.split_items(""), ())


class MasterResumeTests(unittest.TestCase):
    def setUp(self):
        self.result = parse_resume()

    def test_expected_counts_by_kind(self):
        counts = {}
        for fact in self.result.facts:
            counts[fact.kind] = counts.get(fact.kind, 0) + 1
        self.assertEqual(
            counts,
            {"summary": 1, "skills": 4, "employment": 3, "bullet": 9, "project": 2, "education": 2},
        )

    def test_experience_entries_split_employer_and_role_and_parse_dates(self):
        first, second, third = [e for e in self.result.entries if e.section == "experience"]
        self.assertEqual((first.employer, first.role), ("Northwind Systems", "Senior Backend Engineer"))
        self.assertEqual((first.start, first.end, first.dates_raw), ("2021-01", "present", "Jan 2021 - Present"))
        self.assertEqual((second.start, second.end), ("2018-03", "2020-12"))
        self.assertEqual((third.employer, third.role), ("Tidewater Labs", "Intern"))
        self.assertEqual(first.meta, ("Exampletown, EX",))

    def test_projects_and_education_keep_the_whole_heading_as_the_name(self):
        project, lane = [e for e in self.result.entries if e.section == "projects"]
        self.assertEqual(project.name, "Capstone Router \u2014 Distributed Key-Value Store")
        self.assertEqual((project.employer, project.role), (None, None))
        self.assertEqual((project.start, project.end, project.meta), ("2018-05", None, ("Example State University",)))
        self.assertEqual((lane.start, lane.meta), ("2017-04", ()))
        degree, diploma = [e for e in self.result.entries if e.section == "education"]
        self.assertEqual(degree.meta, ("B.S., Computer Science", "Exampletown, EX"))
        self.assertEqual((diploma.start, diploma.end), ("2011", "2013"))

    def test_bullets_inherit_their_entrys_employer_role_and_dates(self):
        bullet = by_text(self.result, "Cut p99 latency")
        self.assertEqual(bullet.kind, "bullet")
        self.assertEqual(
            (bullet.employer, bullet.role, bullet.start, bullet.end),
            ("Northwind Systems", "Senior Backend Engineer", "2021-01", "present"),
        )
        entry = {e.id: e for e in self.result.entries}[bullet.entry]
        self.assertEqual(entry.employer, "Northwind Systems")

    def test_every_experience_entry_has_a_citable_employment_fact(self):
        employment = [f for f in self.result.facts if f.kind == "employment"]
        self.assertEqual(len(employment), 3)
        self.assertEqual(employment[0].text, "Northwind Systems \u2014 Senior Backend Engineer\nExampletown, EX | Jan 2021 - Present")
        self.assertEqual(employment[0].lines, (15, 16))
        self.assertEqual((employment[0].employer, employment[0].role), ("Northwind Systems", "Senior Backend Engineer"))

    def test_skills_lines_become_labelled_facts_with_atomic_items(self):
        languages = next(f for f in self.result.facts if f.label == "Languages")
        self.assertEqual(languages.text, "Go, Python, C/C++, SQL (Postgres, MySQL)")
        self.assertEqual(languages.items, ("Go", "Python", "C/C++", "SQL (Postgres, MySQL)"))
        self.assertEqual(languages.kind, "skills")
        # The label words are not part of the text, so they never become tokens.
        self.assertNotIn("languages", languages.tokens)

    def test_every_bullet_is_captured_verbatim_in_exactly_one_fact(self):
        source_lines = RESUME.splitlines()
        stop = source_lines.index("## Hobbies") + 1
        bullets = {
            number: line[2:]
            for number, line in enumerate(source_lines, 1)
            if line.startswith("- ") and number < stop
        }
        self.assertEqual(len(bullets), 9)
        for number, text in bullets.items():
            owners = [f for f in self.result.facts if number in f.lines]
            self.assertEqual([f.text for f in owners], [text], number)

    def test_every_recognised_content_line_is_covered_by_exactly_one_fact(self):
        lines = RESUME.splitlines()
        covered = [number for fact in self.result.facts for number in fact.lines]
        self.assertEqual(len(covered), len(set(covered)))
        non_blank = {n for n, line in enumerate(lines, 1) if line.strip()}
        headings = {n for n, line in enumerate(lines, 1) if line.startswith("## ")}
        deliberately_skipped = {1, 2, 3} | {48, 49}  # title block and the unknown Hobbies section
        self.assertEqual(non_blank - headings - deliberately_skipped, set(covered))

    def test_unknown_section_is_skipped_and_reported_with_its_line(self):
        self.assertIn(("unknown_section", 47), codes(self.result))
        self.assertFalse([f for f in self.result.facts if "Chess" in f.text or "Trail" in f.text])

    def test_title_block_is_skipped_on_purpose_and_reported_as_info(self):
        info = [i for i in self.result.issues if i.code == "contact_block_skipped"]
        self.assertEqual([(i.line, i.severity) for i in info], [(1, "info")])
        self.assertFalse([f for f in self.result.facts if "contact details removed" in f.text])

    def test_real_shaped_contact_lines_under_the_title_never_appear(self):
        text = RESUME.replace(
            "[contact details removed]", f"{EMAIL} | {PHONE}\n{PROFILE}"
        )
        result = parse_resume(text)
        blob = json.dumps(fx.to_document(result, {"master_resume.md": text}))
        for secret in (EMAIL, PHONE, "alex-example"):
            self.assertNotIn(secret, blob)

    def test_contact_details_inside_a_bullet_drop_that_fact_and_report_the_line(self):
        for label, detail in (("email", EMAIL), ("phone", PHONE), ("profile", PROFILE)):
            with self.subTest(detail=label):
                text = RESUME.replace(
                    "- Mentored 4 engineers and led the on-call rotation.",
                    f"- Mentored 4 engineers; reach me at {detail}.",
                )
                result = parse_resume(text)
                self.assertIn(("contact_detail", 19), codes(result))
                self.assertFalse([f for f in result.facts if "Mentored" in f.text])
                self.assertNotIn(detail, "\n".join(fx.summarise(result)))

    def test_whitespace_is_normalised_and_nothing_else_changes(self):
        text = RESUME.replace(
            "- Mentored 4 engineers and led the on-call rotation.",
            "-   Mentored\u00a04  engineers\tand led the   on-call rotation.  ",
        )
        self.assertEqual(
            by_text(parse_resume(text), "Mentored").text,
            "Mentored 4 engineers and led the on-call rotation.",
        )

    def test_tokens_and_numbers_are_derived_by_the_shared_functions(self):
        for fact in self.result.facts:
            self.assertEqual(fact.tokens, tokenize(fact.text), fact.id)
            self.assertEqual(fact.numbers, derive_numbers(fact.text), fact.id)
        latency = by_text(self.result, "Cut p99 latency")
        self.assertIn("p99", latency.tokens)
        self.assertEqual(latency.numbers, (18.0, 190.0, 480.0))
        self.assertEqual(by_text(self.result, "Moved 120,000").numbers, (99.95, 120000.0))
        self.assertEqual(by_text(self.result, "Saved $50K").numbers, (50000.0,))

    def test_heading_without_a_dash_in_experience_is_reported(self):
        text = RESUME.replace("### Tidewater Labs \u2014 Intern", "### Tidewater Labs Intern")
        result = parse_resume(text)
        self.assertIn(("header_not_employer_role", 27), codes(result))
        entry = [e for e in result.entries if "Tidewater" in e.name][0]
        self.assertEqual((entry.employer, entry.role), (None, None))

    def test_unreadable_dates_are_reported_not_guessed(self):
        text = RESUME.replace("Sampletown, EX | Jun 2017 - Aug 2017", "Sampletown, EX | Q3 2017")
        result = parse_resume(text)
        self.assertIn(("unparsed_dates", 28), codes(result))
        entry = [e for e in result.entries if "Tidewater" in e.name][0]
        self.assertEqual((entry.start, entry.end, entry.dates_raw), (None, None, None))

    def test_content_before_the_first_entry_heading_is_skipped_and_reported(self):
        text = RESUME.replace("## Work Experience\n", "## Work Experience\n- A stray bullet.\n")
        result = parse_resume(text)
        self.assertIn(("orphan_line", 15), codes(result))
        self.assertFalse([f for f in result.facts if "stray" in f.text])

    def test_bulleted_skills_with_plain_or_bold_labels(self):
        text = "## Skills\n- Languages: Go, Rust\n- **Tools:** Git, Make\n- Just a bullet, with commas\n"
        result = parse_resume(text)
        labelled = {f.label: f.items for f in result.facts}
        self.assertEqual(labelled["Languages"], ("Go", "Rust"))
        self.assertEqual(labelled["Tools"], ("Git", "Make"))
        self.assertEqual(labelled[None], ("Just a bullet", "with commas"))

    def test_an_entry_with_no_bullets_is_still_citable(self):
        text = "## Work Experience\n### Solo Co \u2014 Founder\nHometown | 2019 - 2020\n"
        result = parse_resume(text)
        self.assertEqual([f.kind for f in result.facts], ["employment"])
        self.assertEqual((result.facts[0].start, result.facts[0].end), ("2019", "2020"))


class StableIdTests(unittest.TestCase):
    def test_reparsing_gives_identical_ids_and_documents(self):
        first, second = parse_resume(), parse_resume()
        self.assertEqual([f.id for f in first.facts], [f.id for f in second.facts])
        sources = {"master_resume.md": RESUME}
        self.assertEqual(
            fx.dumps(fx.to_document(first, sources)), fx.dumps(fx.to_document(second, sources))
        )

    def test_ids_are_unique_and_prefixed_by_source_and_section(self):
        resume, inventory = parse_resume(), parse_inventory()
        ids = [f.id for f in resume.facts + inventory.facts]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(f.id.startswith("mr-") for f in resume.facts))
        self.assertTrue(all(f.id.startswith("pi-inv-") for f in inventory.facts))
        self.assertTrue(by_text(resume, "Cut p99").id.startswith("mr-exp-"))

    def test_reordering_bullets_does_not_change_any_id(self):
        swapped = RESUME.replace(
            "- Cut p99 latency from 480 ms to 190 ms across 18 services by rewriting hot paths in Go.\n"
            "- Moved 120,000 daily batch jobs to Kubernetes while keeping 99.95% uptime.\n",
            "- Moved 120,000 daily batch jobs to Kubernetes while keeping 99.95% uptime.\n"
            "- Cut p99 latency from 480 ms to 190 ms across 18 services by rewriting hot paths in Go.\n",
        )
        self.assertNotEqual(swapped, RESUME)
        before = {f.text: f.id for f in parse_resume().facts}
        after = {f.text: f.id for f in parse_resume(swapped).facts}
        self.assertEqual(before, after)

    def test_inserting_a_line_above_does_not_renumber_the_others(self):
        shifted = RESUME.replace("## Technical Skills", "## Technical Skills\n**Extra:** Zig")
        before = {f.text: f.id for f in parse_resume().facts}
        after = {f.text: f.id for f in parse_resume(shifted).facts}
        self.assertTrue(before.items() <= after.items())

    def test_editing_a_bullet_gives_it_a_new_id_and_leaves_the_rest(self):
        edited = RESUME.replace("led the on-call rotation", "led the incident rotation")
        before, after = parse_resume(), parse_resume(edited)
        old, new = by_text(before, "Mentored"), by_text(after, "Mentored")
        self.assertNotEqual(old.id, new.id)
        unchanged = {f.id for f in before.facts} - {old.id}
        self.assertTrue(unchanged <= {f.id for f in after.facts})

    def test_the_same_text_under_different_entries_gets_different_ids(self):
        text = (
            "## Work Experience\n### A Co \u2014 Dev\n- Wrote tests.\n\n### B Co \u2014 Dev\n- Wrote tests.\n"
        )
        result = parse_resume(text)
        bullets = [f for f in result.facts if f.kind == "bullet"]
        self.assertEqual(len(bullets), 2)
        self.assertNotEqual(bullets[0].id, bullets[1].id)
        self.assertNotIn("duplicate_fact", [i.code for i in result.issues])

    def test_a_repeated_bullet_in_one_entry_is_kept_with_a_distinct_id_and_reported(self):
        text = "## Work Experience\n### A Co \u2014 Dev\n- Wrote tests.\n- Wrote tests.\n"
        result = parse_resume(text)
        bullets = [f for f in result.facts if f.kind == "bullet"]
        self.assertEqual(len(bullets), 2)
        self.assertNotEqual(bullets[0].id, bullets[1].id)
        self.assertIn(("duplicate_fact", 4), codes(result))


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.result = parse_inventory()

    def test_projects_are_entries_with_group_and_numbering_removed(self):
        names = [(e.group, e.name) for e in self.result.entries]
        self.assertEqual(
            names,
            [("Backend", "Order Event Pipeline"), ("Backend", "Internal CLI Toolkit"), ("Data", "Reporting Warehouse")],
        )

    def test_recognised_labels_become_facts_of_the_right_kind(self):
        counts = {}
        for fact in self.result.facts:
            counts[fact.kind] = counts.get(fact.kind, 0) + 1
        self.assertEqual(
            counts, {"project": 3, "domain": 2, "role_shape": 1, "technologies": 3, "core_fact": 5}
        )
        tech = next(f for f in self.result.facts if f.kind == "technologies")
        self.assertEqual(tech.items, ("Go", "Kafka", "PostgreSQL", "SQL (window functions, CTEs)", "AWS"))
        core = next(f for f in self.result.facts if f.kind == "core_fact")
        self.assertEqual(core.label, "Core facts")
        self.assertEqual(core.employer, None)

    def test_use_when_lists_are_hints_on_the_entry_and_never_facts(self):
        pipeline = self.result.entries[0]
        self.assertEqual(pipeline.use_when, ("Kubernetes", "event-driven systems", "stream processing"))
        self.assertEqual(self.result.entries[1].use_when, ())
        all_text = " ".join(f.text for f in self.result.facts).casefold()
        self.assertNotIn("kubernetes", all_text)
        self.assertNotIn("stream processing", all_text)
        every_token = {t for f in self.result.facts for t in f.tokens}
        self.assertNotIn("kubernetes", every_token)

    def test_use_when_with_an_inline_value_is_also_a_hint(self):
        text = "## G\n### 1) P\n**Use when JD asks for:** Kafka, Spark\n**Core facts:**\n- Did a thing.\n"
        entry = parse_inventory(text).entries[0]
        self.assertEqual(entry.use_when, ("Kafka", "Spark"))

    def test_unknown_labels_and_unlabelled_bullets_are_skipped_and_reported_by_line(self):
        self.assertEqual(
            codes(self.result),
            [
                ("unknown_label", 24),
                ("unlabelled_bullet", 25),
                ("unlabelled_bullet", 34),
                ("unlabelled_bullet", 35),
            ],
        )
        text = " ".join(f.text for f in self.result.facts)
        self.assertNotIn("does not recognise", text)
        self.assertNotIn("Ownership under ambiguity", text)

    def test_plain_text_outside_a_label_is_skipped_not_guessed(self):
        text = "## G\n### 1) P\nSome free text.\n**Core facts:**\n- Real fact.\n"
        result = parse_inventory(text)
        self.assertIn(("unlabelled_text", 3), codes(result))
        self.assertEqual([f.text for f in result.facts if f.kind == "core_fact"], ["Real fact."])

    def test_a_label_before_any_project_is_skipped(self):
        result = parse_inventory("## G\n**Core facts:**\n- Orphan.\n")
        self.assertEqual(result.facts, ())
        self.assertIn("label_outside_project", [i.code for i in result.issues])

    def test_contact_details_in_the_inventory_are_dropped_too(self):
        text = f"## G\n### 1) P\n**Core facts:**\n- Contact {EMAIL} about it.\n- Fine fact.\n"
        result = parse_inventory(text)
        self.assertIn(("contact_detail", 4), codes(result))
        self.assertEqual([f.text for f in result.facts if f.kind == "core_fact"], ["Fine fact."])


class DocumentTests(unittest.TestCase):
    def setUp(self):
        self.resume, self.inventory = parse_resume(), parse_inventory()
        self.combined = fx.combine(self.resume, self.inventory)
        self.sources = {"master_resume.md": RESUME, "project_inventory.md": INVENTORY}
        self.document = fx.to_document(self.combined, self.sources)

    def reload(self, document):
        return fx.loads(fx.dumps(document))

    def test_round_trip_preserves_every_fact_and_entry(self):
        store = self.reload(self.document)
        self.assertEqual(store.facts, self.combined.facts)
        self.assertEqual(store.entries, self.combined.entries)
        self.assertEqual(store.by_id[self.resume.facts[0].id], self.resume.facts[0])
        self.assertEqual(store.entries[3].use_when, ())
        self.assertEqual(store.entries_by_id[self.inventory.entries[0].id].use_when[0], "Kubernetes")

    def test_sources_record_hash_and_line_count_but_no_path(self):
        store = self.reload(self.document)
        self.assertEqual(store.sources["master_resume.md"]["lines"], len(RESUME.splitlines()))
        self.assertEqual(len(store.sources["master_resume.md"]["sha256"]), 64)
        self.assertNotIn("/", json.dumps(self.document["sources"]).replace("\\/", ""))

    def test_a_hand_edited_fact_text_is_rejected_without_echoing_it(self):
        document = copy.deepcopy(self.document)
        document["facts"][6]["text"] += " plus a secret edit"
        with self.assertRaises(fx.FactsFileError) as caught:
            self.reload(document)
        self.assertIn("regenerate", str(caught.exception))
        self.assertNotIn("secret edit", str(caught.exception))

    def test_a_stale_tokenizer_version_is_rejected(self):
        document = copy.deepcopy(self.document)
        document["derivation"] = "tokens-v0"
        with self.assertRaises(fx.FactsFileError) as caught:
            self.reload(document)
        self.assertIn("regenerate", str(caught.exception))

    def test_contact_details_added_by_hand_are_rejected(self):
        document = copy.deepcopy(self.document)
        text = f"Call {PHONE}"
        document["facts"][0].update(text=text, tokens=list(tokenize(text)), numbers=list(derive_numbers(text)))
        with self.assertRaises(fx.FactsFileError) as caught:
            self.reload(document)
        self.assertNotIn(PHONE, str(caught.exception))

    def test_duplicate_ids_unknown_entries_and_bad_schema_are_rejected(self):
        duplicate = copy.deepcopy(self.document)
        duplicate["facts"][1]["id"] = duplicate["facts"][0]["id"]
        dangling = copy.deepcopy(self.document)
        dangling["facts"][7]["entry"] = "mr-exp-missing"
        wrong_schema = dict(self.document, schema="facts-v0")
        for name, document in (("duplicate", duplicate), ("dangling", dangling), ("schema", wrong_schema)):
            with self.subTest(case=name), self.assertRaises(fx.FactsFileError):
                self.reload(document)

    def test_malformed_files_raise_a_clean_error(self):
        for text in ("not json", "{}", '{"schema": "facts-v1"}', "[]"):
            with self.subTest(text=text), self.assertRaises(fx.FactsFileError):
                fx.loads(text)

    def test_summary_lines_contain_counts_and_issues_but_no_fact_text(self):
        lines = "\n".join(fx.summarise(self.combined))
        self.assertIn("facts", lines)
        self.assertIn("unknown_section", lines)
        for fact in self.combined.facts:
            self.assertNotIn(fact.text, lines)

    def test_review_report_shows_text_ids_and_labels_hints_as_not_evidence(self):
        review = fx.render_review(self.combined)
        self.assertIn("Cut p99 latency", review)
        self.assertIn(by_text(self.resume, "Cut p99").id, review)
        self.assertIn("matching hints (not evidence): Kubernetes; event-driven systems; stream processing", review)
        self.assertIn("employer: Northwind Systems; role: Senior Backend Engineer", review)

    def test_combine_keeps_source_order(self):
        self.assertEqual(self.combined.facts, self.resume.facts + self.inventory.facts)


class HostileInputTests(unittest.TestCase):
    SLOW_SECONDS = 1.0  # the unbounded email pattern took 1.4 s on the first input here

    def assert_fast(self, call, text):
        start = time.perf_counter()
        call(text)
        self.assertLess(time.perf_counter() - start, self.SLOW_SECONDS)

    def test_long_lines_are_checked_and_tokenised_quickly(self):
        for text in ("a" * 100_000, "a." * 50_000, "1," * 50_000, "x@" * 50_000):
            with self.subTest(text=text[:6]):
                for call in (fx._has_contact_detail, tokenize, derive_numbers):
                    self.assert_fast(call, text)

    def test_a_huge_line_parses_quickly(self):
        text = "## Summary\n" + "word " * 40_000 + "\n"
        self.assert_fast(parse_resume, text)

    def test_real_addresses_are_still_detected_after_bounding(self):
        self.assertTrue(fx._has_contact_detail(f"x {EMAIL} y"))
        self.assertTrue(fx._has_contact_detail("a" * 200 + "@" + "example.org"))  # long local part
        self.assertFalse(fx._has_contact_detail("no address here, just text. 2019 - 2021"))


if __name__ == "__main__":
    unittest.main()

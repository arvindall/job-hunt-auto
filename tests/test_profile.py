import unittest

from llm_test_support import ROOT

from tailoring.profile import AUTHORIZATION_STATUSES, ProfileError, load_profile, parse_profile

VALID = """
[work_authorization]
CA = "work_permit"
IN = "citizen"

[preferences]
work_modes = ["remote", "hybrid"]
target_seniority = ["senior"]

[blocked]
companies = ["Acme Staffing"]
title_keywords = ["intern"]
"""


def edited(old, new):
    assert old in VALID, old
    return VALID.replace(old, new)


class ProfileTests(unittest.TestCase):
    def test_the_tracked_example_loads(self):
        profile = load_profile(ROOT / "resume-tailoring" / "examples" / "profile.example.toml")
        self.assertEqual(profile.status_for("CA"), "work_permit")
        self.assertEqual(profile.work_modes, ("remote", "hybrid"))
        self.assertEqual(profile.target_seniority, ("senior", "staff"))

    def test_a_valid_profile_is_read_field_by_field(self):
        profile = parse_profile(VALID)
        self.assertEqual(dict(profile.authorization), {"CA": "work_permit", "IN": "citizen"})
        self.assertEqual(profile.blocked_companies, ("Acme Staffing",))
        self.assertEqual(profile.blocked_title_keywords, ("intern",))

    def test_authorization_is_per_country(self):
        profile = parse_profile(VALID)
        self.assertEqual(profile.status_for("ca"), "work_permit")
        self.assertEqual(profile.status_for("IN"), "citizen")
        self.assertIsNone(profile.status_for("US"))

    def test_blocked_section_is_optional(self):
        text = VALID.split("[blocked]")[0]
        profile = parse_profile(text)
        self.assertEqual((profile.blocked_companies, profile.blocked_title_keywords), ((), ()))

    def test_every_status_is_accepted(self):
        for status in AUTHORIZATION_STATUSES:
            with self.subTest(status=status):
                self.assertEqual(parse_profile(edited('"work_permit"', f'"{status}"')).status_for("CA"), status)

    def test_invalid_profiles_are_rejected_with_the_key_named(self):
        cases = {
            "unknown status": (edited('"work_permit"', '"maybe"'), "work_authorization.CA"),
            "bad country key": (edited("CA =", "Canada ="), "two-letter"),
            "no countries": (VALID.replace('CA = "work_permit"\nIN = "citizen"\n', ""), "at least one country"),
            "missing authorization table": ("[preferences]" + VALID.split("[preferences]", 1)[1], "work_authorization"),
            "bad work mode": (edited('"hybrid"', '"office"'), "preferences.work_modes"),
            "empty work modes": (edited('["remote", "hybrid"]', "[]"), "must not be empty"),
            "bad seniority": (edited('["senior"]', '["wizard"]'), "preferences.target_seniority"),
            "string instead of list": (edited('["intern"]', '"intern"'), "blocked.title_keywords"),
            "empty blocklist entry": (edited('["intern"]', '["intern", " "]'), "empty string"),
            "repeated entry": (edited('["intern"]', '["intern", "Intern"]'), "repeat"),
            "unknown top-level key": (VALID + '\n[extras]\nx = 1\n', "unknown key"),
            "typo in blocked": (edited("companies", "compnies"), "unknown key"),
            "not toml": ("this is = = not toml", "not valid TOML"),
        }
        for name, (text, fragment) in cases.items():
            with self.subTest(case=name), self.assertRaises(ProfileError) as caught:
                parse_profile(text)
            self.assertIn(fragment, str(caught.exception), name)

    def test_errors_never_echo_the_owners_values(self):
        for text in (
            edited('"work_permit"', '"sentinel-private-status"'),
            edited('"hybrid"', '"sentinel-private-mode"'),
            edited('["intern"]', '"sentinel-private-keyword"'),
            edited('["senior"]', '["sentinel-private-level"]'),
        ):
            with self.subTest(text=text[-40:]), self.assertRaises(ProfileError) as caught:
                parse_profile(text)
            self.assertNotIn("sentinel", str(caught.exception))

    def test_allowed_values_follow_the_job_record_vocabulary(self):
        from tailoring.job_record import SENIORITY_LEVELS, WORK_MODES

        text = (
            "[work_authorization]\nCA = \"citizen\"\n[preferences]\n"
            f"work_modes = {list(WORK_MODES)!r}\ntarget_seniority = {list(SENIORITY_LEVELS)!r}\n"
        ).replace("'", '"')
        profile = parse_profile(text)
        self.assertEqual(profile.work_modes, WORK_MODES)
        self.assertEqual(profile.target_seniority, SENIORITY_LEVELS)


if __name__ == "__main__":
    unittest.main()

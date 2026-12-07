import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from check_public_data import findings_for_text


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

    def test_detects_configured_term_case_insensitively(self) -> None:
        self.assertEqual(
            findings_for_text("Candidate Name", ["candidate name"]),
            ["configured personal term: candidate name"],
        )

import re
import unittest
from pathlib import Path


SITE_PATH = Path("site/index.html")


class B2BTrialUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = SITE_PATH.read_text(encoding="utf-8")

    def test_trial_route_and_api_contract_are_present(self):
        self.assertIn("function b2bTrialPage()", self.html)
        self.assertIn("'/b2b/trial'", self.html)
        self.assertIn("/portal/b2b-trial/inspect", self.html)
        self.assertIn("/portal/b2b-trial/redeem", self.html)
        self.assertIn("b2b_trial_code", self.html)
        self.assertIn("USD 5 technical trial", self.html)

    def test_trial_code_is_session_only_and_removed_after_redemption(self):
        self.assertIn(
            "sessionStorage.setItem('b2b_trial_code'",
            self.html,
        )
        self.assertIn(
            "sessionStorage.removeItem('b2b_trial_code')",
            self.html,
        )
        self.assertIn(
            "history.replaceState(null,'','/b2b/trial')",
            self.html,
        )
        self.assertNotIn(
            "localStorage.setItem('b2b_trial_code'",
            self.html,
        )

    def test_raw_trial_code_is_not_logged_or_sent_to_analytics(self):
        forbidden_patterns = (
            r"console\.(?:log|info|warn|error)\([^)]*b2b_trial_code",
            r"(?:analytics|gtag|dataLayer|track)\([^)]*b2b_trial_code",
        )
        for pattern in forbidden_patterns:
            with self.subTest(pattern=pattern):
                self.assertIsNone(re.search(pattern, self.html, re.IGNORECASE))

    def test_registration_prefills_locks_and_submits_trial_email(self):
        self.assertIn("b2b_trial_email", self.html)
        self.assertIn("trialEmailLocked", self.html)
        self.assertIn("b2b_trial_code:trialCode", self.html)
        self.assertIn("readonly", self.html)
        self.assertIn("data.trial_pending", self.html)
        self.assertIn("go('/b2b/trial')", self.html)

    def test_all_supported_languages_cover_trial_and_error_states(self):
        for language in ("en", "zh", "ru", "fr"):
            with self.subTest(language=language):
                self.assertRegex(
                    self.html,
                    rf"{language}\s*:\s*\{{[^}}]*title:",
                )

        for state in ("expired", "used", "wrong_email", "revoked"):
            with self.subTest(state=state):
                self.assertIn(f"{state}:", self.html)

    def test_trial_credit_stays_usd_in_every_language(self):
        self.assertIn("amount:'USD 5'", self.html)
        self.assertNotIn("amount:'CNY", self.html)
        self.assertNotIn("amount:'\u00a5", self.html)


if __name__ == "__main__":
    unittest.main()

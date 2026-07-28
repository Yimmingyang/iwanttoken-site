import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HTML_PATH = ROOT / "outreach-admin" / "index.html"
NGINX_PATH = ROOT / "deploy" / "nginx-outreach.conf"


class OutreachAdminUIContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HTML_PATH.read_text(encoding="utf-8")
        cls.nginx = NGINX_PATH.read_text(encoding="utf-8")

    def test_login_and_all_outreach_requests_use_bearer_auth(self):
        self.assertIn('"/portal/login"', self.html)
        self.assertRegex(
            self.html,
            r"function\s+authorizedFetch\s*\([^)]*\)\s*\{[\s\S]*?"
            r"Authorization[\s\S]*?Bearer",
        )
        self.assertNotRegex(
            self.html,
            r"fetch\s*\(\s*[`'\"]/portal/admin/outreach/",
        )
        self.assertIn("authorizedFetch(endpoint", self.html)

    def test_all_operational_views_exist(self):
        expected_views = {
            "overview",
            "leads",
            "queue",
            "replies",
            "trials",
            "analytics",
            "suppressions",
        }
        actual_views = set(re.findall(r'data-view="([^"]+)"', self.html))
        self.assertTrue(expected_views.issubset(actual_views))

    def test_operational_actions_exist(self):
        for action in ("pause", "resume", "suppress", "revoke-trial"):
            with self.subTest(action=action):
                self.assertIn(f'data-action="{action}"', self.html)
                self.assertIn(f"/portal/admin/outreach/{action}", self.html)

    def test_lead_detail_and_manual_review_contract(self):
        for field in (
            "score_breakdown",
            "evidence_urls",
            "personalized_line",
            "message_history",
            "trial_state",
            "redeemed_user_id",
            "paid_recharge_total",
            "total_usage_cost",
        ):
            with self.subTest(field=field):
                self.assertIn(field, self.html)
        self.assertIn('data-review-state="manual"', self.html)
        self.assertIn("manual-review", self.html)
        self.assertNotIn("auto-approve", self.html)

    def test_sensitive_raw_credentials_are_never_rendered(self):
        lowered = self.html.lower()
        for forbidden in (
            "oauth_token",
            "access_token",
            "refresh_token",
            "code_ciphertext",
            "raw_trial_code",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, lowered)

    def test_icons_have_a_local_fallback_and_mobile_layout(self):
        self.assertIn("const iconFallbacks =", self.html)
        self.assertIn('classList.add("fallback-icon")', self.html)
        self.assertIn("@media (max-width: 760px)", self.html)
        self.assertIn(".mobile-nav", self.html)

    def test_nginx_adds_outreach_without_replacing_sub2api_root(self):
        self.assertRegex(
            self.nginx,
            r"location\s*=\s*/outreach\s*\{[\s\S]*?"
            r"alias\s+/home/ubuntu/iwanttoken-outreach-admin/index\.html;",
        )
        self.assertRegex(
            self.nginx,
            r"location\s*=\s*/outreach/\s*\{[\s\S]*?"
            r"return\s+302\s+/outreach;",
        )
        self.assertRegex(
            self.nginx,
            r"location\s+/portal/\s*\{[\s\S]*?"
            r"proxy_pass\s+http://127\.0\.0\.1:8787;",
        )
        self.assertRegex(
            self.nginx,
            r"location\s+/\s*\{[\s\S]*?"
            r"proxy_pass\s+http://127\.0\.0\.1:8080;",
        )


if __name__ == "__main__":
    unittest.main()

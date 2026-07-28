import unittest
from pathlib import Path


class CustomerCostLabelTests(unittest.TestCase):
    def test_customer_usage_uses_fee_language(self):
        html = Path("iwanttoken-index.html").read_text(encoding="utf-8")

        self.assertIn('"Cost":"\\u8d39\\u7528"', html)
        self.assertIn('"Total API usage cost":"API \\u7d2f\\u8ba1\\u8d39\\u7528"', html)
        self.assertIn('"Requests, tokens, cost":"\\u8bf7\\u6c42\\u3001Token\\u3001\\u8d39\\u7528"', html)
        self.assertIn(
            '"Request records, tokens, cost, latency":"\\u8bf7\\u6c42\\u8bb0\\u5f55\\u3001Token\\u3001\\u8d39\\u7528\\u3001\\u5ef6\\u8fdf"',
            html,
        )

    def test_request_fees_use_precise_money_format(self):
        html = Path("iwanttoken-index.html").read_text(encoding="utf-8")

        self.assertIn("function usageMoney(v)", html)
        self.assertIn("abs<0.0001?6:abs<1?4:2", html)
        self.assertGreaterEqual(html.count("usageMoney(l.total_cost)"), 2)

    def test_b2b_trial_credit_is_always_usd(self):
        html = Path("site/index.html").read_text(encoding="utf-8")

        self.assertIn("USD 5 technical trial", html)
        self.assertIn("amount:'USD 5'", html)
        self.assertNotIn("amount:'CNY", html)


if __name__ == "__main__":
    unittest.main()

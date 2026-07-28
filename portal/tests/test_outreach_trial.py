from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Lock

import pytest

from outreach_trial import (
    PostgresTrialCreditor,
    TrialError,
    OutreachTrialService,
    hash_code,
)


class FakeCreditor:
    def __init__(self):
        self.calls: list[tuple[int, str, str]] = []
        self.orders: dict[str, int] = {}
        self.claimed_emails: set[str] = set()
        self.claimed_users: set[int] = set()
        self._lock = Lock()

    def __call__(
        self,
        user_id: int,
        email: str,
        trade_no: str,
        amount: Decimal,
    ) -> dict[str, object]:
        with self._lock:
            if trade_no in self.orders:
                return {"credited": False, "user_id": self.orders[trade_no]}
            if email in self.claimed_emails or user_id in self.claimed_users:
                raise TrialError("This email or user already received a B2B trial.")
            self.orders[trade_no] = user_id
            self.claimed_emails.add(email)
            self.claimed_users.add(user_id)
            self.calls.append((user_id, trade_no, f"{amount:.8f}"))
            return {"credited": True, "user_id": user_id}


@pytest.fixture
def trial(store):
    for number in range(1, 10):
        store.insert_lead(
            company_name=f"Company {number}",
            domain=f"company-{number}.example",
        )
    creditor = FakeCreditor()
    service = OutreachTrialService(
        store=store,
        secret="test-outreach-secret",
        credit_trial=creditor,
    )
    service.credit_calls = creditor.calls
    return service


def test_issue_code_returns_raw_code_but_stores_only_hash_and_ciphertext(trial):
    raw = trial.issue(lead_id=7, email="buyer@example.com", now=1000)
    row = trial.store.dump_trial_row(7)

    assert raw
    assert row is not None
    assert raw not in row["code_hash"]
    assert raw not in row["code_ciphertext"]
    assert row["code_hash"] == hash_code(raw, "test-outreach-secret")
    assert trial.recover_active_code(7, now=1001) == raw


def test_issue_retry_reuses_the_active_encrypted_code(trial):
    first = trial.issue(7, "buyer@example.com", now=1000)
    second = trial.issue(7, "BUYER@example.com", now=1001)

    assert second == first


def test_redeem_requires_matching_email(trial):
    raw = trial.issue(7, "buyer@example.com", now=1000)

    with pytest.raises(TrialError, match="email"):
        trial.redeem(raw, "other@example.com", user_id=11, now=1001)


def test_redeem_is_idempotent_and_clears_recoverable_ciphertext(trial):
    raw = trial.issue(7, "buyer@example.com", now=1000)
    first = trial.redeem(raw, "buyer@example.com", 11, now=1001)
    second = trial.redeem(raw, "buyer@example.com", 11, now=1002)

    assert first["credited"] is True
    assert second["credited"] is False
    assert trial.credit_calls == [(11, "b2b-trial:7", "5.00000000")]
    row = trial.store.dump_trial_row(7)
    assert row["status"] == "redeemed"
    assert row["code_ciphertext"] == ""


def test_simultaneous_redeems_credit_exactly_once(trial):
    raw = trial.issue(7, "buyer@example.com", now=1000)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda now: trial.redeem(
                    raw,
                    "buyer@example.com",
                    user_id=11,
                    now=now,
                ),
                (1001, 1002),
            )
        )

    assert sorted(result["credited"] for result in results) == [False, True]
    assert trial.credit_calls == [(11, "b2b-trial:7", "5.00000000")]


def test_same_email_or_user_cannot_claim_a_second_lead_trial(trial):
    first = trial.issue(7, "buyer@example.com", now=1000)
    trial.redeem(first, "buyer@example.com", 11, now=1001)

    with pytest.raises(TrialError, match="already received"):
        trial.issue(8, "buyer@example.com", now=1002)
    with pytest.raises(TrialError, match="already received"):
        trial.redeem(
            trial.issue(9, "other@example.com", now=1003),
            "other@example.com",
            11,
            now=1004,
        )


def test_redeemed_code_rejects_a_different_user(trial):
    raw = trial.issue(7, "buyer@example.com", now=1000)
    trial.redeem(raw, "buyer@example.com", 11, now=1001)

    with pytest.raises(TrialError, match="another user"):
        trial.redeem(raw, "buyer@example.com", 12, now=1002)


def test_revoke_and_expiry_cleanup_clear_ciphertext(trial):
    trial.issue(7, "buyer@example.com", now=1000)
    assert trial.revoke(7, now=1001)
    revoked = trial.store.dump_trial_row(7)
    assert revoked["status"] == "revoked"
    assert revoked["code_ciphertext"] == ""

    trial.issue(8, "later@example.com", now=2000)
    cleaned = trial.cleanup_expired(now=2000 + trial.ttl_seconds + 1)
    expired = trial.store.dump_trial_row(8)
    assert cleaned == 1
    assert expired["status"] == "expired"
    assert expired["code_ciphertext"] == ""


def test_missing_expired_and_revoked_codes_are_rejected(trial):
    with pytest.raises(TrialError, match="invalid"):
        trial.inspect("not-a-real-code", "buyer@example.com", now=1000)

    expired = trial.issue(7, "buyer@example.com", now=1000)
    with pytest.raises(TrialError, match="expired"):
        trial.inspect(
            expired,
            "buyer@example.com",
            now=1000 + trial.ttl_seconds + 1,
        )

    revoked = trial.issue(8, "other@example.com", now=2000)
    trial.revoke(8, now=2001)
    with pytest.raises(TrialError, match="revoked"):
        trial.inspect(revoked, "other@example.com", now=2002)


def test_postgres_creditor_uses_b2b_trial_cte_and_retry_lookup():
    queries: list[str] = []
    responses = [
        [],
        [{"user_id": 11}],
        [{"user_id": 11, "out_trade_no": "b2b-trial:7"}],
    ]

    def query_json(sql: str):
        queries.append(sql)
        return responses.pop(0)

    creditor = PostgresTrialCreditor(query_json)
    first = creditor(
        user_id=11,
        email="Buyer@Example.com",
        trade_no="b2b-trial:7",
        amount=Decimal("5.00000000"),
    )
    second = creditor(
        user_id=11,
        email="buyer@example.com",
        trade_no="b2b-trial:7",
        amount=Decimal("5.00000000"),
    )

    assert first == {"credited": True, "user_id": 11}
    assert second == {"credited": False, "user_id": 11}
    cte = queries[1]
    assert "payment_type, payment_trade_no" in cte
    assert "'b2b_trial'" in cte
    assert "5.00000000" in cte
    assert "total_recharged" not in cte
    assert "on conflict (out_trade_no)" in cte
    assert "pg_advisory_xact_lock" in cte


def test_postgres_creditor_rejects_existing_trial_for_other_lead_or_user():
    def query_json(_sql: str):
        return [{"user_id": 99, "out_trade_no": "b2b-trial:2"}]

    creditor = PostgresTrialCreditor(query_json)

    with pytest.raises(TrialError, match="already received"):
        creditor(
            user_id=11,
            email="buyer@example.com",
            trade_no="b2b-trial:7",
            amount=Decimal("5.00000000"),
        )

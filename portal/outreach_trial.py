from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import sqlite3
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from outreach_store import OutreachStore


TRIAL_AMOUNT = Decimal("5.00000000")
TRIAL_TTL_SECONDS = 14 * 24 * 60 * 60


class TrialError(ValueError):
    pass


def hash_code(raw_code: str, secret: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        raw_code.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _normalize_email(value: str) -> str:
    return value.strip().lower()


def _sql_text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _json_rows(inner_sql: str) -> str:
    return (
        "select coalesce(json_agg(row_to_json(result)), '[]'::json) "
        f"from ({inner_sql}) result;"
    )


class PostgresTrialCreditor:
    """Idempotently credits the existing Sub2API PostgreSQL account."""

    def __init__(self, query_json: Callable[[str], Any]):
        self.query_json = query_json

    def __call__(
        self,
        user_id: int,
        email: str,
        trade_no: str,
        amount: Decimal = TRIAL_AMOUNT,
    ) -> dict[str, object]:
        user_id = int(user_id)
        normalized_email = _normalize_email(email)
        if amount != TRIAL_AMOUNT:
            raise TrialError("B2B trial amount must be USD 5.")
        email_sql = _sql_text(normalized_email)
        trade_sql = _sql_text(trade_no)

        existing = self.query_json(
            _json_rows(
                f"""
                select user_id, out_trade_no
                from payment_orders
                where payment_type = 'b2b_trial'
                  and (user_id = {user_id} or lower(user_email) = {email_sql})
                order by id asc
                limit 1
                """
            )
        )
        if existing:
            return self._existing_result(existing[0], user_id, trade_no)

        inserted = self.query_json(
            _json_rows(
                f"""
                with locks as materialized (
                  select
                    pg_advisory_xact_lock(
                      hashtextextended('b2b-trial-email:' || {email_sql}, 0)
                    ),
                    pg_advisory_xact_lock(
                      hashtextextended('b2b-trial-user:' || {user_id}::text, 0)
                    )
                ),
                existing_trial as materialized (
                  select 1
                  from payment_orders, locks
                  where payment_type = 'b2b_trial'
                    and (
                      user_id = {user_id}
                      or lower(user_email) = {email_sql}
                    )
                  limit 1
                ),
                inserted as (
                  insert into payment_orders (
                    user_id, user_email, user_name, amount, pay_amount,
                    payment_type, payment_trade_no, order_type, status,
                    expires_at, paid_at, completed_at, client_ip, src_host,
                    out_trade_no, provider_key, created_at, updated_at
                  )
                  select
                    {user_id}, {email_sql}, {email_sql}, 5.00000000, 0,
                    'b2b_trial', {trade_sql}, 'balance', 'COMPLETED',
                    now() + interval '1 day', now(), now(), '',
                    'b2b-outreach', {trade_sql}, 'b2b-outreach', now(), now()
                  from locks
                  where not exists (select 1 from existing_trial)
                  on conflict (out_trade_no) where out_trade_no <> '' do nothing
                  returning 1
                ),
                credited as (
                  update users
                  set balance = balance + 5.00000000, updated_at = now()
                  where id = {user_id} and exists (select 1 from inserted)
                  returning id as user_id
                )
                select user_id from credited
                """
            )
        )
        if inserted:
            credited_user = int(inserted[0]["user_id"])
            if credited_user != user_id:
                raise TrialError("Trial credit was assigned to another user.")
            return {"credited": True, "user_id": user_id}

        retry = self.query_json(
            _json_rows(
                f"""
                select user_id, out_trade_no
                from payment_orders
                where out_trade_no = {trade_sql}
                  and payment_type = 'b2b_trial'
                limit 1
                """
            )
        )
        if retry:
            return self._existing_result(retry[0], user_id, trade_no)
        raise TrialError("This email or user already received a B2B trial.")

    @staticmethod
    def _existing_result(
        row: dict[str, Any],
        user_id: int,
        trade_no: str,
    ) -> dict[str, object]:
        owner = int(row["user_id"])
        if owner == user_id and str(row.get("out_trade_no", "")) == trade_no:
            return {"credited": False, "user_id": user_id}
        raise TrialError("This email or user already received a B2B trial.")


class OutreachTrialService:
    def __init__(
        self,
        *,
        store: OutreachStore,
        secret: str,
        credit_trial: Callable[
            [int, str, str, Decimal],
            dict[str, object],
        ],
        ttl_seconds: int = TRIAL_TTL_SECONDS,
    ):
        if not secret:
            raise ValueError("OUTREACH_SECRET_KEY is required")
        self.store = store
        self.secret = secret
        self.credit_trial = credit_trial
        self.ttl_seconds = int(ttl_seconds)
        key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
        self._fernet = Fernet(key)

    def issue(self, lead_id: int, email: str, now: int | None = None) -> str:
        issued_at = int(time.time()) if now is None else int(now)
        normalized_email = _normalize_email(email)
        if "@" not in normalized_email:
            raise TrialError("A valid email is required.")
        if self.store.has_redeemed_trial(email=normalized_email):
            raise TrialError("This email already received a B2B trial.")

        existing_lead = self.store.get_trial_by_lead(lead_id)
        if existing_lead is not None:
            if existing_lead["email"] != normalized_email:
                raise TrialError("This lead is assigned to another email.")
            if (
                existing_lead["status"] == "active"
                and issued_at < int(existing_lead["expires_at"])
            ):
                return self._decrypt(str(existing_lead["code_ciphertext"]))
            if (
                existing_lead["status"] == "active"
                and issued_at >= int(existing_lead["expires_at"])
            ):
                self.store.expire_trial(str(existing_lead["code_hash"]), issued_at)
                raise TrialError("This trial code has expired.")
            raise TrialError("This lead trial is no longer available.")

        existing_email = self.store.get_trial_by_email(normalized_email)
        if existing_email is not None:
            raise TrialError("This email already received a B2B trial.")

        raw_code = secrets.token_urlsafe(32)
        digest = hash_code(raw_code, self.secret)
        ciphertext = self._fernet.encrypt(raw_code.encode()).decode("ascii")
        try:
            self.store.insert_trial_code(
                lead_id=lead_id,
                email=normalized_email,
                code_hash=digest,
                code_ciphertext=ciphertext,
                expires_at=issued_at + self.ttl_seconds,
                created_at=issued_at,
            )
        except sqlite3.IntegrityError as exc:
            row = self.store.get_trial_by_lead(lead_id)
            if (
                row is not None
                and row["email"] == normalized_email
                and row["status"] == "active"
                and issued_at < int(row["expires_at"])
            ):
                return self._decrypt(str(row["code_ciphertext"]))
            raise TrialError("This email or lead already has a trial.") from exc
        return raw_code

    def recover_active_code(
        self,
        lead_id: int,
        now: int | None = None,
    ) -> str:
        current = int(time.time()) if now is None else int(now)
        row = self.store.get_trial_by_lead(lead_id)
        if row is None:
            raise TrialError("Trial code is invalid.")
        if row["status"] != "active":
            raise TrialError(f"Trial code is {row['status']}.")
        if current >= int(row["expires_at"]):
            self.store.expire_trial(str(row["code_hash"]), current)
            raise TrialError("Trial code has expired.")
        return self._decrypt(str(row["code_ciphertext"]))

    def inspect(
        self,
        raw_code: str,
        email: str = "",
        now: int | None = None,
    ) -> dict[str, object]:
        current = int(time.time()) if now is None else int(now)
        row = self.store.get_trial_by_hash(hash_code(raw_code, self.secret))
        if row is None:
            raise TrialError("Trial code is invalid.")
        normalized_email = _normalize_email(email)
        if normalized_email and row["email"] != normalized_email:
            raise TrialError("Trial code email does not match.")
        if row["status"] == "active" and current >= int(row["expires_at"]):
            self.store.expire_trial(str(row["code_hash"]), current)
            raise TrialError("Trial code has expired.")
        if row["status"] != "active":
            raise TrialError(f"Trial code is {row['status']}.")
        return {
            "lead_id": int(row["lead_id"]),
            "email": str(row["email"]),
            "status": str(row["status"]),
            "expires_at": int(row["expires_at"]),
            "amount": f"{TRIAL_AMOUNT:.8f}",
        }

    def redeem(
        self,
        raw_code: str,
        email: str,
        user_id: int,
        now: int | None = None,
    ) -> dict[str, object]:
        current = int(time.time()) if now is None else int(now)
        normalized_email = _normalize_email(email)
        digest = hash_code(raw_code, self.secret)
        row = self.store.get_trial_by_hash(digest)
        if row is None:
            raise TrialError("Trial code is invalid.")
        if row["email"] != normalized_email:
            raise TrialError("Trial code email does not match.")
        if row["status"] == "redeemed":
            if int(row["redeemed_user_id"]) != int(user_id):
                raise TrialError("Trial code was redeemed by another user.")
            return {
                "credited": False,
                "user_id": int(user_id),
                "amount": f"{TRIAL_AMOUNT:.8f}",
            }
        if row["status"] == "active" and current >= int(row["expires_at"]):
            self.store.expire_trial(digest, current)
            raise TrialError("Trial code has expired.")
        if row["status"] != "active":
            raise TrialError(f"Trial code is {row['status']}.")
        if self.store.has_redeemed_trial(
            email=normalized_email,
            user_id=user_id,
            exclude_lead_id=int(row["lead_id"]),
        ):
            raise TrialError("This email or user already received a B2B trial.")

        trade_no = f"b2b-trial:{int(row['lead_id'])}"
        result = self.credit_trial(
            int(user_id),
            normalized_email,
            trade_no,
            TRIAL_AMOUNT,
        )
        credited_user = int(result["user_id"])
        if credited_user != int(user_id):
            raise TrialError("Trial credit was assigned to another user.")
        if not self.store.mark_trial_redeemed(digest, int(user_id), current):
            latest = self.store.get_trial_by_hash(digest)
            if (
                latest is None
                or latest["status"] != "redeemed"
                or int(latest["redeemed_user_id"]) != int(user_id)
            ):
                raise TrialError("Trial code redemption could not be finalized.")
        return {
            "credited": bool(result["credited"]),
            "user_id": int(user_id),
            "amount": f"{TRIAL_AMOUNT:.8f}",
        }

    def revoke(self, lead_id: int, now: int | None = None) -> bool:
        del now
        return self.store.revoke_trial(lead_id)

    def cleanup_expired(self, now: int | None = None) -> int:
        current = int(time.time()) if now is None else int(now)
        return self.store.cleanup_expired_trials(current)

    def _decrypt(self, ciphertext: str) -> str:
        if not ciphertext:
            raise TrialError("Trial code is no longer recoverable.")
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode()
        except (InvalidToken, ValueError) as exc:
            raise TrialError("Trial code ciphertext is invalid.") from exc

#!/usr/bin/env python3
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import smtplib
import subprocess
import time
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

from outreach_api import OutreachAPI
from outreach_store import OutreachStore, init_outreach_db
from outreach_trial import (
    OutreachTrialService,
    PostgresTrialCreditor,
    TrialError,
)

SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "").strip()
RESET_SECRET = os.environ.get("PASSWORD_RESET_SECRET", SECRET or "iwanttoken-reset-local").strip()
OUTREACH_SECRET = os.environ.get("OUTREACH_SECRET_KEY", RESET_SECRET).strip()
RESET_TTL_SECONDS = int(os.environ.get("PASSWORD_RESET_TTL_SECONDS", "900"))
DEBUG_RESET_CODES = os.environ.get("DEBUG_PASSWORD_RESET_CODES", "").strip().lower() in {"1", "true", "yes"}
DB = "/home/ubuntu/stripe-fulfillment/events.sqlite3"
LOG = "/home/ubuntu/stripe-fulfillment/orders.log"
GROUP_ID = 2
SUB2API = "http://127.0.0.1:8080"
CUSTOM_RECHARGE_MIN = Decimal(os.environ.get("CUSTOM_RECHARGE_MIN_USD", "0"))
CUSTOM_RECHARGE_MAX = Decimal(os.environ.get("CUSTOM_RECHARGE_MAX_USD", "500"))
CNY_PER_USD = Decimal(os.environ.get("CHECKOUT_CNY_PER_USD", "7.30"))
CUSTOM_RECHARGE_MAX_CNY = (CUSTOM_RECHARGE_MAX * CNY_PER_USD).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
REFERRAL_INVITEE_BONUS = Decimal(os.environ.get("REFERRAL_INVITEE_BONUS_USD", "1.00"))
REFERRAL_INVITER_RATE = Decimal(os.environ.get("REFERRAL_INVITER_RATE", "0.10"))
REFERRAL_INVITER_MAX = Decimal(os.environ.get("REFERRAL_INVITER_MAX_USD", "5.00"))
AGENT_INVITE_COUNT = int(os.environ.get("AGENT_INVITE_COUNT", "20"))
AGENT_INVITE_SEED_CODES = [
    "IWT-7K2P9Q",
    "IWT-M4X8RD",
    "IWT-P6N3VA",
    "IWT-C9T2LM",
    "IWT-R5D8JW",
    "IWT-X2Q7HB",
    "IWT-N8F4KC",
    "IWT-W3L9SZ",
    "IWT-H6V2TY",
    "IWT-Z4A8MP",
    "IWT-K9C3RX",
    "IWT-T2M7QD",
    "IWT-B8N5LV",
    "IWT-Y6P4WG",
    "IWT-D3X9KA",
    "IWT-V7R2CN",
    "IWT-L5Q8TF",
    "IWT-S9H3DM",
    "IWT-A4W7XP",
    "IWT-Q8W6N4",
]

PLANS = {
    "plink_1TenVZFoZ7ISj5s1o2arR36F": {"name": "Business", "quota": "120.00000000", "pay_amount": "100.00000000"},
    "plink_1TemmNFoZ7ISj5s1ZZ4F9MOU": {"name": "Basic", "quota": "5.00000000", "pay_amount": "5.00000000"},
    "plink_1TemmPFoZ7ISj5s184kDcjEG": {"name": "Standard", "quota": "22.00000000", "pay_amount": "20.00000000"},
    "plink_1TemmSFoZ7ISj5s1gYn6P27J": {"name": "Pro", "quota": "58.00000000", "pay_amount": "50.00000000"},
}
RECHARGE_PACKAGES = {
    "Starter": {"name": "Starter", "quota": Decimal("9.90"), "pay_amount": Decimal("9.90"), "cny_pay_amount": Decimal("72.30")},
    "Basic": {"name": "Basic", "quota": Decimal("22.00"), "pay_amount": Decimal("20.00"), "cny_pay_amount": Decimal("146.00")},
    "Pro": {"name": "Pro", "quota": Decimal("58.00"), "pay_amount": Decimal("50.00"), "cny_pay_amount": Decimal("365.00")},
    "Business": {"name": "Business", "quota": Decimal("120.00"), "pay_amount": Decimal("100.00"), "cny_pay_amount": Decimal("730.00")},
    "Enterprise": {"name": "Enterprise", "quota": Decimal("250.00"), "pay_amount": Decimal("200.00"), "cny_pay_amount": Decimal("1460.00")},
}


def default_agent_invite_codes():
    limit = min(max(AGENT_INVITE_COUNT, 0), len(AGENT_INVITE_SEED_CODES))
    return [(AGENT_INVITE_SEED_CODES[i], f"Proxy {i + 1:02d}") for i in range(limit)]


def init_db():
    init_outreach_db(DB)
    con = sqlite3.connect(DB)
    con.execute("create table if not exists events (id text primary key, created_at integer not null)")
    con.execute(
        """
        create table if not exists rate_limits (
            key text not null,
            action text not null,
            created_at integer not null
        )
        """
    )
    con.execute("create index if not exists idx_rate_limits_key on rate_limits(key, action, created_at)")
    con.execute(
        """
        create table if not exists email_events (
            id integer primary key autoincrement,
            email text not null,
            event text not null,
            delivery text not null,
            status text not null,
            error text,
            created_at integer not null
        )
        """
    )
    con.execute("create index if not exists idx_email_events_created on email_events(created_at)")
    con.execute(
        """
        create table if not exists password_reset_tokens (
            id integer primary key autoincrement,
            email text not null,
            code_hash text not null,
            expires_at integer not null,
            attempts integer not null default 0,
            used_at integer,
            debug_code text,
            created_at integer not null
        )
        """
    )
    con.execute("create index if not exists idx_password_reset_email on password_reset_tokens(email, created_at)")
    con.execute(
        """
        create table if not exists referral_codes (
            user_id integer primary key,
            code text not null unique,
            created_at integer not null
        )
        """
    )
    con.execute("create unique index if not exists idx_referral_codes_code on referral_codes(code)")
    con.execute(
        """
        create table if not exists referral_links (
            invited_user_id integer primary key,
            inviter_user_id integer not null,
            code text not null,
            status text not null default 'pending',
            created_at integer not null,
            rewarded_at integer,
            reward_session text
        )
        """
    )
    con.execute("create index if not exists idx_referral_links_inviter on referral_links(inviter_user_id, created_at)")
    con.execute(
        """
        create table if not exists referral_rewards (
            id integer primary key autoincrement,
            invited_user_id integer not null,
            inviter_user_id integer not null,
            session_id text not null unique,
            pay_amount text not null,
            inviter_reward text not null,
            invited_reward text not null,
            created_at integer not null
        )
        """
    )
    con.execute("create index if not exists idx_referral_rewards_inviter on referral_rewards(inviter_user_id, created_at)")
    con.execute(
        """
        create table if not exists agent_invite_codes (
            code text primary key,
            name text not null,
            status text not null default 'active',
            created_at integer not null
        )
        """
    )
    existing_columns = {row[1] for row in con.execute("pragma table_info(agent_invite_codes)").fetchall()}
    if "owner_user_id" not in existing_columns:
        con.execute("alter table agent_invite_codes add column owner_user_id integer")
    if "owner_email" not in existing_columns:
        con.execute("alter table agent_invite_codes add column owner_email text")
    if "bound_at" not in existing_columns:
        con.execute("alter table agent_invite_codes add column bound_at integer")
    con.execute("update agent_invite_codes set status='legacy' where upper(code) like 'AGENT%' and status='active'")
    now = int(time.time())
    for code, name in default_agent_invite_codes():
        con.execute(
            """
            insert into agent_invite_codes(code, name, status, created_at)
            values(?, ?, 'active', ?)
            on conflict(code) do nothing
            """,
            (code, name, now),
        )
    con.commit()
    con.close()


def rate_limit_key(value):
    return hashlib.sha256((value or "unknown").strip().lower().encode()).hexdigest()


def check_rate_limit(action, key, limit, window_seconds):
    now = int(time.time())
    con = sqlite3.connect(DB)
    try:
        con.execute("delete from rate_limits where created_at < ?", (now - max(window_seconds * 2, 3600),))
        count = con.execute(
            "select count(*) from rate_limits where action=? and key=? and created_at>=?",
            (action, rate_limit_key(key), now - window_seconds),
        ).fetchone()[0]
        if count >= limit:
            con.commit()
            return False
        con.execute(
            "insert into rate_limits(key, action, created_at) values(?, ?, ?)",
            (rate_limit_key(key), action, now),
        )
        con.commit()
        return True
    finally:
        con.close()


def clear_rate_limit(action, key):
    con = sqlite3.connect(DB)
    try:
        con.execute("delete from rate_limits where action=? and key=?", (action, rate_limit_key(key)))
        con.commit()
    finally:
        con.close()


def decimal_money(value):
    try:
        amount = Decimal(str(value or "0"))
    except (InvalidOperation, ValueError):
        amount = Decimal("0")
    return amount.quantize(Decimal("0.00000000"), rounding=ROUND_HALF_UP)


def normalize_invite_code(value):
    code = "".join(ch for ch in (value or "").strip().upper() if ch.isalnum() or ch == "-")
    return code[:32]


def generate_invite_code():
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "IWT" + "".join(secrets.choice(alphabet) for _ in range(7))


def invite_code_lookup_values(code):
    normalized = normalize_invite_code(code)
    compact = normalized.replace("-", "")
    values = [normalized]
    if compact and compact != normalized:
        values.append(compact)
    return values


def invite_code_match_sql(column="code"):
    return f"(upper({column})=? or upper(replace({column}, '-', ''))=?)"


def get_or_create_invite_code(user_id):
    init_db()
    user_id = int(user_id)
    con = sqlite3.connect(DB)
    try:
        row = con.execute("select code from referral_codes where user_id=?", (user_id,)).fetchone()
        if row:
            return row[0]
        now = int(time.time())
        for _ in range(12):
            code = generate_invite_code()
            try:
                con.execute(
                    "insert into referral_codes(user_id, code, created_at) values(?, ?, ?)",
                    (user_id, code, now),
                )
                con.commit()
                return code
            except sqlite3.IntegrityError:
                continue
        raise RuntimeError("Could not generate invite code")
    finally:
        con.close()


def validate_invite_code(invite_code):
    init_db()
    raw = (invite_code or "").strip()
    code = normalize_invite_code(raw)
    if not raw:
        return {"valid": True, "code": "", "type": "none"}
    if not code:
        return {"valid": False, "code": "", "type": "invalid"}
    con = sqlite3.connect(DB)
    try:
        lookup = invite_code_lookup_values(code)
        row = con.execute(
            f"select code from referral_codes where {invite_code_match_sql()}",
            (lookup[0], lookup[-1]),
        ).fetchone()
        if row:
            return {"valid": True, "code": row[0], "type": "user"}
        agent = con.execute(
            f"select code, owner_user_id from agent_invite_codes where {invite_code_match_sql()} and status='active'",
            (lookup[0], lookup[-1]),
        ).fetchone()
        if agent:
            return {"valid": True, "code": agent[0], "type": "agent", "owner_user_id": agent[1]}
        return {"valid": False, "code": code, "type": "invalid"}
    finally:
        con.close()


def bind_agent_invite_code(code, owner_user_id=None, owner_email=""):
    init_db()
    normalized = normalize_invite_code(code)
    if not normalized:
        raise ValueError("Invite code is required")
    owner = None if owner_user_id in (None, "") else int(owner_user_id)
    email = (owner_email or "").strip().lower()
    lookup = invite_code_lookup_values(normalized)
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    try:
        row = con.execute(
            f"select code from agent_invite_codes where {invite_code_match_sql()} and status='active'",
            (lookup[0], lookup[-1]),
        ).fetchone()
        if not row:
            raise ValueError("Agent invite code not found")
        now = int(time.time())
        con.execute(
            "update agent_invite_codes set owner_user_id=?, owner_email=?, bound_at=? where code=?",
            (owner, email, now, row["code"]),
        )
        if owner is not None:
            con.execute(
                "update referral_links set inviter_user_id=? where upper(code)=upper(?) and inviter_user_id=0",
                (owner, row["code"]),
            )
        con.commit()
        return {"status": "bound", "code": row["code"], "owner_user_id": owner, "owner_email": email}
    finally:
        con.close()


def bind_referral_on_register(invited_user_id, invite_code):
    init_db()
    invited_user_id = int(invited_user_id)
    code = normalize_invite_code(invite_code)
    lookup = invite_code_lookup_values(code)
    get_or_create_invite_code(invited_user_id)
    if not code:
        return {"status": "none"}
    con = sqlite3.connect(DB)
    try:
        row = con.execute(
            f"select user_id, code from referral_codes where {invite_code_match_sql()}",
            (lookup[0], lookup[-1]),
        ).fetchone()
        is_agent_code = False
        if not row:
            agent = con.execute(
                f"select code, name, owner_user_id from agent_invite_codes where {invite_code_match_sql()} and status='active'",
                (lookup[0], lookup[-1]),
            ).fetchone()
            if not agent:
                return {"status": "invalid"}
            row = (int(agent[2] or 0), agent[0])
            is_agent_code = True
        inviter_user_id = int(row[0])
        if inviter_user_id == invited_user_id:
            return {"status": "self"}
        now = int(time.time())
        try:
            con.execute(
                """
                insert into referral_links(invited_user_id, inviter_user_id, code, status, created_at)
                values(?, ?, ?, 'pending', ?)
                """,
                (invited_user_id, inviter_user_id, row[1], now),
            )
            con.commit()
            return {"status": "linked", "invite_code": row[1], "agent": is_agent_code, "inviter_user_id": inviter_user_id}
        except sqlite3.IntegrityError:
            existing = con.execute(
                "select code, status from referral_links where invited_user_id=?",
                (invited_user_id,),
            ).fetchone()
            return {"status": "existing", "invite_code": existing[0] if existing else row[1]}
    finally:
        con.close()


def apply_referral_reward(invited_user_id, pay_amount, session_id):
    init_db()
    invited_user_id = int(invited_user_id)
    safe_session = str(session_id or "unknown")[:64]
    paid = decimal_money(pay_amount)
    if paid <= 0:
        return None
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    try:
        row = con.execute(
            """
            select invited_user_id, inviter_user_id, status
            from referral_links
            where invited_user_id=? and rewarded_at is null
            """,
            (invited_user_id,),
        ).fetchone()
        if not row:
            return None
        inviter_user_id = int(row["inviter_user_id"])
        if inviter_user_id == invited_user_id:
            return None
        inviter_reward = min(decimal_money(paid * REFERRAL_INVITER_RATE), decimal_money(REFERRAL_INVITER_MAX))
        invited_reward = decimal_money(REFERRAL_INVITEE_BONUS)
        now = int(time.time())
        con.execute(
            """
            insert into referral_rewards(invited_user_id, inviter_user_id, session_id, pay_amount, inviter_reward, invited_reward, created_at)
            values(?, ?, ?, ?, ?, ?, ?)
            """,
            (
                invited_user_id,
                inviter_user_id,
                safe_session,
                str(paid),
                str(inviter_reward),
                str(invited_reward),
                now,
            ),
        )
        con.execute(
            "update referral_links set status='rewarded', rewarded_at=?, reward_session=? where invited_user_id=?",
            (now, safe_session, invited_user_id),
        )
        con.commit()
    except sqlite3.IntegrityError:
        con.rollback()
        return None
    finally:
        con.close()
    psql(
        f"""
        -- referral reward inviter id = {inviter_user_id}, invited id = {invited_user_id}
        update users
        set balance = case
            when id = {inviter_user_id} then balance + {inviter_reward}
            when id = {invited_user_id} then balance + {invited_reward}
            else balance
        end,
        updated_at = now()
        where id in ({inviter_user_id}, {invited_user_id});
        """
    )
    return {
        "inviter_user_id": inviter_user_id,
        "invited_user_id": invited_user_id,
        "inviter_reward": str(inviter_reward),
        "invited_reward": str(invited_reward),
        "session_id": safe_session,
    }


def referral_summary(user_id):
    init_db()
    user_id = int(user_id)
    code = get_or_create_invite_code(user_id)
    agent_invite = agent_invite_summary_for_user(user_id)
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    try:
        stats = con.execute(
            """
            select
              count(*) as invited_count,
              count(*) filter(where status='rewarded') as rewarded_count
            from referral_links
            where inviter_user_id=?
            """,
            (user_id,),
        ).fetchone()
        rewards = con.execute(
            """
            select coalesce(sum(cast(inviter_reward as real)), 0) as total_inviter_reward
            from referral_rewards
            where inviter_user_id=?
            """,
            (user_id,),
        ).fetchone()
        my_link = con.execute(
            "select inviter_user_id, status from referral_links where invited_user_id=?",
            (user_id,),
        ).fetchone()
    finally:
        con.close()
    invited_count = int(stats["invited_count"] or 0) if stats else 0
    rewarded_count = int(stats["rewarded_count"] or 0) if stats else 0
    total_reward_raw = rewards["total_inviter_reward"] if rewards else 0
    total_reward = Decimal(str(total_reward_raw or 0)).quantize(Decimal("0.01"))
    return {
        "invite_code": code,
        "invite_link": f"https://iwanttoken.online/sign-up?ref={code}",
        "invited_count": invited_count,
        "rewarded_count": rewarded_count,
        "pending_count": max(invited_count - rewarded_count, 0),
        "total_inviter_reward": str(total_reward),
        "invitee_bonus": str(decimal_money(REFERRAL_INVITEE_BONUS).quantize(Decimal("0.01"))),
        "inviter_rate_percent": str((REFERRAL_INVITER_RATE * Decimal("100")).quantize(Decimal("0.01"))),
        "inviter_max": str(decimal_money(REFERRAL_INVITER_MAX).quantize(Decimal("0.01"))),
        "referred_by": int(my_link["inviter_user_id"]) if my_link else None,
        "referral_status": my_link["status"] if my_link else "none",
        "agent_invite": agent_invite,
    }


def agent_invite_summary_query():
    return """
    select
      a.code,
      a.name,
      a.status,
      a.owner_user_id,
      a.owner_email,
      'https://iwanttoken.online/sign-up?ref=' || a.code as invite_link,
      count(l.invited_user_id) as invited_users,
      count(l.invited_user_id) filter(where l.status='rewarded') as rewarded_users,
      coalesce(sum(cast(r.pay_amount as real)), 0) as total_pay_amount,
      coalesce(sum(cast(r.pay_amount as real)), 0) as first_pay_amount,
      coalesce(sum(cast(r.inviter_reward as real)), 0) as total_agent_reward,
      group_concat(l.invited_user_id) as invited_user_ids
    from agent_invite_codes a
    left join referral_links l on upper(l.code)=upper(a.code)
    left join referral_rewards r on r.invited_user_id=l.invited_user_id
    where a.status='active'
    group by a.code, a.name, a.status, a.owner_user_id, a.owner_email
    order by a.name
    """


def agent_invite_summary_for_user(user_id):
    init_db()
    user_id = int(user_id)
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    try:
        row = con.execute(
            """
            select
              a.code,
              a.name,
              a.status,
              a.owner_user_id,
              a.owner_email,
              'https://iwanttoken.online/sign-up?ref=' || a.code as invite_link,
              count(l.invited_user_id) as invited_users,
              count(l.invited_user_id) filter(where l.status='rewarded') as rewarded_users,
              coalesce(sum(cast(r.pay_amount as real)), 0) as total_pay_amount
            from agent_invite_codes a
            left join referral_links l on upper(l.code)=upper(a.code)
            left join referral_rewards r on r.invited_user_id=l.invited_user_id
            where a.status='active' and a.owner_user_id=?
            group by a.code, a.name, a.status, a.owner_user_id, a.owner_email
            order by a.name
            limit 1
            """,
            (user_id,),
        ).fetchone()
    finally:
        con.close()
    if not row:
        return None
    invited_users = int(row["invited_users"] or 0)
    rewarded_users = int(row["rewarded_users"] or 0)
    total_pay = Decimal(str(row["total_pay_amount"] or 0)).quantize(Decimal("0.01"))
    return {
        "code": row["code"],
        "name": row["name"],
        "status": row["status"],
        "owner_user_id": row["owner_user_id"],
        "owner_email": row["owner_email"],
        "invite_link": row["invite_link"],
        "invited_users": invited_users,
        "rewarded_users": rewarded_users,
        "pending_users": max(invited_users - rewarded_users, 0),
        "invited_count": invited_users,
        "rewarded_count": rewarded_users,
        "pending_count": max(invited_users - rewarded_users, 0),
        "total_pay_amount": str(total_pay),
    }


def agent_invite_summary():
    init_db()
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    try:
        rows = [dict(row) for row in con.execute(agent_invite_summary_query()).fetchall()]
    finally:
        con.close()
    all_ids = []
    for row in rows:
        ids = [int(x) for x in str(row.get("invited_user_ids") or "").split(",") if str(x).strip().isdigit()]
        row["invited_user_ids_list"] = ids
        all_ids.extend(ids)
    payment_totals = {}
    if all_ids:
        ids_sql = ",".join(str(int(x)) for x in sorted(set(all_ids)))
        for item in psql_json(
            f"""
            select coalesce(json_agg(row_to_json(t)), '[]'::json) from (
              select user_id::int, coalesce(sum(pay_amount),0)::text as total_pay_amount
              from payment_orders
              where status='COMPLETED' and user_id in ({ids_sql})
              group by user_id
            ) t;
            """
        ):
            payment_totals[int(item["user_id"])] = Decimal(str(item.get("total_pay_amount") or "0"))
    result = []
    for row in rows:
        ids = row.pop("invited_user_ids_list", [])
        total_pay = sum((payment_totals.get(int(uid), Decimal("0")) for uid in ids), Decimal("0"))
        if not total_pay:
            total_pay = Decimal(str(row.get("first_pay_amount") or "0"))
        result.append(
            {
                "code": row["code"],
                "name": row["name"],
                "status": row["status"],
                "owner_user_id": row.get("owner_user_id"),
                "owner_email": row.get("owner_email") or "",
                "invite_link": row["invite_link"],
                "invited_users": int(row.get("invited_users") or 0),
                "rewarded_users": int(row.get("rewarded_users") or 0),
                "total_pay_amount": str(total_pay.quantize(Decimal("0.01"))),
                "first_pay_amount": str(Decimal(str(row.get("first_pay_amount") or "0")).quantize(Decimal("0.01"))),
                "total_agent_reward": str(Decimal(str(row.get("total_agent_reward") or "0")).quantize(Decimal("0.01"))),
            }
        )
    return result


def record_email_event(email, event, delivery, status, error=""):
    con = sqlite3.connect(DB)
    try:
        con.execute(
            "insert into email_events(email, event, delivery, status, error, created_at) values(?, ?, ?, ?, ?, ?)",
            ((email or "").strip().lower(), event, delivery, status, error[:500], int(time.time())),
        )
        con.commit()
    finally:
        con.close()


def seen(event_id):
    con = sqlite3.connect(DB)
    try:
        con.execute("insert into events(id, created_at) values(?, ?)", (event_id, int(time.time())))
        con.commit()
        return False
    except sqlite3.IntegrityError:
        return True
    finally:
        con.close()


def verify_stripe(raw, sig):
    if not SECRET:
        return False, "missing STRIPE_WEBHOOK_SECRET"
    parts = dict(item.split("=", 1) for item in sig.split(",") if "=" in item)
    ts, got = parts.get("t"), parts.get("v1")
    if not ts or not got:
        return False, "bad signature header"
    signed = (ts + ".").encode() + raw
    expected = hmac.new(SECRET.encode(), signed, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, got):
        return False, "signature mismatch"
    return True, "ok"


def q(s):
    return (s or "").replace("'", "''")


def psql(sql, capture=False):
    cmd = ["docker", "exec", "-i", "sub2api-postgres", "psql", "-U", "sub2api", "-d", "sub2api", "-v", "ON_ERROR_STOP=1"]
    cmd += ["-Atc" if capture else "-c", sql]
    result = subprocess.run(cmd, check=True, text=True, input="", capture_output=capture)
    return result.stdout.strip() if capture else ""


def psql_json(sql):
    out = psql(sql, True)
    return json.loads(out) if out else []


OUTREACH_STORE = OutreachStore(DB)
OUTREACH_TRIAL = OutreachTrialService(
    store=OUTREACH_STORE,
    secret=OUTREACH_SECRET,
    credit_trial=PostgresTrialCreditor(psql_json),
)
OUTREACH_API = OutreachAPI(
    store=OUTREACH_STORE,
    trial_service=OUTREACH_TRIAL,
    query_json=psql_json,
)


def sha256_password(password):
    return hashlib.sha256(password.encode()).hexdigest()


def bcrypt_password(password):
    try:
        import bcrypt

        return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=10)).decode()
    except ImportError:
        try:
            import crypt

            if hasattr(crypt, "METHOD_BLOWFISH"):
                return crypt.crypt(password, crypt.mksalt(crypt.METHOD_BLOWFISH))
        except Exception:
            pass
    raise RuntimeError("bcrypt password hashing is unavailable")


def reset_code_hash(email, code):
    msg = f"{email.strip().lower()}:{code.strip()}".encode()
    return hmac.new(RESET_SECRET.encode(), msg, hashlib.sha256).hexdigest()


def find_user_id_by_email(email):
    email = (email or "").strip().lower()
    if not email or "@" not in email:
        return ""
    return psql(f"select id from users where lower(email)=lower('{q(email)}') and deleted_at is null limit 1;", True).strip()


def send_reset_email(email, code):
    host = os.environ.get("SMTP_HOST", "").strip()
    if not host:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"created_at": int(time.time()), "event": "password_reset_code", "email": email, "code": code}, ensure_ascii=False) + "\n")
        return "log"
    port = int(os.environ.get("SMTP_PORT", "587"))
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASSWORD", "")
    sender = os.environ.get("SMTP_FROM", user or "support@iwanttoken.online").strip()
    use_ssl = os.environ.get("SMTP_SSL", "").lower() in {"1", "true", "yes"}
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = email
    msg["Subject"] = "iwanttoken password reset code"
    msg.set_content(
        "Your iwanttoken password reset code is:\n\n"
        f"{code}\n\n"
        "This code expires in 15 minutes. If you did not request it, you can ignore this email."
    )
    mailer = smtplib.SMTP_SSL(host, port, timeout=15) if use_ssl else smtplib.SMTP(host, port, timeout=15)
    with mailer:
        if not use_ssl:
            mailer.starttls()
        if user:
            mailer.login(user, password)
        mailer.send_message(msg)
    return "email"


def portal_password_reset_request(body):
    email = (body.get("email") or "").strip().lower()
    if not email or "@" not in email:
        return {"code": 400, "message": "Valid email is required"}
    if not check_rate_limit("password_reset_request", email, 3, 900):
        return {"code": 429, "message": "Too many reset requests. Please wait before trying again."}
    user_id = find_user_id_by_email(email)
    delivery = "none"
    if user_id:
        code = f"{secrets.randbelow(1000000):06d}"
        now = int(time.time())
        con = sqlite3.connect(DB)
        con.execute(
            "insert into password_reset_tokens(email, code_hash, expires_at, debug_code, created_at) values(?, ?, ?, ?, ?)",
            (email, reset_code_hash(email, code), now + RESET_TTL_SECONDS, code if DEBUG_RESET_CODES else None, now),
        )
        con.commit()
        con.close()
        try:
            delivery = send_reset_email(email, code)
            record_email_event(email, "password_reset", delivery, "sent")
        except Exception as e:
            delivery = "failed"
            record_email_event(email, "password_reset", delivery, "failed", str(e))
    return {"code": 0, "message": "If the email exists, a reset code has been sent.", "data": {"delivery": delivery}}


def portal_password_reset_confirm(body):
    email = (body.get("email") or "").strip().lower()
    code = (body.get("code") or "").strip()
    password = body.get("password") or ""
    if not email or "@" not in email:
        return {"code": 400, "message": "Valid email is required"}
    if len(code) != 6 or not code.isdigit():
        return {"code": 400, "message": "Invalid reset code"}
    if len(password) < 8:
        return {"code": 400, "message": "Password must be at least 8 characters"}
    user_id = find_user_id_by_email(email)
    if not user_id:
        return {"code": 400, "message": "Invalid reset code"}
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    row = con.execute(
        "select id, code_hash, expires_at, attempts from password_reset_tokens where email=? and used_at is null order by created_at desc limit 1",
        (email,),
    ).fetchone()
    if not row:
        con.close()
        return {"code": 400, "message": "Invalid reset code"}
    if int(row["expires_at"]) < int(time.time()):
        con.close()
        return {"code": 400, "message": "Reset code has expired"}
    if int(row["attempts"]) >= 5:
        con.close()
        return {"code": 400, "message": "Too many attempts. Request a new code."}
    if not hmac.compare_digest(row["code_hash"], reset_code_hash(email, code)):
        con.execute("update password_reset_tokens set attempts=attempts+1 where id=?", (row["id"],))
        con.commit()
        con.close()
        return {"code": 400, "message": "Invalid reset code"}
    password_hash = bcrypt_password(password)
    psql(f"update users set password_hash='{q(password_hash)}', updated_at=now() where id={int(user_id)};")
    con.execute("update password_reset_tokens set used_at=? where id=?", (int(time.time()), row["id"]))
    con.commit()
    con.close()
    return {"code": 0, "message": "Password updated successfully"}


def grant_group(user_id):
    psql(f"insert into user_allowed_groups (user_id, group_id, created_at) values ({int(user_id)}, {GROUP_ID}, now()) on conflict do nothing;")


def sub2api_post(path, body):
    raw = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(SUB2API + path, data=raw, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8"))
        except Exception:
            return {"code": e.code, "message": str(e)}


def verify_user_token(auth_header):
    if not auth_header.lower().startswith("bearer "):
        raise ValueError("missing bearer token")
    req = urllib.request.Request(SUB2API + "/api/v1/auth/me", headers={"Authorization": auth_header})
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if data.get("code") != 0:
        raise ValueError("invalid user token")
    user = data.get("data") or {}
    if not user.get("id"):
        raise ValueError("invalid user profile")
    return user


def find_email(identifier):
    identifier = (identifier or "").strip().lower()
    if "@" in identifier:
        return identifier
    email = psql(f"select email from users where lower(username)=lower('{q(identifier)}') and deleted_at is null limit 1;", True)
    return email.strip() if email else identifier


def portal_login(body):
    identifier = body.get("username") or body.get("email")
    email = find_email(identifier)
    limit_key = email or identifier or "unknown"
    if not check_rate_limit("login_attempt", limit_key, 6, 600):
        return {"code": 429, "message": "Too many login attempts. Please wait before trying again."}
    data = sub2api_post("/api/v1/auth/login", {"email": email, "password": body.get("password", "")})
    if data.get("code") == 0 and data.get("data", {}).get("user", {}).get("id"):
        clear_rate_limit("login_attempt", limit_key)
        grant_group(data["data"]["user"]["id"])
    return data


def portal_register(body):
    username = (body.get("username") or "").strip()
    email = (body.get("email") or "").strip().lower()
    password = body.get("password") or ""
    invite_code = body.get("invite_code") or body.get("referral_code") or body.get("ref") or ""
    b2b_trial_code = (body.get("b2b_trial_code") or "").strip()
    if not username:
        return {"code": 400, "message": "Username is required"}
    if not email or "@" not in email:
        return {"code": 400, "message": "Valid email is required"}
    if len(password) < 8:
        return {"code": 400, "message": "Password must be at least 8 characters"}
    if b2b_trial_code:
        try:
            OUTREACH_TRIAL.inspect(b2b_trial_code, email=email)
        except TrialError:
            return {"code": 400, "message": "Invalid or unavailable B2B trial code"}
    invite_check = validate_invite_code(invite_code)
    if invite_code and not invite_check["valid"]:
        return {"code": 400, "message": "Invalid invite code"}
    invite_code = invite_check["code"]
    data = sub2api_post("/api/v1/auth/register", {"email": email, "password": password})
    if data.get("code") == 0 and data.get("data", {}).get("user", {}).get("id"):
        user_id = int(data["data"]["user"]["id"])
        psql(f"update users set username='{q(username)}', updated_at=now() where id={user_id};")
        grant_group(user_id)
        referral = bind_referral_on_register(user_id, invite_code)
        data["data"]["user"]["username"] = username
        data["data"]["referral"] = referral
        if b2b_trial_code:
            try:
                data["data"]["trial"] = OUTREACH_API.redeem_trial(
                    {"id": user_id, "email": email, "role": "user"},
                    {"code": b2b_trial_code},
                )
                data["data"]["trial_pending"] = False
            except Exception:
                data["data"]["trial_pending"] = True
    return data


def ensure_user(email):
    email = (email or "").strip().lower()
    if not email:
        raise ValueError("checkout email is missing")
    user_id = psql(f"select id from users where lower(email)=lower('{q(email)}') and deleted_at is null limit 1;", True)
    if user_id:
        grant_group(int(user_id))
        return int(user_id), False, None
    temp_password = "it-" + secrets.token_urlsafe(9)
    password_hash = bcrypt_password(temp_password)
    username = email.split("@")[0][:80]
    sql = f"""
    insert into users (email, password_hash, role, balance, concurrency, status, username, notes, signup_source, created_at, updated_at)
    values ('{q(email)}', '{password_hash}', 'user', 0, 5, 'active', '{q(username)}', 'Created by Stripe checkout', 'email', now(), now())
    returning id;
    """
    user_id = int(psql(sql, True).splitlines()[-1])
    grant_group(user_id)
    psql(f"insert into auth_identities (user_id, provider_type, provider_key, provider_subject, verified_at, metadata, created_at, updated_at) values ({user_id}, 'email', 'default', '{q(email)}', now(), '{{}}'::jsonb, now(), now()) on conflict do nothing;")
    return user_id, True, temp_password


def recharge_user(email, plan, session_id):
    user_id, created, temp_password = ensure_user(email)
    quota = plan["quota"]
    pay_amount = plan.get("pay_amount", quota)
    currency = normalize_checkout_currency(plan.get("currency", "usd"))
    payment_type = "cn_aggregate_cny" if currency == "cny" else "stripe_usd"
    safe_session = q(session_id or "unknown")[:64]
    safe_email = q(email)[:255]
    psql(f"""
    update users set balance = balance + {quota}, total_recharged = total_recharged + {quota}, updated_at = now() where id = {user_id};
    insert into payment_orders (user_id, user_email, user_name, amount, pay_amount, payment_type, payment_trade_no, order_type, status, expires_at, paid_at, completed_at, client_ip, src_host, out_trade_no, provider_key, created_at, updated_at)
    values ({user_id}, '{safe_email}', '{safe_email}', {quota}, {pay_amount}, '{payment_type}', '{safe_session}', 'balance', 'COMPLETED', now() + interval '1 day', now(), now(), '', 'stripe', '{safe_session}', 'stripe', now(), now())
    on conflict (out_trade_no) where out_trade_no <> '' do nothing;
    """)
    referral_reward = apply_referral_reward(user_id, pay_amount, session_id)
    record = {
        "created_at": int(time.time()),
        "email": email,
        "user_id": user_id,
        "user_created": created,
        "temp_password": temp_password,
        "plan": plan["name"],
        "recharge_usd": quota,
        "session_id": session_id,
        "dashboard": "https://iwanttoken.online/dashboard",
        "base_url": "https://api.iwanttoken.online/v1",
        "model": "deepseek-v4-flash",
        "mode": "account_balance_recharge",
        "referral_reward": referral_reward,
    }
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def recharge_existing_user(user_id, plan, session_id):
    user_id = int(user_id)
    email = psql(f"select email from users where id={user_id} and deleted_at is null limit 1;", True).strip()
    if not email:
        raise ValueError("checkout user is missing")
    grant_group(user_id)
    quota = plan["quota"]
    pay_amount = plan.get("pay_amount", quota)
    currency = normalize_checkout_currency(plan.get("currency", "usd"))
    payment_type = "cn_aggregate_cny" if currency == "cny" else "stripe_usd"
    safe_session = q(session_id or "unknown")[:64]
    safe_email = q(email)[:255]
    psql(f"""
    update users set balance = balance + {quota}, total_recharged = total_recharged + {quota}, updated_at = now() where id = {user_id};
    insert into payment_orders (user_id, user_email, user_name, amount, pay_amount, payment_type, payment_trade_no, order_type, status, expires_at, paid_at, completed_at, client_ip, src_host, out_trade_no, provider_key, created_at, updated_at)
    values ({user_id}, '{safe_email}', '{safe_email}', {quota}, {pay_amount}, '{payment_type}', '{safe_session}', 'balance', 'COMPLETED', now() + interval '1 day', now(), now(), '', 'stripe', '{safe_session}', 'stripe', now(), now())
    on conflict (out_trade_no) where out_trade_no <> '' do nothing;
    """)
    referral_reward = apply_referral_reward(user_id, pay_amount, session_id)
    record = {
        "created_at": int(time.time()),
        "email": email,
        "user_id": user_id,
        "user_created": False,
        "plan": plan["name"],
        "recharge_usd": quota,
        "session_id": session_id,
        "dashboard": "https://iwanttoken.online/dashboard",
        "base_url": "https://api.iwanttoken.online/v1",
        "model": "deepseek-v4-flash",
        "mode": "account_balance_recharge",
        "referral_reward": referral_reward,
    }
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def parse_custom_amount(value):
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        raise ValueError("Enter a valid recharge amount")
    if amount < CUSTOM_RECHARGE_MIN:
        raise ValueError(f"Minimum custom recharge is ${CUSTOM_RECHARGE_MIN}")
    if amount > CUSTOM_RECHARGE_MAX:
        raise ValueError(f"Maximum custom recharge is ${CUSTOM_RECHARGE_MAX}")
    return amount


def checkout_decimal(value):
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def normalize_checkout_currency(value):
    currency = str(value or "usd").strip().lower()
    if currency not in {"usd", "cny"}:
        raise ValueError("Unsupported checkout currency")
    return currency


def build_domestic_checkout_data(user, amount, credit_amount, plan_name):
    amount = checkout_decimal(amount)
    credit_amount = checkout_decimal(credit_amount)
    return {
        "provider": "cn_aggregate",
        "status": "not_configured",
        "currency": "cny",
        "amount": str(amount),
        "credit_amount": str(credit_amount),
        "plan": str(plan_name or "Custom"),
        "message": "Chinese Alipay and WeChat Pay provider is not configured yet",
    }


def build_checkout_session_data(user, amount, credit_amount, plan_name, currency="usd"):
    currency = normalize_checkout_currency(currency)
    if currency != "usd":
        raise ValueError("Stripe checkout is only enabled for USD")
    amount = checkout_decimal(amount)
    credit_amount = checkout_decimal(credit_amount)
    amount_cents = int((amount * 100).to_integral_value())
    user_id = str(user["id"])
    email = (user.get("email") or "").strip().lower()
    return {
        "mode": "payment",
        "success_url": "https://iwanttoken.online/dashboard?view=wallet&checkout=success",
        "cancel_url": "https://iwanttoken.online/dashboard?view=wallet&checkout=cancel",
        "payment_method_types[0]": "card",
        "client_reference_id": user_id,
        "customer_email": email,
        "allow_promotion_codes": "true",
        "line_items[0][quantity]": "1",
        "line_items[0][price_data][currency]": currency,
        "line_items[0][price_data][unit_amount]": str(amount_cents),
        "line_items[0][price_data][product_data][name]": f"iwanttoken {plan_name} credit ${credit_amount}",
        "metadata[user_id]": user_id,
        "metadata[credit_amount]": str(credit_amount),
        "metadata[pay_amount]": str(amount),
        "metadata[currency]": currency,
        "metadata[plan]": plan_name,
        "payment_intent_data[metadata][user_id]": user_id,
        "payment_intent_data[metadata][credit_amount]": str(credit_amount),
        "payment_intent_data[metadata][pay_amount]": str(amount),
        "payment_intent_data[metadata][currency]": currency,
        "payment_intent_data[metadata][plan]": plan_name,
    }


def checkout_plan_from_metadata(metadata):
    credit_amount = checkout_decimal(metadata.get("credit_amount"))
    pay_amount = checkout_decimal(metadata.get("pay_amount", credit_amount))
    currency = normalize_checkout_currency(metadata.get("currency", "usd"))
    plan_name = str(metadata.get("plan") or "Custom").strip() or "Custom"
    return {"name": plan_name, "quota": str(credit_amount), "pay_amount": str(pay_amount), "currency": currency}


def create_checkout_session(user, body):
    currency = normalize_checkout_currency(body.get("currency", "usd"))
    package_name = str(body.get("package") or "").strip()
    if package_name:
        package = RECHARGE_PACKAGES.get(package_name)
        if not package:
            raise ValueError("Unknown recharge package")
        amount = package["cny_pay_amount"] if currency == "cny" else package["pay_amount"]
        credit_amount = package["quota"]
        plan_name = package["name"]
    else:
        amount = parse_custom_amount(body.get("amount"))
        if currency == "cny":
            if amount > CUSTOM_RECHARGE_MAX_CNY:
                raise ValueError(f"Maximum custom recharge is ¥{CUSTOM_RECHARGE_MAX_CNY}")
            credit_amount = checkout_decimal(amount / CNY_PER_USD)
        else:
            credit_amount = amount
        plan_name = "Custom"
    if amount == 0:
        return {"url": "https://iwanttoken.online/dashboard?view=wallet&custom=zero", "id": "custom_zero", "amount": "0.00"}
    if currency == "cny":
        return build_domestic_checkout_data(user, amount, credit_amount, plan_name)
    secret_key = os.environ.get("STRIPE_SECRET_KEY", "").strip()
    if not secret_key:
        raise RuntimeError("Custom recharge is not configured")
    data = build_checkout_session_data(user, amount, credit_amount, plan_name, currency=currency)
    req = urllib.request.Request(
        "https://api.stripe.com/v1/checkout/sessions",
        data=urlencode(data).encode("utf-8"),
        headers={"Authorization": "Bearer " + secret_key, "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            session = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        raise RuntimeError("Stripe checkout failed: " + detail[:300])
    if not session.get("url"):
        raise RuntimeError("Stripe did not return a checkout URL")
    return {"url": session["url"], "id": session.get("id"), "amount": str(amount), "currency": currency}


def usage_logs_query(user_id):
    user_id = int(user_id)
    return f"""
    select coalesce(json_agg(row_to_json(t)), '[]'::json) from (
      select to_char(created_at, 'YYYY-MM-DD HH24:MI') as created_at, model,
             (coalesce(input_tokens,0) + coalesce(output_tokens,0) + coalesce(cache_creation_tokens,0) + coalesce(cache_read_tokens,0) + coalesce(image_output_tokens,0)) as tokens,
             coalesce(cache_read_tokens,0) as cache_hit_tokens,
             (coalesce(input_tokens,0) + coalesce(cache_creation_tokens,0)) as cache_miss_tokens,
             (coalesce(output_tokens,0) + coalesce(image_output_tokens,0)) as output_detail_tokens,
             total_cost::text, duration_ms
      from usage_logs where user_id={user_id} order by created_at desc limit 20
    ) t;
    """


def api_keys_query(user_id):
    user_id = int(user_id)
    return f"""
    select coalesce(json_agg(row_to_json(t)), '[]'::json) from (
      select k.id, k.name, k.key, k.status, k.quota::text,
             greatest(coalesce(k.quota_used, 0), coalesce(usage.total_cost, 0))::text as quota_used,
             to_char(k.created_at, 'YYYY-MM-DD HH24:MI') as created_at
      from api_keys k
      left join (
        select api_key_id, sum(total_cost) as total_cost
        from usage_logs
        where user_id={user_id}
        group by api_key_id
      ) usage on usage.api_key_id = k.id
      where k.user_id={user_id} and k.deleted_at is null
      order by k.id desc limit 20
    ) t;
    """


def portal_summary(user):
    user_id = int(user["id"])
    grant_group(user_id)
    referral = referral_summary(user_id)
    keys = psql_json(api_keys_query(user_id))
    logs = psql_json(usage_logs_query(user_id))
    summary = psql_json(f"""
    select row_to_json(t) from (
      select count(*)::int as request_count,
             coalesce(sum(coalesce(input_tokens,0) + coalesce(output_tokens,0) + coalesce(cache_creation_tokens,0) + coalesce(cache_read_tokens,0) + coalesce(image_output_tokens,0)),0)::int as total_tokens,
             coalesce(sum(total_cost),0)::text as total_cost
      from usage_logs where user_id={user_id}
    ) t;
    """)
    payments = psql_json(f"""
    select coalesce(json_agg(row_to_json(t)), '[]'::json) from (
      select to_char(created_at, 'YYYY-MM-DD HH24:MI') as created_at,
             amount::text, pay_amount::text, payment_type, status, payment_trade_no
      from payment_orders where user_id={user_id}
      order by created_at desc limit 10
    ) t;
    """)
    return {"user": user, "keys": keys, "logs": logs, "payments": payments, "summary": summary or {}, "referral": referral}


def portal_admin_monitor(user):
    if (user or {}).get("role") != "admin":
        raise ValueError("admin access required")
    users = psql_json(
        """
        select row_to_json(t) from (
          select count(*)::int as total_users,
                 count(*) filter (where status='active')::int as active_users,
                 count(*) filter (where created_at >= now() - interval '24 hours')::int as new_users_24h
          from users where deleted_at is null
        ) t;
        """
    )
    payments = psql_json(
        """
        select row_to_json(t) from (
          select count(*) filter (where created_at >= now() - interval '24 hours')::int as orders_24h,
                 coalesce(sum(pay_amount) filter (where status='COMPLETED' and created_at >= now() - interval '24 hours'),0)::text as revenue_24h,
                 coalesce(sum(pay_amount) filter (where status='COMPLETED'),0)::text as revenue_total
          from payment_orders
        ) t;
        """
    )
    usage = psql_json(
        """
        select row_to_json(t) from (
          select count(*) filter (where created_at >= now() - interval '24 hours')::int as requests_24h,
                 coalesce(sum(input_tokens + output_tokens + cache_creation_tokens + cache_read_tokens + image_output_tokens)
                   filter (where created_at >= now() - interval '24 hours'),0)::int as tokens_24h,
                 coalesce(sum(total_cost) filter (where created_at >= now() - interval '24 hours'),0)::text as cost_24h,
                 (select count(*)::int from ops_error_logs where created_at >= now() - interval '24 hours') as errors_24h
          from usage_logs
        ) t;
        """
    )
    keys = psql_json("select row_to_json(t) from (select count(*)::int as api_keys from api_keys where deleted_at is null) t;")
    accounts = psql_json(
        """
        select coalesce(json_agg(row_to_json(t)), '[]'::json) from (
          select id, name, platform, type, status, schedulable,
                 left(coalesce(error_message,''), 180) as error_message,
                 to_char(last_used_at, 'YYYY-MM-DD HH24:MI') as last_used_at,
                 to_char(updated_at, 'YYYY-MM-DD HH24:MI') as updated_at
          from accounts
          order by id
          limit 20
        ) t;
        """
    )
    errors = psql_json(
        """
        select coalesce(json_agg(row_to_json(t)), '[]'::json) from (
          select status_code, error_phase, error_owner,
                 left(coalesce(error_message,''), 180) as error_message,
                 left(coalesce(upstream_error_message,''), 180) as upstream_error_message,
                 to_char(created_at, 'YYYY-MM-DD HH24:MI') as created_at
          from ops_error_logs
          order by id desc
          limit 12
        ) t;
        """
    )
    emails = {}
    webhook_success_24h = 0
    try:
        con = sqlite3.connect(DB)
        con.row_factory = sqlite3.Row
        emails = dict(
            con.execute(
                """
                select
                  count(*) filter (where status='sent' and created_at>=?) as sent_24h,
                  count(*) filter (where status='failed' and created_at>=?) as failed_24h
                from email_events
                """,
                (int(time.time()) - 86400, int(time.time()) - 86400),
            ).fetchone()
        )
        webhook_success_24h = con.execute(
            "select count(*) from events where created_at>=?",
            (int(time.time()) - 86400,),
        ).fetchone()[0]
        con.close()
    except Exception:
        emails = {"sent_24h": 0, "failed_24h": 0}
        webhook_success_24h = 0
    upstream_total = len(accounts or [])
    upstream_ready = len([a for a in (accounts or []) if a.get("status") == "active" and a.get("schedulable")])
    daily_checks = {
        "stripe_webhook_success_24h": int(webhook_success_24h or 0),
        "api_errors_24h": int((usage or {}).get("errors_24h") or 0),
        "resend_failures_24h": int((emails or {}).get("failed_24h") or 0),
        "resend_sent_24h": int((emails or {}).get("sent_24h") or 0),
        "upstream_ready": int(upstream_ready),
        "upstream_total": int(upstream_total),
        "upstream_ok": bool(upstream_total and upstream_ready == upstream_total),
    }
    return {
        "users": users or {},
        "payments": payments or {},
        "usage": usage or {},
        "keys": keys or {},
        "accounts": accounts or [],
        "errors": errors or [],
        "agent_invites": agent_invite_summary(),
        "emails": emails,
        "daily_checks": daily_checks,
        "status": {
            "sub2api": "online",
            "stripe_fulfillment": "online",
            "upstream_accounts": accounts or [],
            "recent_errors": errors or [],
        },
    }


def find_user_for_agent_binding(owner_user_id=None, owner_email=""):
    if owner_user_id not in (None, ""):
        row = psql_json(
            f"""
            select row_to_json(t) from (
              select id::int, email
              from users
              where id={int(owner_user_id)} and deleted_at is null
              limit 1
            ) t;
            """
        )
        if row:
            return int(row["id"]), row.get("email") or owner_email or ""
        raise ValueError("Owner user ID was not found")
    email = (owner_email or "").strip().lower()
    if not email or "@" not in email:
        raise ValueError("Owner email or user ID is required")
    row = psql_json(
        f"""
        select row_to_json(t) from (
          select id::int, email
          from users
          where lower(email)=lower('{q(email)}') and deleted_at is null
          limit 1
        ) t;
        """
    )
    if not row:
        raise ValueError("Owner email was not found")
    return int(row["id"]), row.get("email") or email


def portal_admin_bind_agent_invite(user, body):
    if (user or {}).get("role") != "admin":
        raise ValueError("admin access required")
    owner_id, owner_email = find_user_for_agent_binding(body.get("owner_user_id"), body.get("owner_email"))
    return bind_agent_invite_code(body.get("code"), owner_user_id=owner_id, owner_email=owner_email)


def create_key(user, body):
    user_id = int(user["id"])
    if not check_rate_limit("create_api_key", str(user_id), 10, 3600):
        raise ValueError("Too many API keys created. Please wait before creating another key.")
    grant_group(user_id)
    name = (body.get("name") or "default").strip()[:80] or "default"
    key = "sk-" + secrets.token_urlsafe(30).replace("_", "").replace("-", "")[:42]
    key_id = psql(f"""
    insert into api_keys (user_id, key, name, group_id, status, quota, quota_used, created_at, updated_at)
    values ({user_id}, '{key}', '{q(name)}', {GROUP_ID}, 'active', 0, 0, now(), now())
    returning id;
    """, True)
    return {"id": key_id.strip().splitlines()[0], "key": key, "name": name}


class Handler(BaseHTTPRequestHandler):
    def read_json(self):
        raw = self.rfile.read(int(self.headers.get("content-length", "0") or "0"))
        return json.loads(raw.decode("utf-8") or "{}") if raw else {}

    def send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_outreach_error(self, error):
        if isinstance(error, PermissionError):
            status = 403
            message = "admin access required"
        elif isinstance(error, (TrialError, ValueError)):
            status = 400
            message = str(error)
        else:
            status = 500
            message = "request could not be completed"
        self.send_json(status, {"code": status, "message": message})

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query, keep_blank_values=False)
        if path == "/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
            return
        if path == "/portal/summary":
            try:
                user = verify_user_token(self.headers.get("authorization", ""))
                self.send_json(200, {"code": 0, "message": "success", "data": portal_summary(user)})
            except Exception as e:
                self.send_json(401, {"code": 401, "message": str(e)})
            return
        if path == "/portal/admin/monitor":
            try:
                user = verify_user_token(self.headers.get("authorization", ""))
                self.send_json(200, {"code": 0, "message": "success", "data": portal_admin_monitor(user)})
            except Exception as e:
                self.send_json(401, {"code": 401, "message": str(e)})
            return
        outreach_get = {
            "/portal/admin/outreach/dashboard": OUTREACH_API.admin_dashboard,
            "/portal/admin/outreach/leads": OUTREACH_API.admin_list_leads,
            "/portal/admin/outreach/messages": OUTREACH_API.admin_list_messages,
            "/portal/admin/outreach/replies": OUTREACH_API.admin_list_replies,
            "/portal/admin/outreach/trials": OUTREACH_API.admin_list_trials,
            "/portal/admin/outreach/analytics": OUTREACH_API.admin_analytics,
            "/portal/admin/outreach/suppressions": OUTREACH_API.admin_list_suppressions,
        }
        if path in outreach_get:
            try:
                user = verify_user_token(self.headers.get("authorization", ""))
            except Exception:
                self.send_json(401, {"code": 401, "message": "authentication required"})
                return
            try:
                data = outreach_get[path](user, query)
                self.send_json(200, {"code": 0, "message": "success", "data": data})
            except Exception as error:
                self.send_outreach_error(error)
            return
        if path in {
            "/portal/admin/outreach/lead",
            "/portal/admin/outreach/thread",
        }:
            try:
                user = verify_user_token(self.headers.get("authorization", ""))
            except Exception:
                self.send_json(401, {"code": 401, "message": "authentication required"})
                return
            try:
                lead_id = int((query.get("lead_id") or query.get("id") or ["0"])[0])
                if not lead_id:
                    raise ValueError("lead_id is required")
                if path.endswith("/lead"):
                    data = OUTREACH_API.admin_lead_detail(user, lead_id)
                else:
                    data = OUTREACH_API.admin_thread(user, lead_id)
                self.send_json(200, {"code": 0, "message": "success", "data": data})
            except Exception as error:
                self.send_outreach_error(error)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/portal/b2b-trial/inspect":
            try:
                data = OUTREACH_API.inspect_trial(self.read_json())
                self.send_json(200, {"code": 0, "message": "success", "data": data})
            except Exception as error:
                self.send_outreach_error(error)
            return
        if path == "/portal/b2b-trial/redeem":
            try:
                user = verify_user_token(self.headers.get("authorization", ""))
            except Exception:
                self.send_json(401, {"code": 401, "message": "authentication required"})
                return
            try:
                data = OUTREACH_API.redeem_trial(user, self.read_json())
                self.send_json(200, {"code": 0, "message": "success", "data": data})
            except Exception as error:
                self.send_outreach_error(error)
            return
        if path == "/portal/login":
            self.send_json(200, portal_login(self.read_json()))
            return
        if path == "/portal/register":
            self.send_json(200, portal_register(self.read_json()))
            return
        if path == "/portal/password-reset/request":
            self.send_json(200, portal_password_reset_request(self.read_json()))
            return
        if path == "/portal/password-reset/confirm":
            self.send_json(200, portal_password_reset_confirm(self.read_json()))
            return
        if path == "/portal/ensure-account":
            try:
                user = verify_user_token(self.headers.get("authorization", ""))
                grant_group(user["id"])
                self.send_json(200, {"code": 0, "message": "account ready", "data": {"user_id": user["id"], "email": user.get("email"), "group_id": GROUP_ID}})
            except Exception as e:
                self.send_json(401, {"code": 401, "message": str(e)})
            return
        if path == "/portal/keys":
            try:
                user = verify_user_token(self.headers.get("authorization", ""))
                self.send_json(200, {"code": 0, "message": "success", "data": create_key(user, self.read_json())})
            except Exception as e:
                self.send_json(400, {"code": 400, "message": str(e)})
            return
        if path == "/portal/create-checkout-session":
            try:
                user = verify_user_token(self.headers.get("authorization", ""))
                self.send_json(200, {"code": 0, "message": "success", "data": create_checkout_session(user, self.read_json())})
            except Exception as e:
                self.send_json(400, {"code": 400, "message": str(e)})
            return
        if path == "/portal/admin/agent-invite/bind":
            try:
                user = verify_user_token(self.headers.get("authorization", ""))
                self.send_json(200, {"code": 0, "message": "success", "data": portal_admin_bind_agent_invite(user, self.read_json())})
            except Exception as e:
                self.send_json(400, {"code": 400, "message": str(e)})
            return
        outreach_post = {
            "/portal/admin/outreach/pause": OUTREACH_API.admin_pause,
            "/portal/admin/outreach/resume": OUTREACH_API.admin_resume,
            "/portal/admin/outreach/suppress": OUTREACH_API.admin_suppress,
            "/portal/admin/outreach/revoke-trial": OUTREACH_API.admin_revoke_trial,
            "/portal/admin/outreach/resend-trial": OUTREACH_API.admin_resend_trial,
            "/portal/admin/outreach/complaint": OUTREACH_API.admin_record_complaint,
        }
        if path in outreach_post:
            try:
                user = verify_user_token(self.headers.get("authorization", ""))
            except Exception:
                self.send_json(401, {"code": 401, "message": "authentication required"})
                return
            try:
                handler = outreach_post[path]
                data = handler(user) if path.endswith(("/pause", "/resume")) else handler(
                    user,
                    self.read_json(),
                )
                self.send_json(200, {"code": 0, "message": "success", "data": data})
            except Exception as error:
                self.send_outreach_error(error)
            return
        if path != "/stripe/webhook":
            self.send_response(404)
            self.end_headers()
            return
        raw = self.rfile.read(int(self.headers.get("content-length", "0")))
        ok, reason = verify_stripe(raw, self.headers.get("stripe-signature", ""))
        if not ok:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(reason.encode())
            return
        event = json.loads(raw.decode("utf-8"))
        event_id = event.get("id")
        if not event_id or seen(event_id):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"duplicate")
            return
        if event.get("type") == "checkout.session.completed":
            obj = event.get("data", {}).get("object", {})
            plan = PLANS.get(obj.get("payment_link"))
            if plan:
                email = (obj.get("customer_details") or {}).get("email") or obj.get("customer_email")
                ref = str(obj.get("client_reference_id") or "").strip()
                if ref.isdigit():
                    recharge_existing_user(int(ref), plan, obj.get("id"))
                else:
                    recharge_user(email, plan, obj.get("id"))
            else:
                metadata = obj.get("metadata") or {}
                if metadata.get("credit_amount") and str(obj.get("payment_status") or "").lower() in {"paid", "no_payment_required"}:
                    user_id = str(metadata.get("user_id") or obj.get("client_reference_id") or "").strip()
                    if user_id.isdigit():
                        recharge_existing_user(int(user_id), checkout_plan_from_metadata(metadata), obj.get("id"))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")


if __name__ == "__main__":
    init_db()
    HTTPServer(("127.0.0.1", 8787), Handler).serve_forever()

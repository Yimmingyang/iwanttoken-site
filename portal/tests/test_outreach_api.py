from __future__ import annotations

import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from outreach_trial import OutreachTrialService


class FakeCreditor:
    def __call__(self, user_id, email, trade_no, amount):
        return {"credited": True, "user_id": int(user_id)}


@pytest.fixture
def api(store):
    from outreach_api import OutreachAPI

    lead_id = store.insert_lead(
        company_name="Northstar Automation",
        domain="northstar.example",
        contact_email="buyer@northstar.example",
        score=88,
        status="qualified",
        evidence_json=json.dumps(["https://northstar.example/services"]),
    )
    trial = OutreachTrialService(
        store=store,
        secret="api-test-secret",
        credit_trial=FakeCreditor(),
    )
    issued_at = int(time.time())
    raw_code = trial.issue(
        lead_id,
        "buyer@northstar.example",
        now=issued_at,
    )

    def query_json(sql):
        if "from users u" not in sql:
            return []
        return [
            {
                "user_id": 42,
                "registered_at": "2026-07-20T10:00:00Z",
                "api_key_count": 2,
                "first_api_call_at": "2026-07-21T10:00:00Z",
                "request_count": 7,
                "total_tokens": 12345,
                "total_usage_cost": "1.25",
                "paid_recharge_total": "20.00",
            }
        ]

    instance = OutreachAPI(store=store, trial_service=trial, query_json=query_json)
    instance.raw_code = raw_code
    instance.lead_id = lead_id
    instance.issued_at = issued_at
    return instance


def test_public_inspect_masks_email_and_atomically_records_visit(api):
    result = api.inspect_trial({"code": api.raw_code}, now=api.issued_at + 1)

    assert result == {
        "company_name": "Northstar Automation",
        "email": "b***r@northstar.example",
        "amount": "5.00000000",
        "currency": "USD",
        "expires_at": api.issued_at + 1209600,
    }
    row = api.store.dump_trial_row(api.lead_id)
    assert row["visited_at"] == api.issued_at + 1
    assert row["visit_count"] == 1

    api.inspect_trial({"code": api.raw_code}, now=api.issued_at + 2)
    row = api.store.dump_trial_row(api.lead_id)
    assert row["visited_at"] == api.issued_at + 1
    assert row["visit_count"] == 2


def test_redeem_uses_authenticated_profile(api):
    result = api.redeem_trial(
        {"id": 42, "email": "buyer@northstar.example", "role": "user"},
        {"code": api.raw_code},
        now=api.issued_at + 2,
    )

    assert result["user_id"] == 42
    assert result["amount"] == "5.00000000"


@pytest.mark.parametrize(
    "method,args",
    [
        ("admin_dashboard", ({},)),
        ("admin_list_leads", ({},)),
        ("admin_lead_detail", (1,)),
        ("admin_list_messages", ({},)),
        ("admin_list_replies", ({},)),
        ("admin_list_trials", ({},)),
        ("admin_analytics", ({},)),
        ("admin_list_suppressions", ({},)),
        ("admin_thread", (1,)),
        ("admin_pause", ()),
        ("admin_resume", ()),
        ("admin_suppress", ({"email": "x@example.com"},)),
        ("admin_revoke_trial", ({"lead_id": 1},)),
        ("admin_resend_trial", ({"lead_id": 1},)),
        ("admin_record_complaint", ({"email": "x@example.com"},)),
    ],
)
def test_every_admin_function_rejects_non_admin(api, method, args):
    with pytest.raises(PermissionError, match="admin access required"):
        getattr(api, method)({"id": 4, "role": "user"}, *args)


def test_admin_results_do_not_expose_trial_ciphertext_or_tokens(api):
    admin = {"id": 1, "role": "admin"}
    api.store.queue_message(
        lead_id=api.lead_id,
        kind="trial_link",
        subject="Trial",
        body_text=f"https://iwanttoken.online/b2b/trial?code={api.raw_code}",
        scheduled_at=api.issued_at,
    )
    leads = api.admin_list_leads(admin, {})
    detail = api.admin_lead_detail(admin, api.lead_id)
    trials = api.admin_list_trials(admin, {})
    messages = api.admin_list_messages(admin, {})
    serialized = json.dumps(
        {
            "leads": leads,
            "detail": detail,
            "trials": trials,
            "messages": messages,
        },
        sort_keys=True,
    )

    assert api.raw_code not in serialized
    assert "code_hash" not in serialized
    assert "code_ciphertext" not in serialized
    assert "access_token" not in serialized
    assert "refresh_token" not in serialized


def test_admin_detail_and_dashboard_include_sub2api_usage(api):
    admin = {"id": 1, "role": "admin"}
    api.redeem_trial(
        {"id": 42, "email": "buyer@northstar.example", "role": "user"},
        {"code": api.raw_code},
        now=api.issued_at + 2,
    )

    detail = api.admin_lead_detail(admin, api.lead_id)
    dashboard = api.admin_dashboard(admin, {})

    assert detail["customer"]["api_key_count"] == 2
    assert detail["customer"]["total_tokens"] == 12345
    assert detail["customer"]["paid_recharge_total"] == "20.00"
    assert dashboard["customers"][0]["user_id"] == 42


def test_pause_resume_suppress_revoke_resend_and_complaint(api):
    admin = {"id": 1, "role": "admin"}

    assert api.admin_pause(admin)["paused"] is True
    assert api.admin_resume(admin)["paused"] is False
    suppression = api.admin_suppress(
        admin,
        {"email": "buyer@northstar.example", "reason": "requested"},
    )
    assert suppression["suppressed"] is True
    assert api.admin_list_suppressions(admin, {})[0]["email"] == (
        "buyer@northstar.example"
    )
    resend = api.admin_resend_trial(admin, {"lead_id": api.lead_id})
    assert resend == {"queued": True, "lead_id": api.lead_id}
    assert api.raw_code not in json.dumps(resend)
    with api.store._connect() as con:
        con.execute(
            "update outreach_messages set status='sent' where lead_id=?",
            (api.lead_id,),
        )
    api.admin_resend_trial(admin, {"lead_id": api.lead_id})
    assert api.admin_list_messages(admin, {})[0]["status"] == "queued"
    assert api.admin_record_complaint(
        admin,
        {"lead_id": api.lead_id, "email": "buyer@northstar.example"},
    )["recorded"] is True
    assert api.admin_revoke_trial(admin, {"lead_id": api.lead_id})["revoked"] is True


def test_admin_thread_and_lists_are_paginated(api):
    admin = {"id": 1, "role": "admin"}
    api.store.queue_message(
        lead_id=api.lead_id,
        kind="initial",
        subject="Hello",
        body_text="Body",
        scheduled_at=1000,
    )
    api.store.record_reply(
        lead_id=api.lead_id,
        graph_message_id="graph-1",
        sender_email="buyer@northstar.example",
        classification="positive",
        received_at=1001,
    )

    assert len(api.admin_list_messages(admin, {"limit": ["10"]})) == 1
    assert len(api.admin_list_replies(admin, {"limit": ["10"]})) == 1
    thread = api.admin_thread(admin, api.lead_id)
    assert len(thread["messages"]) == 1
    assert len(thread["replies"]) == 1
    assert api.admin_analytics(admin, {})["leads_total"] == 1


def test_visit_update_is_safe_under_concurrent_sqlite_writers(api):
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(
            pool.map(
                lambda step: api.inspect_trial(
                    {"code": api.raw_code},
                    now=api.issued_at + step,
                ),
                range(1, 6),
            )
        )

    assert len(results) == 5
    with sqlite3.connect(api.store.db_path) as con:
        row = con.execute(
            "select visit_count from b2b_trial_codes where lead_id=?",
            (api.lead_id,),
        ).fetchone()
    assert row[0] == 5


def test_fulfill_declares_every_route_and_uses_parse_qs():
    source = (Path(__file__).parents[1] / "fulfill.py").read_text(encoding="utf-8")
    routes = {
        "/portal/b2b-trial/inspect",
        "/portal/b2b-trial/redeem",
        "/portal/admin/outreach/dashboard",
        "/portal/admin/outreach/leads",
        "/portal/admin/outreach/lead",
        "/portal/admin/outreach/messages",
        "/portal/admin/outreach/replies",
        "/portal/admin/outreach/trials",
        "/portal/admin/outreach/analytics",
        "/portal/admin/outreach/suppressions",
        "/portal/admin/outreach/thread",
        "/portal/admin/outreach/pause",
        "/portal/admin/outreach/resume",
        "/portal/admin/outreach/suppress",
        "/portal/admin/outreach/revoke-trial",
        "/portal/admin/outreach/resend-trial",
        "/portal/admin/outreach/complaint",
    }

    assert all(route in source for route in routes)
    assert "parse_qs(parsed.query" in source


def test_registration_keeps_referral_and_sets_trial_pending(monkeypatch):
    import fulfill

    calls = {"referral": [], "inspect": [], "redeem": []}

    class Trial:
        def inspect(self, code, email=""):
            calls["inspect"].append((code, email))
            return {"email": email}

    class API:
        def redeem_trial(self, user, body):
            calls["redeem"].append((user, body))
            raise RuntimeError("credit unavailable")

    monkeypatch.setattr(fulfill, "OUTREACH_TRIAL", Trial())
    monkeypatch.setattr(fulfill, "OUTREACH_API", API())
    monkeypatch.setattr(
        fulfill,
        "validate_invite_code",
        lambda code: {"valid": True, "code": code},
    )
    monkeypatch.setattr(
        fulfill,
        "sub2api_post",
        lambda path, body: {
            "code": 0,
            "data": {"user": {"id": 42, "email": body["email"]}},
        },
    )
    monkeypatch.setattr(fulfill, "psql", lambda *args, **kwargs: "")
    monkeypatch.setattr(fulfill, "grant_group", lambda user_id: None)
    monkeypatch.setattr(
        fulfill,
        "bind_referral_on_register",
        lambda user_id, code: calls["referral"].append((user_id, code))
        or {"bound": bool(code)},
    )

    result = fulfill.portal_register(
        {
            "username": "buyer",
            "email": "buyer@example.com",
            "password": "long-password",
            "invite_code": "IWT-ABC123",
            "b2b_trial_code": "trial-code",
        }
    )

    assert result["code"] == 0
    assert result["data"]["trial_pending"] is True
    assert calls["inspect"] == [("trial-code", "buyer@example.com")]
    assert calls["referral"] == [(42, "IWT-ABC123")]


def test_registration_without_b2b_code_never_touches_trial(monkeypatch):
    import fulfill

    class NeverTrial:
        def inspect(self, *args, **kwargs):
            raise AssertionError("ordinary registration touched B2B trial")

    monkeypatch.setattr(fulfill, "OUTREACH_TRIAL", NeverTrial())
    monkeypatch.setattr(
        fulfill,
        "validate_invite_code",
        lambda code: {"valid": True, "code": code},
    )
    monkeypatch.setattr(
        fulfill,
        "sub2api_post",
        lambda path, body: {
            "code": 0,
            "data": {"user": {"id": 7, "email": body["email"]}},
        },
    )
    monkeypatch.setattr(fulfill, "psql", lambda *args, **kwargs: "")
    monkeypatch.setattr(fulfill, "grant_group", lambda user_id: None)
    monkeypatch.setattr(
        fulfill,
        "bind_referral_on_register",
        lambda user_id, code: {"bound": True, "code": code},
    )

    result = fulfill.portal_register(
        {
            "username": "ordinary",
            "email": "ordinary@example.com",
            "password": "long-password",
            "invite_code": "IWT-KEEP",
        }
    )

    assert result["code"] == 0
    assert result["data"]["referral"]["code"] == "IWT-KEEP"
    assert "trial_pending" not in result["data"]

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from outreach_store import OutreachStore


OUTREACH_TABLES = {
    "outreach_leads",
    "outreach_messages",
    "outreach_replies",
    "outreach_suppressions",
    "b2b_trial_codes",
    "outreach_settings",
    "outreach_runs",
}


def test_init_creates_all_outreach_tables(store):
    assert OUTREACH_TABLES <= store.table_names()


def test_schema_enforces_lead_and_trial_uniqueness_and_score(workspace_db_path, store):
    lead_id = store.insert_lead(company_name="Acme AI", domain="acme.ai")

    with pytest.raises(sqlite3.IntegrityError):
        store.insert_lead(company_name="Acme Again", domain="acme.ai")
    with pytest.raises(sqlite3.IntegrityError):
        store.insert_lead(company_name="Bad Score", domain="bad.example", score=101)

    with closing(sqlite3.connect(workspace_db_path)) as con, con:
        con.execute(
            """
            insert into b2b_trial_codes
              (lead_id, email, code_hash, code_ciphertext, expires_at, created_at)
            values (?, ?, ?, ?, ?, ?)
            """,
            (lead_id, "Sales@Acme.ai", "hash-1", "cipher-1", 200, 100),
        )
        with pytest.raises(sqlite3.IntegrityError):
            con.execute(
                """
                insert into b2b_trial_codes
                  (lead_id, email, code_hash, code_ciphertext, expires_at, created_at)
                values (?, ?, ?, ?, ?, ?)
                """,
                (lead_id, "other@acme.ai", "hash-2", "cipher-2", 200, 100),
            )

    second_id = store.insert_lead(company_name="Beta AI", domain="beta.ai")
    with closing(sqlite3.connect(workspace_db_path)) as con, con:
        with pytest.raises(sqlite3.IntegrityError):
            con.execute(
                """
                insert into b2b_trial_codes
                  (lead_id, email, code_hash, code_ciphertext, expires_at, created_at)
                values (?, ?, ?, ?, ?, ?)
                """,
                (second_id, "sales@acme.ai", "hash-3", "cipher-3", 200, 100),
            )
        con.execute(
            """
            insert into b2b_trial_codes
              (lead_id, email, code_hash, code_ciphertext, expires_at,
               redeemed_user_id, created_at)
            values (?, ?, ?, ?, ?, ?, ?)
            """,
            (second_id, "sales@beta.ai", "hash-4", "cipher-4", 200, 42, 100),
        )

    third_id = store.insert_lead(company_name="Gamma AI", domain="gamma.ai")
    with closing(sqlite3.connect(workspace_db_path)) as con, con:
        with pytest.raises(sqlite3.IntegrityError):
            con.execute(
                """
                insert into b2b_trial_codes
                  (lead_id, email, code_hash, code_ciphertext, expires_at,
                   redeemed_user_id, created_at)
                values (?, ?, ?, ?, ?, ?, ?)
                """,
                (third_id, "sales@gamma.ai", "hash-5", "cipher-5", 200, 42, 100),
            )


def test_lead_status_transition_is_compare_and_swap(store):
    lead_id = store.insert_lead(company_name="Acme AI", domain="acme.ai")

    assert store.transition_lead(lead_id, "discovered", "qualified")
    assert not store.transition_lead(lead_id, "discovered", "queued")
    assert store.get_lead(lead_id)["status"] == "qualified"


def test_upsert_discovered_lead_reuses_domain_and_updates_discovery_fields(store):
    lead_id = store.upsert_discovered_lead(
        company_name="Acme",
        domain="ACME.AI",
        website_url="https://acme.ai",
        country="US",
        score=75,
        evidence_json='["first"]',
    )
    same_id = store.upsert_discovered_lead(
        company_name="Acme AI",
        domain="acme.ai",
        country="Canada",
        score=82,
        partner_candidate=True,
        evidence_json='["updated"]',
    )

    assert same_id == lead_id
    lead = store.get_lead(lead_id)
    assert lead is not None
    assert lead["company_name"] == "Acme AI"
    assert lead["domain"] == "acme.ai"
    assert lead["country"] == "Canada"
    assert lead["score"] == 82
    assert lead["partner_candidate"] == 1
    assert lead["evidence_json"] == '["updated"]'


def test_list_leads_supports_filters_limit_and_offset(store):
    store.insert_lead(
        company_name="Acme AI",
        domain="acme.ai",
        country="US",
        segment="agency",
        score=90,
        status="qualified",
    )
    store.insert_lead(
        company_name="Beta Dev",
        domain="beta.dev",
        country="US",
        segment="studio",
        score=70,
    )
    store.insert_lead(
        company_name="Gamma",
        domain="gamma.ca",
        country="Canada",
        segment="agency",
        score=80,
        status="qualified",
    )

    rows = store.list_leads(
        {"country": "US", "status": "qualified", "min_score": 80},
        limit=1,
        offset=0,
    )
    assert [row["domain"] for row in rows] == ["acme.ai"]
    assert len(store.list_leads({"segment": "agency"}, limit=1, offset=1)) == 1


def test_message_queue_claims_due_rows_once_and_marks_sent(store):
    lead_a = store.insert_lead(company_name="Acme", domain="acme.ai")
    lead_b = store.insert_lead(company_name="Beta", domain="beta.ai")
    due_id = store.queue_message(
        lead_id=lead_a,
        kind="initial",
        subject="Hello",
        body_text="Body",
        scheduled_at=100,
    )
    store.queue_message(
        lead_id=lead_b,
        kind="initial",
        subject="Later",
        body_text="Body",
        scheduled_at=300,
    )

    claimed = store.claim_due_messages(now=200, limit=10)
    assert [row["id"] for row in claimed] == [due_id]
    assert claimed[0]["status"] == "sending"
    assert store.claim_due_messages(now=200, limit=10) == []
    assert store.mark_message_sent(
        due_id,
        graph_message_id="graph-1",
        conversation_id="thread-1",
        sent_at=210,
    )

    row = store.get_message(due_id)
    assert row["status"] == "sent"
    assert row["sent_at"] == 210
    assert row["graph_message_id"] == "graph-1"


def test_queue_message_is_unique_per_lead_and_kind(store):
    lead_id = store.insert_lead(company_name="Acme", domain="acme.ai")
    store.queue_message(
        lead_id=lead_id,
        kind="initial",
        subject="Hello",
        body_text="Body",
        scheduled_at=100,
    )

    with pytest.raises(sqlite3.IntegrityError):
        store.queue_message(
            lead_id=lead_id,
            kind="initial",
            subject="Duplicate",
            body_text="Body",
            scheduled_at=101,
        )


def test_record_reply_is_idempotent_by_graph_message_id(store):
    lead_id = store.insert_lead(company_name="Acme", domain="acme.ai")
    reply_id = store.record_reply(
        lead_id=lead_id,
        graph_message_id="reply-1",
        sender_email="buyer@acme.ai",
        classification="positive",
        received_at=500,
    )

    assert reply_id > 0
    with pytest.raises(sqlite3.IntegrityError):
        store.record_reply(
            lead_id=lead_id,
            graph_message_id="reply-1",
            sender_email="buyer@acme.ai",
            classification="positive",
            received_at=501,
        )


def test_suppressions_match_normalized_email_or_domain(store):
    store.add_suppression(
        email=" NoThanks@Acme.AI ",
        domain="",
        reason="unsubscribe",
        source="reply",
    )
    store.add_suppression(
        email="",
        domain="Blocked.Example ",
        reason="manual",
        source="admin",
    )

    assert store.is_suppressed("nothanks@acme.ai", "acme.ai")
    assert store.is_suppressed("anyone@blocked.example", "blocked.example")
    assert not store.is_suppressed("hello@acme.ai", "acme.ai")


def test_settings_round_trip_and_default(store):
    assert store.get_setting("sending_paused", default="missing") == "missing"
    store.set_setting("sending_paused", "1")
    assert store.get_setting("sending_paused") == "1"
    store.set_setting("sending_paused", "0")
    assert store.get_setting("sending_paused") == "0"


def test_dashboard_metrics_reports_pipeline_totals(store):
    qualified = store.insert_lead(
        company_name="Acme",
        domain="acme.ai",
        status="qualified",
    )
    store.insert_lead(company_name="Beta", domain="beta.ai")
    store.queue_message(
        lead_id=qualified,
        kind="initial",
        subject="Hello",
        body_text="Body",
        scheduled_at=100,
    )
    message = store.claim_due_messages(now=100, limit=1)[0]
    store.mark_message_sent(message["id"], sent_at=110)
    store.record_reply(
        lead_id=qualified,
        graph_message_id="reply-1",
        sender_email="buyer@acme.ai",
        classification="positive",
        received_at=120,
    )

    metrics = store.dashboard_metrics()
    assert metrics["leads_total"] == 2
    assert metrics["leads_by_status"]["qualified"] == 1
    assert metrics["messages_by_status"]["sent"] == 1
    assert metrics["replies_total"] == 1
    assert metrics["positive_replies"] == 1

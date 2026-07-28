from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from outreach_mailer import (
    ComplianceError,
    MailerConfig,
    OutreachMailer,
    next_send_slot,
)


UTC = timezone.utc


class FakeGraph:
    def __init__(self, store=None):
        self.store = store
        self.created = []
        self.sent = []
        self.lookups = []
        self.messages = {}

    def create_draft(self, to_email, subject, text_body, html_body="", headers=None):
        graph_id = f"draft-{len(self.created) + 1}"
        self.created.append(
            {
                "to_email": to_email,
                "subject": subject,
                "text_body": text_body,
                "headers": headers,
            }
        )
        self.messages[graph_id] = {
            "id": graph_id,
            "conversationId": "conversation-1",
            "isDraft": True,
        }
        return self.messages[graph_id]

    def get_message(self, message_id):
        self.lookups.append(message_id)
        return self.messages[message_id]

    def send_draft(self, message_id):
        if self.store is not None:
            rows = self.store.list_messages({"graph_message_id": message_id})
            assert rows and rows[0]["status"] == "sending"
        self.sent.append(message_id)
        self.messages[message_id]["isDraft"] = False


def ts(value: str) -> int:
    return int(datetime.fromisoformat(value).replace(tzinfo=UTC).timestamp())


def config(**overrides):
    values = {
        "legal_business_name": "IWantToken Technology",
        "physical_postal_address": "100 Market Street, San Francisco, CA 94105",
        "daily_limit": 10,
        "send_mode": "dry_run",
        "holidays": frozenset(),
    }
    values.update(overrides)
    return MailerConfig(**values)


def add_lead(store, *, number=1, country="US", score=80, consent_basis=""):
    return store.insert_lead(
        company_name=f"Acme {number}",
        domain=f"acme{number}.example",
        country=country,
        contact_name="Avery",
        contact_email=f"avery{number}@acme{number}.example",
        contact_source_url=f"https://acme{number}.example/contact",
        consent_basis=consent_basis,
        fit_reason="AI automation for client support",
        score=score,
        status="qualified",
    )


def test_default_mode_is_dry_run_and_does_not_call_graph(store):
    lead_id = add_lead(store)
    mailer = OutreachMailer(store, FakeGraph(), config())
    message_id = mailer.queue_initial(lead_id, now=ts("2026-07-28T14:00:00"))

    result = mailer.process_due(now=ts("2026-07-28T14:00:00"))

    assert result == {"dry_run": 1, "sent": 0, "blocked": 0, "failed": 0}
    assert store.get_message(message_id)["status"] == "dry_run"


def test_initial_queue_requires_score_and_compliance_approval(store):
    low_score = add_lead(store, score=74)
    suppressed = add_lead(store, number=2)
    store.add_suppression(
        "avery2@acme2.example", "", "unsubscribe", "reply"
    )
    mailer = OutreachMailer(store, None, config())

    with pytest.raises(ComplianceError, match="score_below_75"):
        mailer.queue_initial(low_score, now=ts("2026-07-28T14:00:00"))
    with pytest.raises(ComplianceError, match="suppressed"):
        mailer.queue_initial(suppressed, now=ts("2026-07-28T14:00:00"))


def test_us_message_hard_stops_without_complete_legal_footer(store):
    lead_id = add_lead(store)

    with pytest.raises(ComplianceError, match="legal_business_name"):
        OutreachMailer(
            store,
            None,
            config(legal_business_name=""),
        ).queue_initial(lead_id, now=ts("2026-07-28T14:00:00"))
    with pytest.raises(ComplianceError, match="physical_postal_address"):
        OutreachMailer(
            store,
            None,
            config(physical_postal_address=""),
        ).queue_initial(lead_id, now=ts("2026-07-28T14:00:00"))

    mailer = OutreachMailer(store, None, config())
    message_id = mailer.queue_initial(
        lead_id, now=ts("2026-07-28T14:00:00")
    )
    message = store.get_message(message_id)
    assert "This is a business solicitation from IWantToken Technology." in message["body_text"]
    assert "100 Market Street, San Francisco, CA 94105" in message["body_text"]
    assert 'reply "unsubscribe"' in message["body_text"]


def test_canada_requires_valid_recorded_consent_basis(store):
    missing = add_lead(store, country="CA")
    valid = add_lead(
        store,
        number=2,
        country="Canada",
        consent_basis="conspicuous_publication",
    )
    mailer = OutreachMailer(store, None, config())

    with pytest.raises(ComplianceError, match="canada_consent_basis"):
        mailer.queue_initial(missing, now=ts("2026-07-28T14:00:00"))
    assert mailer.queue_initial(valid, now=ts("2026-07-28T14:00:00")) > 0


def test_initial_subject_and_body_use_approved_copy_without_superlatives(store):
    lead_id = add_lead(store)
    message_id = OutreachMailer(store, None, config()).queue_initial(
        lead_id, now=ts("2026-07-28T14:00:00")
    )
    message = store.get_message(message_id)

    assert message["subject"] == "A DeepSeek option for Acme 1's client builds"
    assert "We are a China-based API provider" in message["body_text"]
    assert "highly competitive pricing" in message["body_text"]
    assert 'Reply with "test"' in message["body_text"]
    assert "smartest" not in message["body_text"].lower()
    assert "lowest price" not in message["body_text"].lower()


def test_initial_daily_limit_is_configurable_and_uses_recipient_local_day(store):
    mailer = OutreachMailer(store, None, config(daily_limit=2))
    now = ts("2026-07-28T14:00:00")
    for number in (1, 2):
        mailer.queue_initial(add_lead(store, number=number), now=now)

    with pytest.raises(ComplianceError, match="daily_limit"):
        mailer.queue_initial(add_lead(store, number=3), now=now)


def test_only_one_active_contact_per_domain(store):
    lead_id = add_lead(store)
    store.queue_message(
        lead_id=lead_id,
        kind="manual_note",
        subject="Existing",
        body_text="Existing",
        scheduled_at=ts("2026-07-28T14:00:00"),
    )

    with pytest.raises(ComplianceError, match="active_contact"):
        OutreachMailer(store, None, config()).queue_initial(
            lead_id, now=ts("2026-07-28T14:00:00")
        )


@pytest.mark.parametrize(
    ("after", "expected_local"),
    [
        ("2026-07-27T14:00:00", "2026-07-28T09:30:00-04:00"),
        ("2026-07-28T21:00:00", "2026-07-29T09:30:00-04:00"),
        ("2026-07-30T21:00:00", "2026-08-04T09:30:00-04:00"),
    ],
)
def test_schedule_is_tuesday_to_thursday_in_recipient_window(
    after, expected_local
):
    scheduled = next_send_slot(
        datetime.fromisoformat(after).replace(tzinfo=UTC),
        "America/New_York",
        sequence=0,
        holidays=frozenset(),
    )
    local = scheduled.astimezone(ZoneInfo("America/New_York"))
    assert local.isoformat() == expected_local
    assert local.weekday() in {1, 2, 3}
    assert (local.hour, local.minute) >= (9, 30)
    assert (local.hour, local.minute) <= (15, 30)


def test_schedule_spreads_later_messages_by_17_to_43_minutes():
    start = datetime(2026, 7, 28, 13, 30, tzinfo=UTC)
    first = next_send_slot(
        start, "America/New_York", sequence=0, holidays=frozenset()
    )
    second = next_send_slot(
        start, "America/New_York", sequence=1, holidays=frozenset()
    )

    assert 17 * 60 <= (second - first).total_seconds() <= 43 * 60


def test_sent_messages_queue_day3_and_day7_only(store):
    lead_id = add_lead(store)
    graph = FakeGraph(store)
    mailer = OutreachMailer(store, graph, config(send_mode="live"))
    initial = mailer.queue_initial(lead_id, now=ts("2026-07-29T14:00:00"))

    mailer.process_due(now=ts("2026-07-29T14:00:00"))
    day3 = store.get_message_for_lead_kind(lead_id, "followup_day3")
    assert store.get_message(initial)["status"] == "sent"
    assert day3 is not None

    store.reschedule_message(day3["id"], ts("2026-08-04T14:00:00"))
    mailer.process_due(now=ts("2026-08-04T14:00:00"))
    day7 = store.get_message_for_lead_kind(lead_id, "followup_day7")
    assert day7 is not None

    store.reschedule_message(day7["id"], ts("2026-08-05T14:00:00"))
    mailer.process_due(now=ts("2026-08-05T14:00:00"))
    assert {
        row["kind"] for row in store.list_messages({"lead_id": lead_id})
    } == {"initial", "followup_day3", "followup_day7"}


@pytest.mark.parametrize(
    "blocker",
    ["reply", "unsubscribe", "bounce", "complaint"],
)
def test_reply_or_suppression_prevents_followups(store, blocker):
    lead_id = add_lead(store)
    if blocker == "reply":
        store.record_reply(
            lead_id=lead_id,
            graph_message_id="reply-1",
            sender_email="avery1@acme1.example",
            classification="positive_trial",
            received_at=100,
        )
    else:
        store.add_suppression(
            "avery1@acme1.example",
            "",
            blocker,
            blocker,
        )

    mailer = OutreachMailer(store, None, config())
    assert not mailer.queue_follow_up(
        lead_id,
        "followup_day3",
        anchor_at=ts("2026-07-28T14:00:00"),
    )


def test_graph_draft_id_is_saved_before_send_and_retry_reuses_it(store):
    lead_id = add_lead(store)
    graph = FakeGraph(store)
    mailer = OutreachMailer(store, graph, config(send_mode="live"))
    message_id = mailer.queue_initial(
        lead_id, now=ts("2026-07-28T14:00:00")
    )
    message = store.claim_due_messages(ts("2026-07-28T14:00:00"), 1)[0]

    mailer.send_claimed(message, now=ts("2026-07-28T14:00:00"))
    assert graph.created[0]["headers"] == {
        "X-IWantToken-Lead-ID": str(lead_id),
        "X-IWantToken-Message-ID": str(message_id),
    }
    assert graph.sent == ["draft-1"]

    retry_id = add_lead(store, number=2)
    retry_message_id = mailer.queue_initial(
        retry_id, now=ts("2026-07-28T14:00:00")
    )
    retry_message = store.claim_due_messages(ts("2026-07-28T15:00:00"), 1)[0]
    store.persist_graph_draft(
        retry_message_id,
        graph_message_id="existing-draft",
        conversation_id="conversation-2",
    )
    graph.messages["existing-draft"] = {
        "id": "existing-draft",
        "conversationId": "conversation-2",
        "isDraft": True,
    }

    mailer.send_claimed(
        store.get_message(retry_message_id),
        now=ts("2026-07-28T15:00:00"),
    )
    assert len(graph.created) == 1
    assert graph.lookups == ["existing-draft"]
    assert graph.sent[-1] == "existing-draft"


def test_live_mode_rechecks_pause_and_daily_limit_before_graph(store):
    lead_id = add_lead(store)
    graph = FakeGraph()
    mailer = OutreachMailer(store, graph, config(send_mode="live"))
    message_id = mailer.queue_initial(
        lead_id, now=ts("2026-07-28T14:00:00")
    )
    store.set_setting("sending_paused", "1")

    result = mailer.process_due(now=ts("2026-07-28T14:00:00"))

    assert result["blocked"] == 1
    assert graph.created == []
    assert store.get_message(message_id)["status"] == "blocked"


def test_live_mode_rejects_tampered_us_legal_copy(store):
    lead_id = add_lead(store)
    graph = FakeGraph()
    mailer = OutreachMailer(store, graph, config(send_mode="live"))
    message_id = mailer.queue_initial(
        lead_id, now=ts("2026-07-28T14:00:00")
    )
    with store._connect() as con:
        con.execute(
            """
            update outreach_messages
            set body_text = 'Hi Avery, this footer was removed.'
            where id = ?
            """,
            (message_id,),
        )

    result = mailer.process_due(now=ts("2026-07-28T14:00:00"))

    assert result["blocked"] == 1
    assert graph.created == []
    assert store.get_message(message_id)["error"] == "legal_copy_invalid"

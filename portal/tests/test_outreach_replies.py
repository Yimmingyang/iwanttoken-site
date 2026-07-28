from __future__ import annotations

import sqlite3
from dataclasses import dataclass

import pytest

from outreach_replies import (
    ReplyProcessor,
    classify_reply,
    compose_trial_reply,
)


def message(
    body: str,
    *,
    message_id: str = "reply-1",
    conversation_id: str = "conversation-1",
    sender: str = "buyer@acme.ai",
    subject: str = "Re: DeepSeek",
    received_at: str = "2026-07-28T10:00:00Z",
    headers: list[dict[str, str]] | None = None,
) -> dict:
    return {
        "id": message_id,
        "conversationId": conversation_id,
        "receivedDateTime": received_at,
        "subject": subject,
        "bodyPreview": body,
        "body": {"contentType": "text", "content": body},
        "from": {"emailAddress": {"address": sender}},
        "internetMessageHeaders": headers or [],
    }


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("test", "positive_trial"),
        ("Interested", "positive_trial"),
        ("Please send details", "positive_trial"),
        ("unsubscribe", "negative"),
        ("Please remove me from your list", "negative"),
        ("Not interested, thanks.", "negative"),
        ("Could you share your contract and DPA?", "manual_review"),
        ("We need a security review and SLA.", "manual_review"),
        ("Do you offer a bulk discount or custom model?", "manual_review"),
        (
            "We want to resell this across many client accounts. "
            "Could we discuss a partnership?",
            "partnership_interest",
        ),
        ("I am reporting this unsolicited email as spam.", "complaint"),
    ],
)
def test_deterministic_classification(body, expected):
    llm_calls = []

    result = classify_reply(message(body), llm_classifier=llm_calls.append)

    assert result.classification == expected
    assert result.deterministic is True
    assert llm_calls == []


def test_out_of_office_header_wins_over_body():
    result = classify_reply(
        message(
            "Thanks, I will review this when I return.",
            headers=[{"name": "Auto-Submitted", "value": "auto-replied"}],
        )
    )

    assert result.classification == "out_of_office"


@pytest.mark.parametrize(
    ("sender", "subject", "body"),
    [
        (
            "postmaster@outlook.com",
            "Undeliverable: DeepSeek",
            "Delivery has failed.",
        ),
        (
            "mailer-daemon@example.net",
            "Delivery Status Notification (Failure)",
            "The recipient address was rejected.",
        ),
    ],
)
def test_delivery_failure_is_deterministic(sender, subject, body):
    result = classify_reply(message(body, sender=sender, subject=subject))

    assert result.classification == "delivery_failure"


def test_unknown_uses_injected_llm_but_requires_high_confidence():
    calls = []

    def low_confidence(payload):
        calls.append(payload)
        return {
            "classification": "positive_trial",
            "confidence": 0.91,
            "reason": "Possible interest.",
        }

    result = classify_reply(
        message("Could you explain what you mean?"),
        llm_classifier=low_confidence,
    )

    assert len(calls) == 1
    assert result.classification == "manual_review"
    assert result.confidence == 0.91
    assert result.deterministic is False


def test_unknown_high_confidence_llm_result_can_be_classified():
    result = classify_reply(
        message("Potentially useful for us."),
        llm_classifier=lambda _payload: {
            "classification": "positive_trial",
            "confidence": 0.96,
            "reason": "The recipient expressed product interest.",
        },
    )

    assert result.classification == "positive_trial"
    assert result.confidence == 0.96
    assert result.deterministic is False


class FakeGraph:
    def __init__(self, messages):
        self.messages = list(messages)
        self.list_calls = []
        self.reply_calls = []
        self.raise_after_reply = False

    def list_inbox_since(self, received_after, top=50):
        self.list_calls.append((received_after, top))
        return list(self.messages)

    def reply(self, message_id, comment):
        self.reply_calls.append((message_id, comment))
        if self.raise_after_reply:
            raise TimeoutError("unknown Graph reply outcome")


class FakeTrialService:
    def __init__(self, code="single-use-code"):
        self.code = code
        self.issue_calls = []

    def issue(self, lead_id, email):
        self.issue_calls.append((lead_id, email))
        return self.code


@dataclass
class EventStore:
    events: list[str]

    def record_reply(self, **_kwargs):
        self.events.append("record")
        return 1

    def add_suppression(self, **_kwargs):
        self.events.append("suppress")
        return 1


def test_negative_suppression_is_first_business_action():
    store = EventStore([])
    processor = ReplyProcessor(
        store=store,
        graph=FakeGraph([]),
        trial_service=FakeTrialService(),
    )

    processor.apply_classification(
        lead={"id": 7, "domain": "acme.ai", "contact_email": "buyer@acme.ai"},
        graph_message=message("unsubscribe"),
        classification=classify_reply(message("unsubscribe")),
    )

    assert store.events == ["record", "suppress"]


def create_sent_lead(store):
    lead_id = store.insert_lead(
        company_name="Acme",
        domain="acme.ai",
        contact_name="Avery Stone",
        contact_email="buyer@acme.ai",
        status="contacted",
    )
    queued_id = store.queue_message(
        lead_id=lead_id,
        kind="initial",
        subject="A DeepSeek option",
        body_text="Hello",
        scheduled_at=100,
    )
    claimed = store.claim_due_messages(now=100, limit=1)
    assert claimed[0]["id"] == queued_id
    assert store.mark_message_sent(
        queued_id,
        graph_message_id="sent-1",
        conversation_id="conversation-1",
        sent_at=101,
    )
    return lead_id


def fetch_reply(store, graph_message_id):
    with store._connect() as con:
        row = con.execute(
            "select * from outreach_replies where graph_message_id = ?",
            (graph_message_id,),
        ).fetchone()
    return dict(row) if row else None


def test_positive_trial_is_issued_before_reply_and_reuses_url(store):
    lead_id = create_sent_lead(store)
    trial = FakeTrialService("same-code")
    graph = FakeGraph([message("test")])
    processor = ReplyProcessor(store=store, graph=graph, trial_service=trial)

    result = processor.poll()

    assert result == {"processed": 1, "skipped": 0, "errors": 0}
    assert trial.issue_calls == [(lead_id, "buyer@acme.ai")]
    assert len(graph.reply_calls) == 1
    reply_text = graph.reply_calls[0][1]
    assert "https://iwanttoken.online/b2b/trial?code=same-code" in reply_text
    assert "b***@acme.ai" in reply_text
    assert "expires in 14 days" in reply_text
    assert "https://api.iwanttoken.online/v1" in reply_text
    assert "deepseek-v4-flash" in reply_text
    assert fetch_reply(store, "reply-1")["action_status"] == "completed"


def test_graph_replay_does_not_send_a_second_trial_reply(store):
    create_sent_lead(store)
    incoming = message("send details")
    graph = FakeGraph([incoming])
    trial = FakeTrialService()
    processor = ReplyProcessor(store=store, graph=graph, trial_service=trial)

    first = processor.poll()
    second = processor.poll()

    assert first["processed"] == 1
    assert second["skipped"] == 1
    assert len(graph.reply_calls) == 1
    assert len(trial.issue_calls) == 1


def test_unknown_graph_reply_outcome_is_not_retried(store):
    create_sent_lead(store)
    graph = FakeGraph([message("test")])
    graph.raise_after_reply = True
    processor = ReplyProcessor(
        store=store,
        graph=graph,
        trial_service=FakeTrialService(),
    )

    first = processor.poll()
    graph.raise_after_reply = False
    second = processor.poll()

    assert first["errors"] == 1
    assert second["skipped"] == 1
    assert len(graph.reply_calls) == 1
    assert fetch_reply(store, "reply-1")["action_status"] == "reply_outcome_unknown"


def test_negative_reply_suppresses_sender(store):
    create_sent_lead(store)
    processor = ReplyProcessor(
        store=store,
        graph=FakeGraph([message("Please remove me")]),
        trial_service=FakeTrialService(),
    )

    processor.poll()

    assert store.is_suppressed("buyer@acme.ai", "acme.ai")
    assert fetch_reply(store, "reply-1")["action_status"] == "completed"


def test_delivery_failure_suppresses_original_recipient_and_records_bounce(store):
    create_sent_lead(store)
    failure = message(
        "Delivery has failed.",
        sender="postmaster@outlook.com",
        subject="Undeliverable: DeepSeek",
    )
    processor = ReplyProcessor(
        store=store,
        graph=FakeGraph([failure]),
        trial_service=FakeTrialService(),
    )

    processor.poll()

    assert store.is_suppressed("buyer@acme.ai", "acme.ai")
    assert store.get_setting("last_hard_bounce_at") == "1785232800"
    assert fetch_reply(store, "reply-1")["classification"] == "delivery_failure"


def test_explicit_recipient_complaint_suppresses_domain_and_pauses_all(store):
    create_sent_lead(store)
    processor = ReplyProcessor(
        store=store,
        graph=FakeGraph(
            [message("I am reporting this unsolicited email as spam.")]
        ),
        trial_service=FakeTrialService(),
    )

    processor.poll()

    assert store.is_suppressed("other@acme.ai", "acme.ai")
    assert store.get_setting("sending_paused") == "1"
    assert store.get_setting("pause_reason") == "recipient_complaint"
    assert store.get_setting("last_complaint_at") == "1785232800"


@pytest.mark.parametrize(
    ("body", "classification"),
    [
        ("Can we discuss a reseller partnership?", "partnership_interest"),
        ("Can you provide your DPA?", "manual_review"),
    ],
)
def test_partnership_and_complex_requests_wait_for_manual_review(
    store,
    body,
    classification,
):
    create_sent_lead(store)
    processor = ReplyProcessor(
        store=store,
        graph=FakeGraph([message(body)]),
        trial_service=FakeTrialService(),
    )

    processor.poll()

    row = fetch_reply(store, "reply-1")
    assert row["classification"] == classification
    assert row["action_status"] == "manual_review"


def test_cursor_orders_same_timestamp_by_graph_id_and_survives_replay(store):
    create_sent_lead(store)
    same_time = "2026-07-28T10:00:00Z"
    graph = FakeGraph(
        [
            message(
                "Out of office",
                message_id="a",
                received_at=same_time,
                subject="Automatic reply",
            ),
            message(
                "Out of office",
                message_id="b",
                received_at=same_time,
                subject="Automatic reply",
            ),
        ]
    )
    processor = ReplyProcessor(
        store=store,
        graph=graph,
        trial_service=FakeTrialService(),
    )

    processor.poll()
    processor.poll()

    assert store.get_setting("reply_cursor_received_at") == same_time
    assert store.get_setting("reply_cursor_message_id") == "b"
    assert graph.list_calls[1][0] == same_time
    with store._connect() as con:
        count = con.execute("select count(*) from outreach_replies").fetchone()[0]
    assert count == 2


def test_unmatched_conversation_is_ignored_without_reply(store):
    graph = FakeGraph([message("test", conversation_id="unknown")])
    processor = ReplyProcessor(
        store=store,
        graph=graph,
        trial_service=FakeTrialService(),
    )

    result = processor.poll()

    assert result == {"processed": 0, "skipped": 1, "errors": 0}
    assert graph.reply_calls == []


def test_duplicate_graph_id_is_a_database_constraint(store):
    lead_id = create_sent_lead(store)
    store.record_reply(
        lead_id=lead_id,
        graph_message_id="reply-1",
        sender_email="buyer@acme.ai",
        classification="negative",
        received_at=1,
    )

    with pytest.raises(sqlite3.IntegrityError):
        store.record_reply(
            lead_id=lead_id,
            graph_message_id="reply-1",
            sender_email="buyer@acme.ai",
            classification="negative",
            received_at=2,
        )


def test_trial_reply_template_is_exactly_product_scoped():
    text = compose_trial_reply(
        first_name="Avery",
        email="buyer@acme.ai",
        trial_url="https://iwanttoken.online/b2b/trial?code=abc",
    )

    assert text.startswith("Hi Avery,")
    assert "single-use $5 technical trial" in text
    assert "Model: deepseek-v4-flash" in text
    assert text.endswith("Best,\nYang")
    assert "provider-level" not in text.casefold()

from __future__ import annotations

from dataclasses import replace

import pytest

from lead_scoring import score_lead
from outreach_store import OutreachStore
from outreach_worker import (
    DependencyHealth,
    OutreachWorker,
    WorkerConfig,
    prepare_candidate_for_scoring,
    resolve_runtime_mode,
)


NOW = 1_785_254_400


class Recorder:
    def __init__(self):
        self.events = []

    def add(self, event):
        self.events.append(event)


class FakeReplies:
    def __init__(self, recorder, *, on_poll=None):
        self.recorder = recorder
        self.on_poll = on_poll

    def poll(self):
        self.recorder.add("replies")
        if self.on_poll:
            self.on_poll()
        return {"processed": 1, "skipped": 0, "errors": 0}


class FakeHealthChecker:
    def __init__(self, recorder, health):
        self.recorder = recorder
        self.health = health

    def __call__(self):
        self.recorder.add("health")
        return self.health


class FakeDiscoverer:
    def __init__(self, recorder, candidates):
        self.recorder = recorder
        self.candidates = candidates

    def discover(self, now):
        self.recorder.add("discover")
        return list(self.candidates)


class FakeScorer:
    def __init__(self, recorder):
        self.recorder = recorder

    def __call__(self, lead):
        self.recorder.add(f"score:{lead['domain']}")
        return eligible_score(lead)


class FakeComposer:
    def __init__(self, recorder):
        self.recorder = recorder

    def compose(self, lead):
        self.recorder.add(f"compose:{lead['domain']}")
        return {
            "eligible": True,
            "subject": f"A DeepSeek option for {lead['company_name']}'s client builds",
            "body": "Evidence-bounded body",
        }


class FakeMailer:
    def __init__(self, recorder, store):
        self.recorder = recorder
        self.store = store
        self.queued = []
        self.process_calls = 0

    def queue_initial(self, lead_id, *, now):
        self.recorder.add(f"queue:{lead_id}")
        self.queued.append(lead_id)
        return self.store.queue_message(
            lead_id=lead_id,
            kind="initial",
            subject="Approved",
            body_text="Approved",
            scheduled_at=now,
        )

    def queue_follow_up(self, lead_id, kind, *, anchor_at):
        self.recorder.add(f"followup:{lead_id}:{kind}")
        return False

    def process_due(self, *, now, limit=100):
        self.recorder.add("send")
        self.process_calls += 1
        return {"dry_run": 0, "sent": 1, "blocked": 0, "failed": 0}


def candidate(number=1):
    return {
        "company_name": f"Acme {number}",
        "domain": f"acme{number}.example",
        "website_url": f"https://acme{number}.example/",
        "country": "US",
        "segment": "ai_agency",
        "employee_band": "2-10",
        "contact_name": "Avery",
        "contact_email": f"avery{number}@acme{number}.example",
        "contact_source_url": f"https://acme{number}.example/contact",
        "fit_reason": "AI automation for client support",
        "service_evidence": [
            {
                "rule_id": "ai_services",
                "url": f"https://acme{number}.example/services",
                "text": "AI automation services",
            }
        ],
        "mx_verified_at": "2026-07-28T00:00:00Z",
    }


def eligible_score(lead):
    return {
        "score": 90,
        "eligible": True,
        "partner_candidate": False,
        "country_compliance": "can_spam",
        "ineligibility_reasons": [],
        "evidence_json": "[]",
    }


def healthy():
    return DependencyHealth(mailbox=True, portal=True, upstream=True)


def worker(
    store,
    *,
    mode="dry-run",
    candidates=None,
    health=healthy(),
    recorder=None,
):
    recorder = recorder or Recorder()
    mailer = FakeMailer(recorder, store)
    instance = OutreachWorker(
        store=store,
        config=WorkerConfig(
            mode=mode,
            daily_limit=10,
            legal_business_name="IWantToken Technology",
            physical_postal_address="100 Market Street, Seattle, WA 98101",
        ),
        health_checker=FakeHealthChecker(recorder, health),
        reply_processor=FakeReplies(recorder),
        discoverer=FakeDiscoverer(recorder, candidates or []),
        scorer=FakeScorer(recorder),
        composer=FakeComposer(recorder),
        mailer=mailer,
    )
    return instance, recorder, mailer


def seed_delivery_stats(store, *, sent, bounced, now=NOW):
    for number in range(sent):
        lead_id = store.insert_lead(
            company_name=f"Sent {number}",
            domain=f"sent{number}.example",
            contact_email=f"person{number}@sent{number}.example",
            discovered_at=now,
        )
        message_id = store.queue_message(
            lead_id=lead_id,
            kind="initial",
            subject="Subject",
            body_text="Body",
            scheduled_at=now,
        )
        claimed = store.claim_due_messages(now, 1)
        assert claimed[0]["id"] == message_id
        store.mark_message_sent(message_id, sent_at=now)
        if number < bounced:
            store.add_suppression(
                f"person{number}@sent{number}.example",
                "",
                "hard_bounce",
                "delivery_failure_reply",
                created_at=now,
            )


def test_dry_run_discovers_scores_and_composes_without_sending(store):
    instance, recorder, mailer = worker(
        store,
        mode="dry-run",
        candidates=[candidate()],
    )

    summary = instance.run_cycle(NOW)

    assert summary["mode"] == "dry-run"
    assert summary["discovered"] == 1
    assert summary["qualified"] == 1
    assert summary["queued"] == 0
    assert summary["sent"] == 0
    assert recorder.events == [
        "health",
        "replies",
        "discover",
        "score:acme1.example",
        "compose:acme1.example",
    ]
    assert mailer.process_calls == 0


def test_global_pause_still_processes_replies_but_blocks_discovery_and_send(store):
    store.set_setting("outreach_paused", "1")
    instance, recorder, mailer = worker(
        store,
        mode="production",
        candidates=[candidate()],
    )

    summary = instance.run_cycle(NOW)

    assert summary["status"] == "paused"
    assert recorder.events == ["health", "replies"]
    assert mailer.process_calls == 0


def test_existing_qualified_lead_is_queued_without_padding_to_daily_limit(store):
    lead_id = store.insert_lead(
        company_name="Existing Qualified",
        domain="existing.example",
        country="US",
        contact_name="Avery",
        contact_email="avery@existing.example",
        contact_source_url="https://existing.example/contact",
        fit_reason="AI automation for client support",
        score=90,
        status="qualified",
    )
    instance, _, mailer = worker(store, mode="production", candidates=[])

    summary = instance.run_cycle(NOW)

    assert summary["queued"] == 1
    assert mailer.queued == [lead_id]


@pytest.mark.parametrize("failed", ["mailbox", "portal", "upstream"])
def test_dependency_failure_prevents_send(store, failed):
    health = replace(healthy(), **{failed: False})
    instance, recorder, mailer = worker(
        store,
        mode="production",
        candidates=[candidate()],
        health=health,
    )

    summary = instance.run_cycle(NOW)

    assert summary["status"] == "unhealthy"
    assert summary["sent"] == 0
    assert mailer.process_calls == 0
    assert store.get_setting("last_health_error").startswith(failed)


def test_hard_bounce_rate_above_three_percent_pauses_immediately(store):
    seed_delivery_stats(store, sent=10, bounced=1)
    instance, recorder, mailer = worker(store, mode="production")

    summary = instance.run_cycle(NOW)

    assert summary["status"] == "paused"
    assert summary["hard_bounce_rate"] == pytest.approx(0.1)
    assert store.get_setting("sending_paused") == "1"
    assert store.get_setting("pause_reason") == "hard_bounce_rate_above_3_percent"
    assert mailer.process_calls == 0


def test_any_complaint_signal_pauses_before_new_work(store):
    store.set_setting("last_complaint_at", str(NOW - 60))
    instance, recorder, mailer = worker(
        store,
        mode="production",
        candidates=[candidate()],
    )

    summary = instance.run_cycle(NOW)

    assert summary["status"] == "paused"
    assert store.get_setting("sending_paused") == "1"
    assert store.get_setting("pause_reason") == "complaint_signal"
    assert "discover" not in recorder.events
    assert mailer.process_calls == 0


def test_complaint_received_during_reply_poll_pauses_before_send(store):
    instance, recorder, mailer = worker(
        store,
        mode="production",
        candidates=[candidate()],
    )
    instance.reply_processor = FakeReplies(
        recorder,
        on_poll=lambda: store.set_setting("last_complaint_at", str(NOW)),
    )

    summary = instance.run_cycle(NOW)

    assert summary["status"] == "paused"
    assert recorder.events == ["health", "replies"]
    assert mailer.process_calls == 0


def test_fewer_than_ten_qualified_leads_results_in_fewer_sends(store):
    instance, recorder, mailer = worker(
        store,
        mode="production",
        candidates=[candidate(1), candidate(2), candidate(3)],
    )

    summary = instance.run_cycle(NOW)

    assert summary["qualified"] == 3
    assert summary["queued"] == 3
    assert mailer.queued == [1, 2, 3]
    assert mailer.process_calls == 1


def test_second_cycle_is_idempotent_for_discovery_and_initial_queue(store):
    instance, recorder, mailer = worker(
        store,
        mode="production",
        candidates=[candidate()],
    )

    first = instance.run_cycle(NOW)
    second = instance.run_cycle(NOW + 60)

    assert first["queued"] == 1
    assert second["queued"] == 0
    assert len(store.list_leads()) == 1
    assert len(store.list_messages({"kind": "initial"})) == 1
    assert mailer.queued == [1]


def test_replies_are_processed_before_discovery_queueing_and_send(store):
    instance, recorder, _ = worker(
        store,
        mode="production",
        candidates=[candidate()],
    )

    instance.run_cycle(NOW)

    assert recorder.events.index("replies") < recorder.events.index("discover")
    assert recorder.events.index("discover") < recorder.events.index("queue:1")
    assert recorder.events.index("queue:1") < recorder.events.index("send")
    assert recorder.events[-1] == "send"


def test_cli_cannot_override_environment_or_global_pause():
    assert resolve_runtime_mode("production", "dry_run", paused=False) == "dry-run"
    assert resolve_runtime_mode("production", "live", paused=True) == "paused"
    assert resolve_runtime_mode("production", "live", paused=False) == "production"


def test_discovery_evidence_is_normalized_for_the_existing_scorer():
    raw = {
        "company_name": "Northstar AI",
        "domain": "northstar.example",
        "country": "us",
        "segment_signals": [
            "ai automation",
            "openai integration",
            "ai agent",
        ],
        "service_evidence": [
            {
                "url": "https://northstar.example/services",
                "text": (
                    "We provide AI automation, OpenAI integration, and "
                    "AI agent services for client teams."
                ),
            }
        ],
        "contact_name": "Founder",
        "contact_email": "founder@northstar.example",
        "contact_source_url": "https://northstar.example/contact",
        "anti_solicitation_found": False,
        "last_updated_signal": "2026-07-20",
        "mx_verified_at": "2026-07-28T12:00:00+00:00",
    }

    prepared = prepare_candidate_for_scoring(raw, now=NOW)
    result = score_lead(prepared)

    assert prepared["segment"] == "ai_agency"
    assert prepared["contact_role"] == "Founder"
    assert prepared["role_relevance"] is True
    assert {"ai_services", "llm_integration", "recent_activity"} <= set(
        prepared["segment_signals"]
    )
    assert "AI automation" in prepared["fit_reason"]
    assert prepared["website_url"] == "https://northstar.example/"
    assert result["eligible"] is True

from __future__ import annotations

import json

import pytest
import requests

from outreach_composer import (
    CompositionValidationError,
    OpenAICompatibleClient,
    OutreachComposer,
    validate_composition,
)


SUBJECT = "A DeepSeek option for Northstar AI's client builds"
POSTAL_ADDRESS = "123 Example Street, Seattle, WA 98101"


def _lead(**overrides):
    lead = {
        "company_name": "Northstar AI",
        "partner_candidate": False,
        "service_evidence": [
            {
                "url": "https://northstar.example/services",
                "text": "AI automation and LLM integration services",
            }
        ],
    }
    lead.update(overrides)
    return lead


def _valid_message(**overrides):
    message = {
        "subject": SUBJECT,
        "opener": (
            "I noticed Northstar AI describes AI automation and LLM "
            "integration services."
        ),
        "body": (
            "I noticed Northstar AI describes AI automation and LLM "
            "integration services.\n\n"
            "We are a China-based API provider offering DeepSeek access "
            "for production evaluation. Reply `test` to receive a USD 5 "
            "technical trial.\n\n"
            f"Unsubscribe: reply `unsubscribe`.\n{POSTAL_ADDRESS}"
        ),
    }
    message.update(overrides)
    return message


class FakeResponse:
    def __init__(self, *, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = json.dumps(self._payload)

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if not self.responses:
            raise AssertionError("unexpected request")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _llm_response(content):
    return FakeResponse(
        payload={
            "choices": [
                {
                    "message": {
                        "content": (
                            content if isinstance(content, str) else json.dumps(content)
                        )
                    }
                }
            ]
        }
    )


def test_openai_compatible_client_uses_environment_and_json_request(monkeypatch):
    session = FakeSession([_llm_response(_valid_message())])
    monkeypatch.setenv("OUTREACH_LLM_BASE_URL", "https://llm.example/v1/")
    monkeypatch.setenv("OUTREACH_LLM_API_KEY", "secret-test-key")
    monkeypatch.setenv("OUTREACH_LLM_MODEL", "deepseek-chat")

    client = OpenAICompatibleClient.from_env(session=session)
    result = client.complete(
        system_prompt="system",
        user_payload={"company_name": "Northstar AI"},
    )

    assert result["subject"] == SUBJECT
    url, kwargs = session.calls[0]
    assert url == "https://llm.example/v1/chat/completions"
    assert kwargs["headers"]["Authorization"] == "Bearer secret-test-key"
    assert kwargs["timeout"] == 30
    assert kwargs["json"]["model"] == "deepseek-chat"
    assert kwargs["json"]["temperature"] == 0.2
    assert kwargs["json"]["response_format"] == {"type": "json_object"}
    assert "secret-test-key" not in repr(client)


def test_valid_output_is_accepted_when_every_named_phrase_has_evidence():
    result = validate_composition(
        _valid_message(),
        _lead(),
        postal_address=POSTAL_ADDRESS,
    )

    assert result["eligible"] is True
    assert result["subject"] == SUBJECT


@pytest.mark.parametrize(
    "claim",
    [
        "official direct access",
        "the smartest model",
        "the lowest price",
        "99.99% SLA",
        "GPT-4",
        "Gemini",
        "Claude",
        "Qwen",
    ],
)
def test_prohibited_or_unsupported_claims_are_rejected(claim):
    message = _valid_message(
        body=_valid_message()["body"].replace(
            "offering DeepSeek access",
            f"offering {claim}",
        )
    )

    with pytest.raises(CompositionValidationError, match="prohibited_claim"):
        validate_composition(message, _lead(), postal_address=POSTAL_ADDRESS)


def test_facts_and_named_phrases_absent_from_evidence_are_rejected():
    message = _valid_message(
        opener="Northstar AI builds healthcare chatbots for Fortune 500 clients.",
        body=_valid_message()["body"].replace(
            "I noticed Northstar AI describes AI automation and LLM "
            "integration services.",
            "Northstar AI builds healthcare chatbots for Fortune 500 clients.",
        ),
    )

    with pytest.raises(CompositionValidationError, match="unsupported_evidence"):
        validate_composition(message, _lead(), postal_address=POSTAL_ADDRESS)


def test_unsubstantiated_capability_added_only_to_body_is_rejected():
    message = _valid_message(
        body=_valid_message()["body"].replace(
            "for production evaluation.",
            "for production evaluation with SOC 2 compliance.",
        )
    )

    with pytest.raises(CompositionValidationError, match="unsupported_evidence"):
        validate_composition(message, _lead(), postal_address=POSTAL_ADDRESS)


def test_malformed_or_incomplete_json_is_rejected():
    for value in ("not-json", {"subject": SUBJECT, "body": "missing opener"}):
        with pytest.raises(CompositionValidationError):
            validate_composition(value, _lead(), postal_address=POSTAL_ADDRESS)


def test_body_is_limited_to_120_words_before_legal_footer():
    too_long = " ".join(["DeepSeek"] * 121)
    message = _valid_message(
        body=(
            f"{_valid_message()['opener']}\n\n"
            "We are a China-based API provider. "
            "Reply `test` to receive a USD 5 technical trial. "
            f"{too_long}\n\n"
            f"Unsubscribe: reply `unsubscribe`.\n{POSTAL_ADDRESS}"
        )
    )

    with pytest.raises(CompositionValidationError, match="word_limit"):
        validate_composition(message, _lead(), postal_address=POSTAL_ADDRESS)


@pytest.mark.parametrize(
    ("old", "reason"),
    [
        ("China-based API provider", "china_based_provider_missing"),
        ("Reply `test` to receive a USD 5 technical trial.", "trial_cta_missing"),
        ("Unsubscribe: reply `unsubscribe`.", "unsubscribe_missing"),
    ],
)
def test_required_disclosures_and_cta_cannot_be_omitted(old, reason):
    message = _valid_message(body=_valid_message()["body"].replace(old, ""))

    with pytest.raises(CompositionValidationError, match=reason):
        validate_composition(message, _lead(), postal_address=POSTAL_ADDRESS)


def test_partner_candidate_requires_the_dedicated_client_builds_body():
    ordinary = _valid_message()

    with pytest.raises(CompositionValidationError, match="partner_copy_required"):
        validate_composition(
            ordinary,
            _lead(partner_candidate=True),
            postal_address=POSTAL_ADDRESS,
        )


def test_partner_copy_cannot_promise_commercial_terms():
    partner = _valid_message(
        body=(
            "I noticed Northstar AI describes AI automation and LLM "
            "integration services.\n\n"
            "We are a China-based API provider. Would your agency like a "
            "low-cost DeepSeek option across client builds with commission? "
            "Reply `test` to receive a USD 5 technical trial.\n\n"
            f"Unsubscribe: reply `unsubscribe`.\n{POSTAL_ADDRESS}"
        )
    )

    with pytest.raises(CompositionValidationError, match="prohibited_claim"):
        validate_composition(
            partner,
            _lead(partner_candidate=True),
            postal_address=POSTAL_ADDRESS,
        )


def test_invalid_llm_output_uses_deterministic_evidence_bounded_fallback():
    client = OpenAICompatibleClient(
        base_url="https://llm.example/v1",
        api_key="key",
        model="model",
        session=FakeSession([_llm_response({"eligible": False, "reason": "thin"})]),
    )
    composer = OutreachComposer(client=client, postal_address=POSTAL_ADDRESS)

    result = composer.compose(_lead())

    assert result["eligible"] is True
    assert result["source"] == "fallback"
    assert "AI automation and LLM integration services" in result["body"]
    assert "USD 5" in result["body"]


def test_network_failure_uses_partner_specific_fallback():
    client = OpenAICompatibleClient(
        base_url="https://llm.example/v1",
        api_key="key",
        model="model",
        session=FakeSession([requests.Timeout("slow")]),
    )
    composer = OutreachComposer(client=client, postal_address=POSTAL_ADDRESS)

    result = composer.compose(_lead(partner_candidate=True))

    assert result["source"] == "fallback"
    assert "across client builds" in result["body"]
    assert "commission" not in result["body"].casefold()


def test_client_retries_without_json_mode_when_provider_does_not_support_it():
    session = FakeSession(
        [
            FakeResponse(status_code=400, payload={"error": "unsupported"}),
            _llm_response(_valid_message()),
        ]
    )
    client = OpenAICompatibleClient(
        base_url="https://llm.example/v1",
        api_key="key",
        model="model",
        session=session,
    )

    result = client.complete(system_prompt="system", user_payload={"evidence": []})

    assert result["subject"] == SUBJECT
    assert len(session.calls) == 2
    assert "response_format" in session.calls[0][1]["json"]
    assert "response_format" not in session.calls[1][1]["json"]


def test_missing_llm_configuration_still_uses_fallback(monkeypatch):
    for name in (
        "OUTREACH_LLM_BASE_URL",
        "OUTREACH_LLM_API_KEY",
        "OUTREACH_LLM_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OUTREACH_POSTAL_ADDRESS", POSTAL_ADDRESS)

    composer = OutreachComposer.from_env()
    result = composer.compose(_lead())

    assert result["eligible"] is True
    assert result["source"] == "fallback"


def test_fallback_omits_unsupported_models_and_bounds_long_evidence():
    evidence = (
        "OpenAI and Gemini integrations "
        + " ".join(f"detail{index}" for index in range(180))
    )
    composer = OutreachComposer(client=None, postal_address=POSTAL_ADDRESS)

    result = composer.compose(
        _lead(service_evidence=[{"url": "https://example.com", "text": evidence}])
    )

    assert result["eligible"] is True
    assert result["opener"] == "I came across Northstar AI."
    assert "OpenAI" not in result["body"]
    assert "Gemini" not in result["body"]

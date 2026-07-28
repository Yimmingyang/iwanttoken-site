from __future__ import annotations

import json

from lead_scoring import score_lead


def _strong_lead(**overrides):
    lead = {
        "company_name": "Northstar AI",
        "domain": "northstar.example",
        "country": "US",
        "segment": "ai_agency",
        "segment_signals": [
            "ai_services",
            "llm_integration",
            "client_case_study",
            "recent_activity",
        ],
        "service_evidence": [
            {
                "rule_id": "ai_services",
                "url": "https://northstar.example/ai-automation",
                "text": "AI automation and agent services",
            },
            {
                "rule_id": "llm_integration",
                "url": "https://northstar.example/llm-integrations",
                "text": "OpenAI and LLM integrations",
            },
            {
                "rule_id": "client_case_study",
                "url": "https://northstar.example/case-studies/acme",
                "text": "Client case study",
            },
            {
                "rule_id": "recent_activity",
                "url": "https://northstar.example/articles/agent-launch",
                "text": "Published 2026-06-02",
            },
        ],
        "contact_email": "founder@northstar.example",
        "contact_source_url": "https://northstar.example/contact",
        "contact_role": "Founder",
        "employee_count": 24,
        "mx_verified": True,
        "anti_solicitation_found": False,
        "suppressed": False,
        "excluded_industry": False,
    }
    lead.update(overrides)
    return lead


def test_strong_ai_agency_with_case_study_and_business_email_scores_75_plus():
    result = score_lead(_strong_lead())

    assert result["score"] == 100
    assert result["eligible"] is True
    assert result["ineligibility_reasons"] == []
    assert sum(item["points"] for item in result["breakdown"]) == 100


def test_generic_web_agency_without_ai_evidence_scores_below_threshold():
    result = score_lead(
        _strong_lead(
            segment="web_agency",
            segment_signals=[],
            service_evidence=[],
        )
    )

    assert result["score"] == 15
    assert result["eligible"] is False
    assert "score_below_75" in result["ineligibility_reasons"]
    assert any(
        item["rule_id"] == "no_relevant_service_evidence"
        and item["points"] == -20
        for item in result["breakdown"]
    )


def test_personal_email_scores_zero_and_is_ineligible():
    result = score_lead(
        _strong_lead(
            contact_email="someone@gmail.com",
            contact_source_url="https://example.com/profile",
        )
    )

    assert result["score"] == 0
    assert result["eligible"] is False
    assert "private_or_personal_email" in result["ineligibility_reasons"]
    assert any(
        item["rule_id"] == "private_or_personal_email"
        and item["points"] == -100
        for item in result["breakdown"]
    )


def test_canada_without_stored_consent_basis_is_ineligible():
    result = score_lead(
        _strong_lead(
            country="CA",
            consent_basis="",
            public_address=True,
            role_relevance=True,
        )
    )

    assert result["score"] >= 75
    assert result["eligible"] is False
    assert "canada_consent_basis_missing" in result["ineligibility_reasons"]


def test_canada_conspicuous_publication_can_be_eligible():
    result = score_lead(
        _strong_lead(
            country="Canada",
            consent_basis="conspicuous_publication",
            consent_evidence_url="https://northstar.example/contact",
            public_address=True,
            role_relevance=True,
        )
    )

    assert result["score"] == 95
    assert result["eligible"] is True
    assert result["country_compliance"] == "conspicuous_publication"


def test_canada_conspicuous_publication_requires_every_element():
    for missing_field in (
        "consent_evidence_url",
        "public_address",
        "role_relevance",
    ):
        lead = _strong_lead(
            country="CA",
            consent_basis="conspicuous_publication",
            consent_evidence_url="https://northstar.example/contact",
            public_address=True,
            role_relevance=True,
        )
        lead[missing_field] = "" if missing_field.endswith("url") else False

        result = score_lead(lead)

        assert result["eligible"] is False
        assert (
            f"canada_{missing_field}_missing"
            in result["ineligibility_reasons"]
        )


def test_excluded_industries_are_always_ineligible():
    for industry in ("gambling", "adult", "scam", "weapons", "high-risk finance"):
        result = score_lead(
            _strong_lead(industry=industry, excluded_industry=False)
        )

        assert result["score"] == 0
        assert result["eligible"] is False
        assert "excluded_industry" in result["ineligibility_reasons"]


def test_anti_solicitation_and_suppression_are_hard_blocks():
    anti_solicitation = score_lead(
        _strong_lead(anti_solicitation_found=True)
    )
    suppressed = score_lead(_strong_lead(suppressed=True))

    assert anti_solicitation["eligible"] is False
    assert "anti_solicitation_statement" in anti_solicitation[
        "ineligibility_reasons"
    ]
    assert suppressed["eligible"] is False
    assert "suppressed" in suppressed["ineligibility_reasons"]


def test_partner_candidate_requires_90_points_and_multi_client_ai_evidence():
    evidence = _strong_lead()["service_evidence"] + [
        {
            "rule_id": "multiple_client_ai_work",
            "url": "https://northstar.example/case-studies",
            "text": "AI projects delivered for several clients",
        }
    ]
    partner = score_lead(
        _strong_lead(
            segment_signals=[
                "ai_services",
                "llm_integration",
                "client_case_study",
                "recent_activity",
                "multiple_client_ai_work",
            ],
            service_evidence=evidence,
        )
    )
    ordinary = score_lead(_strong_lead())

    assert partner["score"] >= 90
    assert partner["partner_candidate"] is True
    assert ordinary["partner_candidate"] is False


def test_fixed_rubric_breakdown_is_persistable_and_evidence_bounded():
    result = score_lead(_strong_lead())
    persisted = json.loads(result["evidence_json"])

    assert persisted == result["breakdown"]
    assert [item["rule_id"] for item in persisted] == [
        "explicit_ai_services",
        "explicit_llm_integration",
        "relevant_client_case_study",
        "recent_activity",
        "public_same_domain_business_email",
        "role_match",
        "company_size_2_100",
        "approved_country",
    ]
    assert persisted[0]["evidence_urls"] == [
        "https://northstar.example/ai-automation"
    ]
    assert all(
        set(item) == {"rule_id", "points", "evidence_urls"}
        for item in persisted
    )


def test_missing_mandatory_evidence_is_ineligible():
    for field, reason in (
        ("domain", "domain_missing"),
        ("contact_source_url", "contact_source_url_missing"),
        ("mx_verified", "mx_verification_missing"),
    ):
        lead = _strong_lead()
        lead[field] = False if field == "mx_verified" else ""

        result = score_lead(lead)

        assert result["eligible"] is False
        assert reason in result["ineligibility_reasons"]


def test_unapproved_country_is_ineligible():
    result = score_lead(_strong_lead(country="DE"))

    assert result["eligible"] is False
    assert "country_not_approved" in result["ineligibility_reasons"]

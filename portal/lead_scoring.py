from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlparse


ELIGIBILITY_THRESHOLD = 75

APPROVED_SECONDARY_MARKETS = frozenset(
    {
        "AU",
        "GB",
        "IE",
        "NZ",
        "SG",
    }
)

COUNTRY_ALIASES = {
    "america": "US",
    "australia": "AU",
    "canada": "CA",
    "ireland": "IE",
    "new zealand": "NZ",
    "singapore": "SG",
    "uk": "GB",
    "united kingdom": "GB",
    "united states": "US",
    "united states of america": "US",
    "usa": "US",
}

PERSONAL_EMAIL_DOMAINS = frozenset(
    {
        "aol.com",
        "gmail.com",
        "googlemail.com",
        "hotmail.com",
        "icloud.com",
        "live.com",
        "mail.com",
        "me.com",
        "msn.com",
        "outlook.com",
        "proton.me",
        "protonmail.com",
        "qq.com",
        "yahoo.com",
        "yandex.com",
        "ymail.com",
    }
)

EXCLUDED_INDUSTRIES = frozenset(
    {
        "adult",
        "gambling",
        "high risk finance",
        "scam",
        "weapons",
    }
)

ROLE_TERMS = (
    "founder",
    "cofounder",
    "co founder",
    "technical",
    "technology",
    "engineering",
    "cto",
    "partnership",
    "alliances",
)

SIGNAL_RULES = (
    ("explicit_ai_services", 25, "ai_services"),
    ("explicit_llm_integration", 15, "llm_integration"),
    ("relevant_client_case_study", 15, "client_case_study"),
    ("recent_activity", 10, "recent_activity"),
)


def _normalized_text(value: Any) -> str:
    return re.sub(r"[\s_-]+", " ", str(value or "").strip().lower())


def _normalized_domain(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return ""
    if "://" in raw:
        raw = urlparse(raw).hostname or ""
    return raw.removeprefix("www.").strip(".")


def _normalized_country(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    alias = COUNTRY_ALIASES.get(_normalized_text(raw))
    return alias or raw.upper()


def _email_domain(value: Any) -> str:
    email = str(value or "").strip().lower()
    if email.count("@") != 1:
        return ""
    local, domain = email.rsplit("@", 1)
    if not local or "." not in domain:
        return ""
    return _normalized_domain(domain)


def _same_domain(email_domain: str, company_domain: str) -> bool:
    return bool(
        email_domain
        and company_domain
        and (
            email_domain == company_domain
            or email_domain.endswith(f".{company_domain}")
        )
    )


def _signals(lead: Mapping[str, Any]) -> set[str]:
    raw = lead.get("segment_signals", ())
    if isinstance(raw, str):
        raw = (raw,)
    return {
        str(signal).strip().lower()
        for signal in raw
        if str(signal).strip()
    }


def _service_evidence(lead: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw = lead.get("service_evidence", ())
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    return [item for item in raw if isinstance(item, Mapping)]


def _evidence_urls(
    evidence: Sequence[Mapping[str, Any]],
    signal: str,
) -> list[str]:
    urls: list[str] = []
    for item in evidence:
        rule_id = str(item.get("rule_id", "")).strip().lower()
        signals = item.get("signals", ())
        if isinstance(signals, str):
            signals = (signals,)
        normalized_signals = {
            str(value).strip().lower()
            for value in signals
            if str(value).strip()
        }
        if rule_id != signal and signal not in normalized_signals:
            continue
        url = str(item.get("url", "")).strip()
        if url and url not in urls:
            urls.append(url)
    return urls


def _company_size_matches(lead: Mapping[str, Any]) -> bool:
    count = lead.get("employee_count")
    if isinstance(count, bool):
        count = None
    try:
        if count is not None and str(count).strip():
            return 2 <= int(count) <= 100
    except (TypeError, ValueError):
        pass

    band = _normalized_text(lead.get("employee_band"))
    if not band:
        return False
    numbers = [int(value) for value in re.findall(r"\d+", band)]
    return bool(numbers) and min(numbers) >= 2 and max(numbers) <= 100


def _role_matches(lead: Mapping[str, Any]) -> bool:
    if "role_relevance" in lead:
        return bool(lead.get("role_relevance"))
    role = _normalized_text(lead.get("contact_role"))
    return any(term in role for term in ROLE_TERMS)


def _is_excluded_industry(lead: Mapping[str, Any]) -> bool:
    if bool(lead.get("excluded_industry")):
        return True
    industry = _normalized_text(lead.get("industry"))
    return industry in EXCLUDED_INDUSTRIES


def _append_rule(
    breakdown: list[dict[str, Any]],
    rule_id: str,
    points: int,
    evidence_urls: Sequence[str] = (),
) -> None:
    breakdown.append(
        {
            "rule_id": rule_id,
            "points": points,
            "evidence_urls": list(dict.fromkeys(evidence_urls)),
        }
    )


def _country_compliance(
    lead: Mapping[str, Any],
    country: str,
    *,
    role_match: bool,
) -> tuple[str, list[str]]:
    if country == "US":
        return "us_business_outreach", []
    if country == "CA":
        reasons: list[str] = []
        if lead.get("consent_basis") != "conspicuous_publication":
            reasons.append("canada_consent_basis_missing")
        if not str(lead.get("consent_evidence_url", "")).strip():
            reasons.append("canada_consent_evidence_url_missing")
        if not bool(lead.get("public_address")):
            reasons.append("canada_public_address_missing")
        if not bool(lead.get("role_relevance", role_match)):
            reasons.append("canada_role_relevance_missing")
        if bool(lead.get("anti_solicitation_found")):
            reasons.append("canada_anti_solicitation_found")
        return "conspicuous_publication", reasons
    if country in APPROVED_SECONDARY_MARKETS:
        return "approved_secondary_english_market", []
    return "not_approved", ["country_not_approved"]


def score_lead(lead: Mapping[str, Any]) -> dict[str, Any]:
    """Score normalized public lead evidence and apply compliance hard gates."""
    signals = _signals(lead)
    evidence = _service_evidence(lead)
    breakdown: list[dict[str, Any]] = []
    reasons: list[str] = []

    for rule_id, points, signal in SIGNAL_RULES:
        if signal in signals:
            _append_rule(
                breakdown,
                rule_id,
                points,
                _evidence_urls(evidence, signal),
            )

    relevant_service = bool(
        {"ai_services", "llm_integration"} & signals
    )
    if not relevant_service:
        _append_rule(breakdown, "no_relevant_service_evidence", -20)

    company_domain = _normalized_domain(lead.get("domain"))
    contact_email = str(lead.get("contact_email", "")).strip().lower()
    contact_email_domain = _email_domain(contact_email)
    contact_source_url = str(
        lead.get("contact_source_url", "")
    ).strip()
    public_same_domain_email = bool(
        contact_source_url
        and _same_domain(contact_email_domain, company_domain)
        and not bool(lead.get("private_email"))
    )

    if public_same_domain_email:
        _append_rule(
            breakdown,
            "public_same_domain_business_email",
            10,
            [contact_source_url],
        )
    else:
        _append_rule(
            breakdown,
            "no_same_domain_business_email",
            -30,
            [contact_source_url] if contact_source_url else (),
        )

    role_match = _role_matches(lead)
    if role_match:
        _append_rule(
            breakdown,
            "role_match",
            10,
            [contact_source_url] if contact_source_url else (),
        )

    if _company_size_matches(lead):
        _append_rule(breakdown, "company_size_2_100", 10)

    country = _normalized_country(lead.get("country"))
    if country == "US" or country in APPROVED_SECONDARY_MARKETS:
        _append_rule(breakdown, "approved_country", 5)

    anti_solicitation = bool(lead.get("anti_solicitation_found"))
    if anti_solicitation:
        _append_rule(
            breakdown,
            "anti_solicitation_statement",
            -40,
            [contact_source_url] if contact_source_url else (),
        )
        reasons.append("anti_solicitation_statement")

    personal_or_private = bool(lead.get("private_email")) or (
        contact_email_domain in PERSONAL_EMAIL_DOMAINS
    )
    if personal_or_private:
        _append_rule(
            breakdown,
            "private_or_personal_email",
            -100,
            [contact_source_url] if contact_source_url else (),
        )
        reasons.append("private_or_personal_email")

    if _is_excluded_industry(lead):
        _append_rule(breakdown, "excluded_industry", -100)
        reasons.append("excluded_industry")

    raw_score = sum(item["points"] for item in breakdown)
    score = max(0, min(100, raw_score))

    if not company_domain:
        reasons.append("domain_missing")
    if not contact_email:
        reasons.append("contact_email_missing")
    if not contact_source_url:
        reasons.append("contact_source_url_missing")
    if not bool(lead.get("mx_verified") or lead.get("mx_verified_at")):
        reasons.append("mx_verification_missing")
    if not evidence or not relevant_service:
        reasons.append("service_evidence_missing")
    if bool(lead.get("suppressed")) or str(
        lead.get("suppression_reason", "")
    ).strip():
        reasons.append("suppressed")

    country_compliance, country_reasons = _country_compliance(
        lead,
        country,
        role_match=role_match,
    )
    reasons.extend(country_reasons)

    if score < ELIGIBILITY_THRESHOLD:
        reasons.append("score_below_75")

    reasons = list(dict.fromkeys(reasons))
    has_multi_client_evidence = bool(
        "multiple_client_ai_work" in signals
        and _evidence_urls(evidence, "multiple_client_ai_work")
    )
    is_ai_agency = (
        _normalized_text(lead.get("segment")) == "ai agency"
        or "ai_services" in signals
    )
    partner_candidate = bool(
        is_ai_agency
        and score >= 90
        and has_multi_client_evidence
        and not reasons
    )

    return {
        "score": score,
        "raw_score": raw_score,
        "eligible": not reasons,
        "partner_candidate": partner_candidate,
        "country_compliance": country_compliance,
        "ineligibility_reasons": reasons,
        "breakdown": breakdown,
        "evidence_json": json.dumps(
            breakdown,
            ensure_ascii=True,
            separators=(",", ":"),
        ),
    }

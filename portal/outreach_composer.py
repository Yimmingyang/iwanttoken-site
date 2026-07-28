from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from typing import Any

import requests


SYSTEM_PROMPT = """Write one concise B2B outreach opener and body using only the supplied evidence.
Do not infer clients, team size, technology, results, location, or needs.
Do not use superlatives. Do not claim official direct access. Return JSON with
subject, opener, and body. If evidence is insufficient, return
{"eligible": false, "reason": "..."}."""

SUBJECT_TEMPLATE = "A DeepSeek option for {company}'s client builds"
TRIAL_CTA = "Reply `test` to receive a USD 5 technical trial."
UNSUBSCRIBE = "Unsubscribe: reply `unsubscribe`."
PARTNER_QUESTION = (
    "Would your agency like a low-cost DeepSeek option across client builds?"
)

FORBIDDEN_PATTERNS = (
    r"\bofficial(?:ly)?\s+(?:direct\s+)?access\b",
    r"\bofficial\s+direct\b",
    r"\bsmartest\b",
    r"\bmost\s+smart\b",
    r"\blowest\s+price\b",
    r"\b(?:\d+(?:\.\d+)?%\s*)?sla\b",
    r"\bservice[- ]level agreement\b",
    r"\bgpt(?:-\d[\w.-]*)?\b",
    r"\bopenai\b",
    r"\bgemini\b",
    r"\bclaude\b",
    r"\bqwen\b",
    r"\b千问\b",
    r"\bcommission\b",
    r"\bresale rights?\b",
    r"\bvolume pricing\b",
    r"\bwhite lab(?:el|eling|elling)\b",
    r"\bcontractual terms?\b",
)

OPENER_FUNCTION_WORDS = frozenset(
    {
        "a",
        "about",
        "and",
        "as",
        "at",
        "based",
        "by",
        "came",
        "company",
        "describes",
        "focus",
        "focuses",
        "for",
        "from",
        "highlight",
        "highlights",
        "i",
        "in",
        "its",
        "mention",
        "mentions",
        "noticed",
        "offers",
        "on",
        "across",
        "provides",
        "read",
        "saw",
        "services",
        "site",
        "the",
        "their",
        "website",
        "with",
        "you",
        "your",
    }
)


class OutreachComposerError(RuntimeError):
    pass


class LLMResponseError(OutreachComposerError):
    pass


class CompositionValidationError(OutreachComposerError):
    pass


def _normalized_text(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()


def _words(value: Any) -> list[str]:
    return re.findall(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)?", str(value or ""))


def _evidence_items(lead: Mapping[str, Any]) -> list[dict[str, str]]:
    raw = lead.get("service_evidence")
    if raw is None:
        raw = lead.get("evidence")
    if raw is None:
        raw = lead.get("service_evidence_json")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return []
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []

    items: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        text = str(
            item.get("text")
            or item.get("snippet")
            or item.get("description")
            or ""
        ).strip()
        if text:
            items.append(
                {
                    "text": text,
                    "url": str(item.get("url") or "").strip(),
                }
            )
    return items


def _legal_footer(postal_address: str) -> str:
    address = str(postal_address or "").strip()
    return f"{UNSUBSCRIBE}\n{address}".rstrip()


def _parse_candidate(candidate: Any) -> dict[str, Any]:
    if isinstance(candidate, str):
        try:
            candidate = json.loads(candidate)
        except json.JSONDecodeError as exc:
            raise CompositionValidationError("malformed_json") from exc
    if not isinstance(candidate, Mapping):
        raise CompositionValidationError("malformed_json")
    if candidate.get("eligible") is False:
        raise CompositionValidationError("model_marked_ineligible")

    required = ("subject", "opener", "body")
    if any(not isinstance(candidate.get(key), str) for key in required):
        raise CompositionValidationError("missing_required_field")
    if any(not candidate[key].strip() for key in required):
        raise CompositionValidationError("missing_required_field")
    return {key: candidate[key].strip() for key in required}


def _validate_prohibited_claims(message: Mapping[str, str]) -> None:
    text = "\n".join(message.values())
    for pattern in FORBIDDEN_PATTERNS:
        if re.search(pattern, text, flags=re.IGNORECASE):
            raise CompositionValidationError("prohibited_claim")


def _validate_evidence_only_opener(
    opener: str,
    lead: Mapping[str, Any],
    evidence: Sequence[Mapping[str, str]],
) -> None:
    company_name = str(lead.get("company_name") or "").strip()
    source_text = " ".join(
        [company_name, *(str(item.get("text") or "") for item in evidence)]
    )
    allowed = set(_normalized_text(source_text).split()) | set(OPENER_FUNCTION_WORDS)
    opener_tokens = set(_normalized_text(opener).split())
    unsupported = {
        token
        for token in opener_tokens
        if token not in allowed and not token.isdigit()
    }
    if unsupported:
        raise CompositionValidationError(
            "unsupported_evidence:" + ",".join(sorted(unsupported))
        )

    protected_names = re.findall(
        r"\b(?:[A-Z][A-Za-z0-9.-]*)(?:\s+[A-Z][A-Za-z0-9.-]*)+\b",
        opener,
    )
    normalized_evidence = _normalized_text(source_text)
    for phrase in protected_names:
        if _normalized_text(phrase) not in normalized_evidence:
            raise CompositionValidationError(
                f"unsupported_evidence:{_normalized_text(phrase)}"
            )


def _validate_evidence_bounded_body(
    message: Mapping[str, str],
    *,
    postal_address: str,
    partner_candidate: bool,
) -> None:
    approved_copy = " ".join(
        (
            message["opener"],
            "We are a China-based API provider offering DeepSeek access "
            "for production evaluation.",
            TRIAL_CTA,
            UNSUBSCRIBE,
            postal_address,
            PARTNER_QUESTION if partner_candidate else "",
        )
    )
    allowed = set(_normalized_text(approved_copy).split()) | set(
        OPENER_FUNCTION_WORDS
    )
    body_tokens = set(_normalized_text(message["body"]).split())
    unsupported = {
        token
        for token in body_tokens
        if token not in allowed and not token.isdigit()
    }
    if unsupported:
        raise CompositionValidationError(
            "unsupported_evidence:" + ",".join(sorted(unsupported))
        )


def validate_composition(
    candidate: Any,
    lead: Mapping[str, Any],
    *,
    postal_address: str,
) -> dict[str, Any]:
    """Validate generated copy before it can be queued for delivery."""
    message = _parse_candidate(candidate)
    evidence = _evidence_items(lead)
    company_name = str(lead.get("company_name") or "").strip()
    if not company_name or not evidence:
        raise CompositionValidationError("insufficient_evidence")

    expected_subject = SUBJECT_TEMPLATE.format(company=company_name)
    if message["subject"] != expected_subject:
        raise CompositionValidationError("subject_mismatch")

    _validate_prohibited_claims(message)
    _validate_evidence_only_opener(message["opener"], lead, evidence)
    if _normalized_text(message["opener"]) not in _normalized_text(message["body"]):
        raise CompositionValidationError("opener_not_in_body")
    _validate_evidence_bounded_body(
        message,
        postal_address=str(postal_address or "").strip(),
        partner_candidate=bool(lead.get("partner_candidate")),
    )

    body_lower = message["body"].casefold()
    if "china-based api provider" not in body_lower:
        raise CompositionValidationError("china_based_provider_missing")
    if "reply `test`" not in body_lower or "usd 5" not in body_lower:
        raise CompositionValidationError("trial_cta_missing")
    if "unsubscribe" not in body_lower:
        raise CompositionValidationError("unsubscribe_missing")

    footer_index = body_lower.find("unsubscribe")
    if len(_words(message["body"][:footer_index])) > 120:
        raise CompositionValidationError("word_limit")

    address = str(postal_address or "").strip()
    if address and address not in message["body"]:
        raise CompositionValidationError("postal_address_missing")

    if bool(lead.get("partner_candidate")):
        if "low-cost deepseek option across client builds" not in body_lower:
            raise CompositionValidationError("partner_copy_required")

    return {
        "eligible": True,
        "subject": message["subject"],
        "opener": message["opener"],
        "body": message["body"],
    }


class OpenAICompatibleClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        session=None,
    ):
        self.base_url = str(base_url or "").rstrip("/")
        self.api_key = str(api_key or "")
        self.model = str(model or "")
        self.session = session or requests.Session()
        if not self.base_url or not self.api_key or not self.model:
            raise ValueError("LLM base URL, API key, and model are required")

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(base_url={self.base_url!r}, "
            f"model={self.model!r}, api_key=<redacted>)"
        )

    @classmethod
    def from_env(cls, *, session=None):
        return cls(
            base_url=os.environ.get("OUTREACH_LLM_BASE_URL", ""),
            api_key=os.environ.get("OUTREACH_LLM_API_KEY", ""),
            model=os.environ.get("OUTREACH_LLM_MODEL", ""),
            session=session,
        )

    def complete(
        self,
        *,
        system_prompt: str,
        user_payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        payload = {
            "model": self.model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": json.dumps(
                        user_payload,
                        ensure_ascii=True,
                        separators=(",", ":"),
                    ),
                },
            ],
        }
        response = self.session.post(
            f"{self.base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=30,
        )
        if response.status_code in {400, 422}:
            compatible_payload = dict(payload)
            compatible_payload.pop("response_format", None)
            response = self.session.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=compatible_payload,
                timeout=30,
            )
        response.raise_for_status()
        try:
            content = response.json()["choices"][0]["message"]["content"]
            parsed = json.loads(content)
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
            raise LLMResponseError("LLM returned malformed JSON") from exc
        if not isinstance(parsed, Mapping):
            raise LLMResponseError("LLM returned a non-object JSON value")
        return dict(parsed)


class OutreachComposer:
    def __init__(
        self,
        *,
        client: OpenAICompatibleClient | None,
        postal_address: str | None = None,
    ):
        self.client = client
        self.postal_address = (
            str(postal_address).strip()
            if postal_address is not None
            else os.environ.get("OUTREACH_POSTAL_ADDRESS", "").strip()
        )

    @classmethod
    def from_env(cls, *, session=None):
        values = (
            os.environ.get("OUTREACH_LLM_BASE_URL", ""),
            os.environ.get("OUTREACH_LLM_API_KEY", ""),
            os.environ.get("OUTREACH_LLM_MODEL", ""),
        )
        if not any(values):
            client = None
        elif not all(values):
            raise ValueError("LLM environment configuration is incomplete")
        else:
            client = OpenAICompatibleClient.from_env(session=session)
        return cls(
            client=client,
            postal_address=os.environ.get("OUTREACH_POSTAL_ADDRESS", ""),
        )

    def compose(self, lead: Mapping[str, Any]) -> dict[str, Any]:
        evidence = _evidence_items(lead)
        if not str(lead.get("company_name") or "").strip() or not evidence:
            return {
                "eligible": False,
                "reason": "insufficient_evidence",
                "source": "fallback",
            }

        if self.client is not None:
            try:
                candidate = self.client.complete(
                    system_prompt=self._system_prompt(lead),
                    user_payload=self._prompt_payload(lead, evidence),
                )
                result = validate_composition(
                    candidate,
                    lead,
                    postal_address=self.postal_address,
                )
                return {**result, "source": "llm"}
            except (requests.RequestException, OutreachComposerError, ValueError):
                pass

        fallback = self._fallback(lead, evidence)
        result = validate_composition(
            fallback,
            lead,
            postal_address=self.postal_address,
        )
        return {**result, "source": "fallback"}

    def _system_prompt(self, lead: Mapping[str, Any]) -> str:
        if not bool(lead.get("partner_candidate")):
            return SYSTEM_PROMPT
        return (
            f"{SYSTEM_PROMPT}\n"
            "This is a partner candidate. Ask whether the agency wants a "
            "low-cost DeepSeek option across client builds. Do not promise "
            "commission, resale rights, volume pricing, white labeling, or "
            "contractual terms."
        )

    def _prompt_payload(
        self,
        lead: Mapping[str, Any],
        evidence: Sequence[Mapping[str, str]],
    ) -> dict[str, Any]:
        return {
            "company_name": str(lead.get("company_name") or "").strip(),
            "partner_candidate": bool(lead.get("partner_candidate")),
            "evidence": [
                {"text": item["text"], "url": item["url"]}
                for item in evidence
            ],
            "required_subject": SUBJECT_TEMPLATE.format(
                company=str(lead.get("company_name") or "").strip()
            ),
            "required_facts": [
                "China-based API provider",
                "DeepSeek",
                "Reply test for a USD 5 technical trial",
                "unsubscribe",
            ],
        }

    def _fallback(
        self,
        lead: Mapping[str, Any],
        evidence: Sequence[Mapping[str, str]],
    ) -> dict[str, str]:
        company = str(lead.get("company_name") or "").strip()
        evidence_text = str(evidence[0]["text"]).strip().rstrip(".")
        contains_prohibited_term = any(
            re.search(pattern, evidence_text, flags=re.IGNORECASE)
            for pattern in FORBIDDEN_PATTERNS
        )
        if contains_prohibited_term:
            opener = f"I came across {company}."
        else:
            excerpt = " ".join(_words(evidence_text)[:24])
            opener = f"I noticed {company} describes {excerpt}."
        if bool(lead.get("partner_candidate")):
            offer = (
                "We are a China-based API provider. "
                f"{PARTNER_QUESTION} {TRIAL_CTA}"
            )
        else:
            offer = (
                "We are a China-based API provider offering DeepSeek access "
                f"for production evaluation. {TRIAL_CTA}"
            )
        return {
            "subject": SUBJECT_TEMPLATE.format(company=company),
            "opener": opener,
            "body": (
                f"{opener}\n\n{offer}\n\n"
                f"{_legal_footer(self.postal_address)}"
            ).rstrip(),
        }

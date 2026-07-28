from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from outreach_store import OutreachStore


UTC = timezone.utc
SUBJECT_TEMPLATE = "A DeepSeek option for {company}'s client builds"
VALID_CANADA_CONSENT_BASES = frozenset(
    {
        "conspicuous_publication",
        "express_consent",
        "existing_business_relationship",
    }
)
BLOCKED_LEAD_STATUSES = frozenset(
    {"bounced", "complained", "replied", "suppressed", "unsubscribed"}
)
COUNTRY_TIMEZONES = {
    "US": "America/New_York",
    "UNITED STATES": "America/New_York",
    "USA": "America/New_York",
    "CA": "America/Toronto",
    "CANADA": "America/Toronto",
    "GB": "Europe/London",
    "UK": "Europe/London",
    "UNITED KINGDOM": "Europe/London",
    "IE": "Europe/Dublin",
    "IRELAND": "Europe/Dublin",
    "AU": "Australia/Sydney",
    "AUSTRALIA": "Australia/Sydney",
    "NZ": "Pacific/Auckland",
    "NEW ZEALAND": "Pacific/Auckland",
    "SG": "Asia/Singapore",
    "SINGAPORE": "Asia/Singapore",
}


class ComplianceError(RuntimeError):
    pass


@dataclass(frozen=True)
class MailerConfig:
    legal_business_name: str = ""
    physical_postal_address: str = ""
    daily_limit: int = 10
    send_mode: str = "dry_run"
    holidays: frozenset[str | date] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if int(self.daily_limit) < 1 or int(self.daily_limit) > 10:
            raise ValueError("daily_limit must be between 1 and 10")
        if self.send_mode not in {"dry_run", "live"}:
            raise ValueError("send_mode must be dry_run or live")

    @classmethod
    def from_env(cls) -> "MailerConfig":
        raw_holidays = os.environ.get("OUTREACH_HOLIDAYS", "")
        holidays = frozenset(
            value.strip() for value in raw_holidays.split(",") if value.strip()
        )
        return cls(
            legal_business_name=os.environ.get(
                "OUTREACH_LEGAL_BUSINESS_NAME", ""
            ).strip(),
            physical_postal_address=os.environ.get(
                "OUTREACH_PHYSICAL_POSTAL_ADDRESS", ""
            ).strip(),
            daily_limit=int(os.environ.get("OUTREACH_DAILY_LIMIT", "10")),
            send_mode=os.environ.get(
                "OUTREACH_SEND_MODE", "dry_run"
            ).strip(),
            holidays=holidays,
        )


def _utc_datetime(value: int | datetime) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError("datetime must be timezone-aware")
        return value.astimezone(UTC)
    return datetime.fromtimestamp(int(value), UTC)


def _timestamp(value: int | datetime) -> int:
    return int(_utc_datetime(value).timestamp())


def _is_holiday(value: date, holidays: frozenset[str | date]) -> bool:
    return value in holidays or value.isoformat() in holidays


def _allowed_day(value: date, holidays: frozenset[str | date]) -> bool:
    return value.weekday() in {1, 2, 3} and not _is_holiday(value, holidays)


def _next_allowed_date(
    value: date,
    holidays: frozenset[str | date],
    *,
    include_current: bool,
) -> date:
    candidate = value if include_current else value + timedelta(days=1)
    while not _allowed_day(candidate, holidays):
        candidate += timedelta(days=1)
    return candidate


def _interval_minutes(index: int) -> int:
    return 17 + ((index * 13) % 27)


def next_send_slot(
    after: datetime,
    timezone_name: str,
    *,
    sequence: int = 0,
    holidays: frozenset[str | date] = frozenset(),
) -> datetime:
    zone = ZoneInfo(timezone_name)
    local = _utc_datetime(after).astimezone(zone)
    opening = time(9, 30)
    closing = time(15, 30)

    if _allowed_day(local.date(), holidays) and local.time() <= closing:
        if local.time() < opening:
            base = datetime.combine(local.date(), opening, zone)
        else:
            base = local.replace(second=0, microsecond=0)
    else:
        target = _next_allowed_date(
            local.date(), holidays, include_current=False
        )
        base = datetime.combine(target, opening, zone)

    offset = sum(_interval_minutes(index) for index in range(1, sequence + 1))
    candidate = base + timedelta(minutes=offset)
    if candidate.time() > closing:
        target = _next_allowed_date(
            candidate.date(), holidays, include_current=False
        )
        candidate = datetime.combine(target, opening, zone)
    return candidate.astimezone(UTC)


def _local_day_bounds(
    value: datetime,
    timezone_name: str,
) -> tuple[int, int]:
    zone = ZoneInfo(timezone_name)
    local = _utc_datetime(value).astimezone(zone)
    start = datetime.combine(local.date(), time.min, zone)
    end = start + timedelta(days=1)
    return int(start.timestamp()), int(end.timestamp())


def _country(lead: Mapping[str, Any]) -> str:
    return str(lead.get("country") or "").strip().upper()


def _recipient_timezone(lead: Mapping[str, Any]) -> str:
    explicit = str(
        lead.get("recipient_timezone") or lead.get("timezone") or ""
    ).strip()
    timezone_name = explicit or COUNTRY_TIMEZONES.get(_country(lead), "")
    if not timezone_name:
        raise ComplianceError("recipient_timezone_missing")
    try:
        ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ComplianceError("recipient_timezone_invalid") from exc
    return timezone_name


def _first_name(lead: Mapping[str, Any]) -> str:
    value = str(lead.get("contact_name") or "").strip()
    return value.split()[0] if value else "there"


def _legal_footer(config: MailerConfig) -> str:
    if not config.legal_business_name.strip():
        raise ComplianceError("legal_business_name_missing")
    if not config.physical_postal_address.strip():
        raise ComplianceError("physical_postal_address_missing")
    return (
        f"This is a business solicitation from "
        f"{config.legal_business_name.strip()}.\n"
        f"{config.physical_postal_address.strip()}\n"
        'If this is not relevant, reply "unsubscribe" and I won\'t '
        "contact you again."
    )


def _approved_initial(lead: Mapping[str, Any], config: MailerConfig) -> tuple[str, str]:
    company = str(lead.get("company_name") or "").strip()
    service = str(lead.get("fit_reason") or "").strip()
    if not company:
        raise ComplianceError("company_name_missing")
    if not service:
        raise ComplianceError("service_evidence_missing")
    subject = SUBJECT_TEMPLATE.format(company=company)
    body = (
        f"Hi {_first_name(lead)},\n\n"
        f"I noticed {company} works on {service}.\n\n"
        "We are a China-based API provider helping international teams "
        "access DeepSeek, one of China's most capable AI models, at highly "
        "competitive pricing.\n\n"
        "Our service works with OpenAI-style SDKs and includes private API "
        "keys, clear usage visibility, and simple prepaid billing.\n\n"
        'I can add a $5 technical trial for your team. Reply with "test" '
        "and I'll send a single-use access link.\n\n"
        "Best,\n"
        "Yang\n"
        "Founder, iwanttoken\n"
        "iwanttoken.online\n\n"
        f"{_legal_footer(config)}"
    )
    lowered = body.casefold()
    if "smartest" in lowered or "lowest price" in lowered:
        raise ComplianceError("prohibited_claim")
    return subject, body


def _follow_up_body(
    lead: Mapping[str, Any],
    kind: str,
    config: MailerConfig,
) -> str:
    if kind == "followup_day3":
        message = (
            f"Hi {_first_name(lead)},\n\n"
            "Just following up in case a DeepSeek API option would be useful "
            'for an upcoming client build. Reply with "test" and I can send '
            "a single-use USD 5 technical trial.\n\n"
        )
    elif kind == "followup_day7":
        message = (
            f"Hi {_first_name(lead)},\n\n"
            "One final note from me. If your team wants to evaluate a "
            'DeepSeek API for client work, reply with "test" and I will send '
            "a single-use USD 5 technical trial.\n\n"
        )
    else:
        raise ValueError("unsupported follow-up kind")
    return (
        f"{message}Best,\nYang\nFounder, iwanttoken\n"
        f"iwanttoken.online\n\n{_legal_footer(config)}"
    )


def _has_complete_legal_copy(
    message: Mapping[str, Any],
    lead: Mapping[str, Any],
    config: MailerConfig,
) -> bool:
    body = str(message.get("body_text") or "")
    required = (
        f"This is a business solicitation from "
        f"{config.legal_business_name.strip()}.",
        config.physical_postal_address.strip(),
        'reply "unsubscribe"',
    )
    if any(not value or value not in body for value in required):
        return False
    if message.get("kind") == "initial":
        expected_subject = SUBJECT_TEMPLATE.format(
            company=str(lead.get("company_name") or "").strip()
        )
        if message.get("subject") != expected_subject:
            return False
    lowered = body.casefold()
    return "smartest" not in lowered and "lowest price" not in lowered


class OutreachMailer:
    def __init__(
        self,
        store: OutreachStore,
        graph_client: Any,
        config: MailerConfig | None = None,
    ):
        self.store = store
        self.graph = graph_client
        self.config = config or MailerConfig.from_env()

    def _validate_lead(
        self,
        lead: Mapping[str, Any],
        *,
        follow_up: bool = False,
    ) -> None:
        if int(lead.get("score") or 0) < 75:
            raise ComplianceError("score_below_75")
        email = str(lead.get("contact_email") or "").strip()
        domain = str(lead.get("domain") or "").strip()
        if not email:
            raise ComplianceError("contact_email_missing")
        if self.store.is_suppressed(email, domain):
            raise ComplianceError("suppressed")
        if str(lead.get("suppression_reason") or "").strip():
            raise ComplianceError("suppressed")
        if str(lead.get("status") or "").strip().lower() in BLOCKED_LEAD_STATUSES:
            raise ComplianceError("lead_status_blocked")
        country = _country(lead)
        if country in {"CA", "CANADA"} and str(
            lead.get("consent_basis") or ""
        ).strip() not in VALID_CANADA_CONSENT_BASES:
            raise ComplianceError("canada_consent_basis_invalid")
        _recipient_timezone(lead)
        _legal_footer(self.config)
        if follow_up and self.store.lead_has_reply(int(lead["id"])):
            raise ComplianceError("lead_replied")

    def queue_initial(self, lead_id: int, *, now: int | datetime) -> int:
        lead = self.store.get_lead(lead_id)
        if lead is None:
            raise ComplianceError("lead_not_found")
        self._validate_lead(lead)
        if self.store.has_active_contact_for_domain(lead["domain"]):
            raise ComplianceError("active_contact_exists")

        timezone_name = _recipient_timezone(lead)
        base = next_send_slot(
            _utc_datetime(now),
            timezone_name,
            holidays=self.config.holidays,
        )
        start, end = _local_day_bounds(base, timezone_name)
        count = self.store.count_initial_scheduled_between(start, end)
        if count >= self.config.daily_limit:
            raise ComplianceError("daily_limit_reached")
        scheduled = next_send_slot(
            _utc_datetime(now),
            timezone_name,
            sequence=count,
            holidays=self.config.holidays,
        )
        subject, body = _approved_initial(lead, self.config)
        return self.store.queue_message(
            lead_id=lead_id,
            kind="initial",
            subject=subject,
            body_text=body,
            scheduled_at=int(scheduled.timestamp()),
        )

    def queue_follow_up(
        self,
        lead_id: int,
        kind: str,
        *,
        anchor_at: int | datetime,
    ) -> int | bool:
        if kind not in {"followup_day3", "followup_day7"}:
            raise ValueError("follow-up must be Day 3 or Day 7")
        lead = self.store.get_lead(lead_id)
        if lead is None:
            return False
        try:
            self._validate_lead(lead, follow_up=True)
        except ComplianceError:
            return False
        if self.store.get_message_for_lead_kind(lead_id, kind):
            return False
        day = 3 if kind == "followup_day3" else 7
        target = _utc_datetime(anchor_at) + timedelta(days=day)
        scheduled = next_send_slot(
            target,
            _recipient_timezone(lead),
            holidays=self.config.holidays,
        )
        return self.store.queue_message(
            lead_id=lead_id,
            kind=kind,
            subject=SUBJECT_TEMPLATE.format(company=lead["company_name"]),
            body_text=_follow_up_body(lead, kind, self.config),
            scheduled_at=int(scheduled.timestamp()),
        )

    def _is_current_send_window(
        self,
        lead: Mapping[str, Any],
        now: int | datetime,
    ) -> bool:
        zone = ZoneInfo(_recipient_timezone(lead))
        local = _utc_datetime(now).astimezone(zone)
        return (
            _allowed_day(local.date(), self.config.holidays)
            and time(9, 30) <= local.time() <= time(15, 30)
        )

    def _block_reason(
        self,
        message: Mapping[str, Any],
        lead: Mapping[str, Any],
        now: int | datetime,
    ) -> str:
        if self.store.get_setting("sending_paused", "0") == "1":
            return "sending_paused"
        try:
            self._validate_lead(
                lead,
                follow_up=str(message["kind"]).startswith("followup_"),
            )
        except ComplianceError as exc:
            return str(exc)
        if not _has_complete_legal_copy(message, lead, self.config):
            return "legal_copy_invalid"
        if not self._is_current_send_window(lead, now):
            return "outside_send_window"
        if message["kind"] == "initial":
            start, end = _local_day_bounds(
                _utc_datetime(now), _recipient_timezone(lead)
            )
            if self.store.count_initial_sent_between(start, end) >= (
                self.config.daily_limit
            ):
                return "daily_limit_reached"
        return ""

    def process_due(
        self,
        *,
        now: int | datetime,
        limit: int = 100,
    ) -> dict[str, int]:
        result = {"dry_run": 0, "sent": 0, "blocked": 0, "failed": 0}
        claimed = self.store.claim_due_messages(_timestamp(now), limit)
        for message in claimed:
            lead = self.store.get_lead(int(message["lead_id"]))
            if lead is None:
                self.store.set_message_status(
                    message["id"], "sending", "blocked", error="lead_not_found"
                )
                result["blocked"] += 1
                continue
            reason = self._block_reason(message, lead, now)
            if reason:
                self.store.set_message_status(
                    message["id"], "sending", "blocked", error=reason
                )
                result["blocked"] += 1
                continue
            if self.config.send_mode == "dry_run":
                self.store.set_message_status(
                    message["id"], "sending", "dry_run"
                )
                result["dry_run"] += 1
                continue
            try:
                self.send_claimed(message, now=now)
            except Exception as exc:
                # Keep "sending" and any persisted Graph ID for safe retry.
                with_error = str(exc)[:500]
                self.store.set_message_error(message["id"], with_error)
                result["failed"] += 1
            else:
                result["sent"] += 1
        return result

    def send_claimed(
        self,
        message: Mapping[str, Any],
        *,
        now: int | datetime,
    ) -> None:
        if self.config.send_mode != "live":
            raise ComplianceError("live_send_disabled")
        if self.graph is None:
            raise ComplianceError("outlook_graph_not_configured")
        current = self.store.get_message(int(message["id"]))
        if current is None or current["status"] != "sending":
            raise ComplianceError("message_not_claimed")
        lead = self.store.get_lead(int(current["lead_id"]))
        if lead is None:
            raise ComplianceError("lead_not_found")
        reason = self._block_reason(current, lead, now)
        if reason:
            self.store.set_message_status(
                current["id"], "sending", "blocked", error=reason
            )
            raise ComplianceError(reason)

        graph_message_id = str(current["graph_message_id"] or "")
        conversation_id = str(current["conversation_id"] or "")
        if graph_message_id:
            draft = self.graph.get_message(graph_message_id)
            conversation_id = str(
                draft.get("conversationId") or conversation_id
            )
            if draft.get("isDraft") is False:
                self._mark_sent_and_follow_up(
                    current,
                    graph_message_id,
                    conversation_id,
                    now,
                )
                return
        else:
            draft = self.graph.create_draft(
                lead["contact_email"],
                current["subject"],
                current["body_text"],
                current["body_html"],
                headers={
                    "X-IWantToken-Lead-ID": str(lead["id"]),
                    "X-IWantToken-Message-ID": str(current["id"]),
                },
            )
            graph_message_id = str(draft.get("id") or "")
            conversation_id = str(draft.get("conversationId") or "")
            if not graph_message_id:
                raise RuntimeError("Microsoft Graph draft did not return an id")
            if not self.store.persist_graph_draft(
                current["id"],
                graph_message_id=graph_message_id,
                conversation_id=conversation_id,
            ):
                raise RuntimeError("could not persist Microsoft Graph draft id")

        self.graph.send_draft(graph_message_id)
        self._mark_sent_and_follow_up(
            current,
            graph_message_id,
            conversation_id,
            now,
        )

    def _mark_sent_and_follow_up(
        self,
        message: Mapping[str, Any],
        graph_message_id: str,
        conversation_id: str,
        now: int | datetime,
    ) -> None:
        sent_at = _timestamp(now)
        if not self.store.mark_message_sent(
            message["id"],
            graph_message_id=graph_message_id,
            conversation_id=conversation_id,
            sent_at=sent_at,
        ):
            raise RuntimeError("message status changed before send completion")
        if message["kind"] == "initial":
            self.queue_follow_up(
                message["lead_id"],
                "followup_day3",
                anchor_at=sent_at,
            )
        elif message["kind"] == "followup_day3":
            initial = self.store.get_message_for_lead_kind(
                message["lead_id"], "initial"
            )
            anchor = int(initial["sent_at"]) if initial else sent_at
            self.queue_follow_up(
                message["lead_id"],
                "followup_day7",
                anchor_at=anchor,
            )

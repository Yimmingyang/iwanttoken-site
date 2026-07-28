from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping
from urllib.parse import urlencode


ALLOWED_CLASSIFICATIONS = {
    "positive_trial",
    "partnership_interest",
    "negative",
    "out_of_office",
    "delivery_failure",
    "complaint",
    "manual_review",
}
LLM_AUTO_ACTION_CONFIDENCE = 0.92
DEFAULT_CURSOR = "1970-01-01T00:00:00Z"


@dataclass(frozen=True)
class ReplyClassification:
    classification: str
    confidence: float
    reason: str
    deterministic: bool


def classify_reply(
    graph_message: Mapping[str, Any],
    llm_classifier: Callable[[dict[str, str]], Mapping[str, Any]] | None = None,
) -> ReplyClassification:
    subject = str(graph_message.get("subject") or "")
    body = _message_body(graph_message)
    sender = _sender_email(graph_message)
    headers = _headers(graph_message)
    text = _normalize_text(f"{subject}\n{body}")
    normalized_body = _normalize_text(body)

    deterministic = _deterministic_classification(
        text=text,
        normalized_body=normalized_body,
        sender=sender,
        headers=headers,
    )
    if deterministic is not None:
        classification, reason = deterministic
        return ReplyClassification(classification, 1.0, reason, True)

    if llm_classifier is None:
        return ReplyClassification(
            "manual_review",
            0.0,
            "No deterministic reply rule matched.",
            True,
        )

    try:
        raw = llm_classifier(
            {
                "subject": subject.strip(),
                "body": body.strip(),
                "sender": sender,
            }
        )
        classification = str(raw.get("classification", "")).strip()
        confidence = float(raw.get("confidence", 0.0))
        reason = str(raw.get("reason", "")).strip()
    except (AttributeError, TypeError, ValueError):
        return ReplyClassification(
            "manual_review",
            0.0,
            "The reply classifier returned an invalid result.",
            False,
        )

    if classification not in ALLOWED_CLASSIFICATIONS:
        return ReplyClassification(
            "manual_review",
            confidence,
            "The reply classifier returned an unsupported classification.",
            False,
        )
    if confidence < LLM_AUTO_ACTION_CONFIDENCE:
        return ReplyClassification(
            "manual_review",
            confidence,
            reason or "Classifier confidence was below the automatic-action threshold.",
            False,
        )
    return ReplyClassification(
        classification,
        min(max(confidence, 0.0), 1.0),
        reason or "High-confidence reply classification.",
        False,
    )


def compose_trial_reply(first_name: str, email: str, trial_url: str) -> str:
    greeting_name = first_name.strip() or "there"
    return (
        f"Hi {greeting_name},\n\n"
        "Thanks for the interest. Here is your single-use $5 technical trial:\n"
        f"{trial_url}\n\n"
        f"It is tied to {_mask_email(email)} and expires in 14 days. "
        "After registration, you\n"
        "can create a private API key and use:\n\n"
        "Base URL: https://api.iwanttoken.online/v1\n"
        "Model: deepseek-v4-flash\n\n"
        "Best,\n"
        "Yang"
    )


class ReplyProcessor:
    def __init__(
        self,
        *,
        store,
        graph,
        trial_service,
        llm_classifier: Callable[[dict[str, str]], Mapping[str, Any]] | None = None,
        trial_page_url: str = "https://iwanttoken.online/b2b/trial",
    ):
        self.store = store
        self.graph = graph
        self.trial_service = trial_service
        self.llm_classifier = llm_classifier
        self.trial_page_url = trial_page_url

    def poll(self, top: int = 50) -> dict[str, int]:
        cursor_time = self.store.get_setting(
            "reply_cursor_received_at",
            DEFAULT_CURSOR,
        )
        cursor_id = self.store.get_setting("reply_cursor_message_id", "")
        messages = self.graph.list_inbox_since(cursor_time, top=top)
        ordered = sorted(messages, key=_message_cursor)
        result = {"processed": 0, "skipped": 0, "errors": 0}

        for graph_message in ordered:
            message_time, message_id = _message_cursor(graph_message)
            if (message_time, message_id) <= (cursor_time, cursor_id):
                result["skipped"] += 1
                continue

            try:
                outcome = self._process_message(graph_message)
            except Exception:
                result["errors"] += 1
                if not self._reply_exists(message_id):
                    break
            else:
                result[outcome] += 1

            self._save_cursor(message_time, message_id)
            cursor_time, cursor_id = message_time, message_id

        return result

    def _process_message(self, graph_message: Mapping[str, Any]) -> str:
        message_id = str(graph_message.get("id") or "").strip()
        if not message_id:
            return "skipped"
        if self._reply_exists(message_id):
            return "skipped"

        lead = self._find_lead(graph_message)
        if lead is None:
            return "skipped"

        classification = classify_reply(
            graph_message,
            llm_classifier=self.llm_classifier,
        )
        self.apply_classification(
            lead=lead,
            graph_message=graph_message,
            classification=classification,
        )
        return "processed"

    def apply_classification(
        self,
        *,
        lead: Mapping[str, Any],
        graph_message: Mapping[str, Any],
        classification: ReplyClassification,
    ) -> None:
        message_id = str(graph_message.get("id") or "").strip()
        sender = _sender_email(graph_message)
        received_at = _parse_graph_time(
            str(graph_message.get("receivedDateTime") or DEFAULT_CURSOR)
        )
        action_status = (
            "manual_review"
            if classification.classification
            in {"manual_review", "partnership_interest"}
            else "pending"
        )
        manual_reason = (
            classification.reason if action_status == "manual_review" else ""
        )

        self.store.record_reply(
            lead_id=int(lead["id"]),
            graph_message_id=message_id,
            conversation_id=str(graph_message.get("conversationId") or ""),
            sender_email=sender,
            subject=str(graph_message.get("subject") or "")[:500],
            body_excerpt=_message_body(graph_message)[:2000],
            classification=classification.classification,
            action_status=action_status,
            manual_reason=manual_reason,
            received_at=received_at,
        )

        kind = classification.classification
        if kind == "negative":
            self.store.add_suppression(
                email=sender,
                domain="",
                reason="negative_reply",
                source="recipient_reply",
            )
            self._mark_lead(int(lead["id"]), "suppressed", "negative_reply")
            self._set_action_status(message_id, "completed")
            return

        if kind == "delivery_failure":
            recipient = str(lead.get("contact_email") or "")
            self.store.add_suppression(
                email=recipient,
                domain="",
                reason="hard_bounce",
                source="delivery_failure_reply",
            )
            self.store.set_setting("last_hard_bounce_at", str(received_at))
            self._mark_lead(int(lead["id"]), "bounced", "hard_bounce")
            self._set_action_status(message_id, "completed")
            return

        if kind == "complaint":
            domain = str(lead.get("domain") or _email_domain(sender))
            self.store.add_suppression(
                email=sender,
                domain=domain,
                reason="recipient_complaint",
                source="recipient_reply",
            )
            self.store.set_setting("last_complaint_at", str(received_at))
            self.store.set_setting("pause_reason", "recipient_complaint")
            self.store.set_setting("sending_paused", "1")
            self._mark_lead(int(lead["id"]), "complained", "recipient_complaint")
            self._set_action_status(message_id, "completed")
            return

        if kind in {"manual_review", "partnership_interest"}:
            return

        if kind == "out_of_office":
            self._set_action_status(message_id, "completed")
            return

        if kind == "positive_trial":
            code = self.trial_service.issue(int(lead["id"]), sender)
            trial_url = f"{self.trial_page_url}?{urlencode({'code': code})}"
            reply_text = compose_trial_reply(
                first_name=_first_name(str(lead.get("contact_name") or "")),
                email=sender,
                trial_url=trial_url,
            )
            self._set_action_status(message_id, "reply_reserved")
            try:
                self.graph.reply(message_id, reply_text)
            except Exception:
                self._set_action_status(message_id, "reply_outcome_unknown")
                raise
            self._set_action_status(message_id, "completed")
            return

        self._set_action_status(message_id, "manual_review")

    def _find_lead(
        self,
        graph_message: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        conversation_id = str(graph_message.get("conversationId") or "").strip()
        if not conversation_id or not hasattr(self.store, "_connect"):
            return None
        with self.store._connect() as con:
            row = con.execute(
                """
                select l.*
                from outreach_messages m
                join outreach_leads l on l.id = m.lead_id
                where m.conversation_id = ? and m.status = 'sent'
                order by m.sent_at desc, m.id desc
                limit 1
                """,
                (conversation_id,),
            ).fetchone()
        return dict(row) if row else None

    def _reply_exists(self, graph_message_id: str) -> bool:
        if not graph_message_id or not hasattr(self.store, "_connect"):
            return False
        with self.store._connect() as con:
            row = con.execute(
                """
                select 1 from outreach_replies
                where graph_message_id = ?
                limit 1
                """,
                (graph_message_id,),
            ).fetchone()
        return row is not None

    def _set_action_status(self, graph_message_id: str, status: str) -> None:
        if not hasattr(self.store, "_connect"):
            return
        with self.store._connect() as con:
            con.execute(
                """
                update outreach_replies
                set action_status = ?
                where graph_message_id = ?
                """,
                (status, graph_message_id),
            )

    def _mark_lead(self, lead_id: int, status: str, reason: str) -> None:
        if not hasattr(self.store, "_connect"):
            return
        with self.store._connect() as con:
            con.execute(
                """
                update outreach_leads
                set status = ?, suppression_reason = ?, updated_at = ?
                where id = ?
                """,
                (status, reason, int(datetime.now(timezone.utc).timestamp()), lead_id),
            )

    def _save_cursor(self, received_at: str, graph_message_id: str) -> None:
        self.store.set_setting("reply_cursor_received_at", received_at)
        self.store.set_setting("reply_cursor_message_id", graph_message_id)


def _deterministic_classification(
    *,
    text: str,
    normalized_body: str,
    sender: str,
    headers: Mapping[str, str],
) -> tuple[str, str] | None:
    if _is_delivery_failure(text, sender):
        return "delivery_failure", "Postmaster or non-delivery report detected."
    if _is_out_of_office(text, headers):
        return "out_of_office", "Automatic out-of-office response detected."
    if _contains_any(
        text,
        (
            "reporting this unsolicited email as spam",
            "reported this email as spam",
            "report this email as spam",
            "spam complaint",
            "report abuse",
            "stop spamming me",
        ),
    ):
        return "complaint", "Explicit recipient spam or abuse complaint."
    if _contains_any(
        text,
        (
            "unsubscribe",
            "remove me",
            "not interested",
            "take me off",
            "stop emailing",
            "stop contacting",
            "do not contact",
        ),
    ):
        return "negative", "Explicit opt-out or negative response."
    if _contains_any(
        text,
        (
            "resell",
            "reseller",
            "partnership",
            "partner program",
            "white label",
            "many client accounts",
            "across our clients",
        ),
    ):
        return "partnership_interest", "Partnership or multi-client interest."
    if _contains_any(
        text,
        (
            "contract",
            " dpa ",
            "data processing agreement",
            "security review",
            " sla ",
            "service level agreement",
            "bulk discount",
            "custom model",
        ),
    ):
        return "manual_review", "Commercial, legal, or technical review requested."
    if normalized_body in {"test", "interested"} or _contains_any(
        text,
        (
            "send details",
            "send me details",
            "send the trial",
            "try the api",
            "technical trial",
        ),
    ):
        return "positive_trial", "Explicit request for details or a trial."
    return None


def _is_delivery_failure(text: str, sender: str) -> bool:
    sender_local = sender.partition("@")[0]
    return (
        sender_local in {"postmaster", "mailer-daemon"}
        or _contains_any(
            text,
            (
                "undeliverable",
                "delivery status notification failure",
                "delivery has failed",
                "non delivery report",
                "recipient address was rejected",
            ),
        )
    )


def _is_out_of_office(text: str, headers: Mapping[str, str]) -> bool:
    auto_submitted = headers.get("auto-submitted", "").casefold()
    if auto_submitted and auto_submitted != "no":
        return True
    if any(
        name in headers
        for name in ("x-autoreply", "x-autorespond", "x-auto-response-suppress")
    ):
        return True
    return _contains_any(
        text,
        (
            "out of office",
            "automatic reply",
            "auto reply",
            "away from the office",
            "currently away",
        ),
    )


def _contains_any(text: str, phrases: tuple[str, ...]) -> bool:
    padded = f" {text} "
    return any(phrase in padded for phrase in phrases)


def _message_body(graph_message: Mapping[str, Any]) -> str:
    body = graph_message.get("body")
    if isinstance(body, Mapping):
        content = str(body.get("content") or "")
    else:
        content = str(graph_message.get("bodyPreview") or "")
    if "<" in content and ">" in content:
        content = re.sub(r"<[^>]+>", " ", content)
        content = html.unescape(content)
    return content or str(graph_message.get("bodyPreview") or "")


def _sender_email(graph_message: Mapping[str, Any]) -> str:
    sender = graph_message.get("from")
    if not isinstance(sender, Mapping):
        return ""
    email_address = sender.get("emailAddress")
    if not isinstance(email_address, Mapping):
        return ""
    return str(email_address.get("address") or "").strip().casefold()


def _headers(graph_message: Mapping[str, Any]) -> dict[str, str]:
    headers: dict[str, str] = {}
    raw_headers = graph_message.get("internetMessageHeaders")
    if not isinstance(raw_headers, list):
        return headers
    for item in raw_headers:
        if isinstance(item, Mapping):
            name = str(item.get("name") or "").strip().casefold()
            if name:
                headers[name] = str(item.get("value") or "").strip()
    return headers


def _normalize_text(value: str) -> str:
    value = html.unescape(value).casefold()
    value = re.sub(r"[\W_]+", " ", value, flags=re.UNICODE)
    return re.sub(r"\s+", " ", value).strip()


def _message_cursor(graph_message: Mapping[str, Any]) -> tuple[str, str]:
    return (
        str(graph_message.get("receivedDateTime") or DEFAULT_CURSOR),
        str(graph_message.get("id") or ""),
    )


def _parse_graph_time(value: str) -> int:
    normalized = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return 0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


def _email_domain(email: str) -> str:
    return email.rpartition("@")[2].strip().casefold()


def _mask_email(email: str) -> str:
    local, separator, domain = email.partition("@")
    if not separator:
        return "***"
    visible = local[:1] if local else ""
    return f"{visible}***@{domain}"


def _first_name(contact_name: str) -> str:
    return contact_name.strip().split(maxsplit=1)[0] if contact_name.strip() else "there"

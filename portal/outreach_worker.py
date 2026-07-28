from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

import requests

from brave_search import BraveSearchClient
from lead_discovery import LeadDiscoveryError, PublicEvidenceCollector
from lead_scoring import score_lead
from outlook_graph import GraphClient
from outreach_composer import OutreachComposer
from outreach_mailer import ComplianceError, MailerConfig, OutreachMailer
from outreach_replies import ReplyProcessor
from outreach_store import OutreachStore, init_outreach_db
from outreach_trial import OutreachTrialService, PostgresTrialCreditor


THIRTY_DAYS_SECONDS = 30 * 24 * 60 * 60
DEFAULT_QUERIES = (
    ("AI automation agency client solutions", "us"),
    ("LLM integration agency software development", "us"),
    ("generative AI development studio", "ca"),
    ("AI automation agency client solutions", "gb"),
    ("LLM application development agency", "au"),
)
DISCOVERY_SIGNAL_MAP = {
    "ai automation": "ai_services",
    "generative ai": "ai_services",
    "ai agent": "ai_services",
    "chatbot development": "ai_services",
    "openai integration": "llm_integration",
    "llm application": "llm_integration",
}


@dataclass(frozen=True)
class DependencyHealth:
    mailbox: bool
    portal: bool
    upstream: bool
    details: Mapping[str, str] | None = None

    @property
    def healthy(self) -> bool:
        return self.mailbox and self.portal and self.upstream

    @property
    def failures(self) -> list[str]:
        return [
            name
            for name in ("mailbox", "portal", "upstream")
            if not bool(getattr(self, name))
        ]


@dataclass(frozen=True)
class WorkerConfig:
    mode: str = "dry-run"
    daily_limit: int = 10
    legal_business_name: str = ""
    physical_postal_address: str = ""

    def __post_init__(self) -> None:
        if self.mode not in {"dry-run", "production"}:
            raise ValueError("mode must be dry-run or production")
        if not 1 <= int(self.daily_limit) <= 10:
            raise ValueError("daily_limit must be between 1 and 10")

    @classmethod
    def from_env(cls, requested_mode: str) -> "WorkerConfig":
        env_mode = os.environ.get("OUTREACH_SEND_MODE", "dry_run").strip()
        mode = resolve_runtime_mode(requested_mode, env_mode, paused=False)
        if mode == "paused":
            mode = "dry-run"
        return cls(
            mode=mode,
            daily_limit=int(os.environ.get("OUTREACH_DAILY_LIMIT", "10")),
            legal_business_name=os.environ.get(
                "OUTREACH_LEGAL_BUSINESS_NAME", ""
            ).strip(),
            physical_postal_address=os.environ.get(
                "OUTREACH_PHYSICAL_POSTAL_ADDRESS", ""
            ).strip(),
        )


def resolve_runtime_mode(
    requested_mode: str,
    environment_mode: str,
    *,
    paused: bool,
) -> str:
    if paused:
        return "paused"
    requested = str(requested_mode).strip().replace("_", "-")
    configured = str(environment_mode).strip().lower().replace("-", "_")
    if requested == "production" and configured == "live":
        return "production"
    return "dry-run"


class RuntimeHealthChecker:
    def __init__(
        self,
        *,
        graph: Any,
        portal_url: str,
        upstream_url: str,
        session: Any = None,
    ):
        self.graph = graph
        self.portal_url = portal_url
        self.upstream_url = upstream_url
        self.session = session or requests.Session()

    def __call__(self) -> DependencyHealth:
        details: dict[str, str] = {}
        mailbox = self._mailbox(details)
        portal = self._http("portal", self.portal_url, details)
        upstream = self._http("upstream", self.upstream_url, details)
        return DependencyHealth(mailbox, portal, upstream, details)

    def _mailbox(self, details: dict[str, str]) -> bool:
        try:
            profile = self.graph.get_profile()
            if not profile.get("mail") and not profile.get("userPrincipalName"):
                raise RuntimeError("sender profile has no email identity")
            return True
        except Exception as exc:
            details["mailbox"] = _safe_error(exc)
            return False

    def _http(
        self,
        name: str,
        url: str,
        details: dict[str, str],
    ) -> bool:
        if not str(url or "").strip():
            details[name] = "health URL is missing"
            return False
        try:
            response = self.session.get(url, timeout=10)
            response.raise_for_status()
            return True
        except Exception as exc:
            details[name] = _safe_error(exc)
            return False


class DefaultDiscoverer:
    def __init__(
        self,
        search: BraveSearchClient,
        collector: PublicEvidenceCollector,
        queries=DEFAULT_QUERIES,
    ):
        self.search = search
        self.collector = collector
        self.queries = tuple(queries)[:5]

    def discover(self, now: int) -> list[dict[str, Any]]:
        del now
        candidates: list[dict[str, Any]] = []
        seen_domains: set[str] = set()
        for query, country in self.queries:
            try:
                results = self.search.search(query, country=country)
            except Exception:
                continue
            for result in results:
                url = str(result.get("url") or "").strip()
                domain = (urlsplit(url).hostname or "").lower()
                if not domain or domain in seen_domains:
                    continue
                try:
                    evidence = self.collector.collect(url, country=country)
                except (LeadDiscoveryError, requests.RequestException, TimeoutError):
                    continue
                seen_domains.add(domain)
                candidates.append(evidence)
        return candidates


def prepare_candidate_for_scoring(
    candidate: Mapping[str, Any],
    *,
    now: int,
) -> dict[str, Any]:
    prepared = dict(candidate)
    evidence = [
        dict(item)
        for item in candidate.get("service_evidence", [])
        if isinstance(item, Mapping)
    ]
    raw_signals = {
        str(value).strip().casefold()
        for value in candidate.get("segment_signals", [])
        if str(value).strip()
    }
    canonical: set[str] = set()
    for phrase in raw_signals:
        mapped = DISCOVERY_SIGNAL_MAP.get(phrase)
        if mapped:
            canonical.add(mapped)
    for item in evidence:
        text = str(item.get("text") or "").casefold()
        item_signals = set(item.get("signals") or [])
        for phrase, mapped in DISCOVERY_SIGNAL_MAP.items():
            if phrase in text:
                canonical.add(mapped)
                item_signals.add(mapped)
        item["signals"] = sorted(item_signals)

    if _is_recent_signal(candidate.get("last_updated_signal"), now):
        canonical.add("recent_activity")
        if evidence:
            evidence[0]["signals"] = sorted(
                {*evidence[0].get("signals", []), "recent_activity"}
            )

    contact_name = str(candidate.get("contact_name") or "").strip()
    contact_source = str(candidate.get("contact_source_url") or "").strip()
    contact_email = str(candidate.get("contact_email") or "").strip()
    domain = str(candidate.get("domain") or "").strip().lower()
    country = str(candidate.get("country") or "").strip().upper()
    anti_solicitation = bool(candidate.get("anti_solicitation_found"))
    role_relevance = any(
        term in contact_name.casefold()
        for term in (
            "founder",
            "ceo",
            "cto",
            "technical",
            "engineering",
            "partnership",
        )
    )
    prepared.update(
        {
            "website_url": str(
                candidate.get("website_url")
                or (f"https://{domain}/" if domain else "")
            ),
            "segment": str(
                candidate.get("segment")
                or ("ai_agency" if canonical else "software_studio")
            ),
            "segment_signals": sorted(canonical),
            "service_evidence": evidence,
            "contact_role": str(
                candidate.get("contact_role") or contact_name
            ),
            "role_relevance": bool(
                candidate.get("role_relevance", role_relevance)
            ),
            "public_address": bool(contact_source and contact_email),
            "private_email": False,
            "mx_verified": bool(candidate.get("mx_verified_at")),
            "fit_reason": str(
                candidate.get("fit_reason")
                or (evidence[0].get("text") if evidence else "")
                or "public AI services"
            )[:240],
        }
    )
    if country in {"CA", "CANADA"} and not anti_solicitation:
        prepared.setdefault("consent_basis", "conspicuous_publication")
        prepared.setdefault("consent_evidence_url", contact_source)
    return prepared


def _is_recent_signal(value: Any, now: int) -> bool:
    raw = str(value or "").strip()
    if not raw:
        return False
    try:
        observed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return False
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    age = int(now) - int(observed.timestamp())
    return 0 <= age <= 180 * 24 * 60 * 60


class OutreachWorker:
    def __init__(
        self,
        *,
        store: OutreachStore,
        config: WorkerConfig,
        health_checker: Callable[[], DependencyHealth],
        reply_processor: Any,
        discoverer: Any,
        scorer: Callable[[Mapping[str, Any]], Mapping[str, Any]],
        composer: Any,
        mailer: Any,
    ):
        self.store = store
        self.config = config
        self.health_checker = health_checker
        self.reply_processor = reply_processor
        self.discoverer = discoverer
        self.scorer = scorer
        self.composer = composer
        self.mailer = mailer

    def assert_runtime_configuration(self) -> None:
        if self.config.mode != "production":
            return
        if not self.config.legal_business_name:
            raise ComplianceError("legal_business_name_missing")
        if not self.config.physical_postal_address:
            raise ComplianceError("physical_postal_address_missing")

    def run_cycle(self, now: int | datetime | None = None) -> dict[str, Any]:
        started_at = _timestamp(now)
        summary = {
            "mode": self.config.mode,
            "status": "completed",
            "discovered": 0,
            "qualified": 0,
            "queued": 0,
            "sent": 0,
            "dry_run": 0,
            "blocked": 0,
            "failed": 0,
            "hard_bounce_rate": 0.0,
            "replies": {},
            "error": "",
        }
        try:
            self.assert_runtime_configuration()
            health = self.health_checker()
            summary["health"] = {
                "mailbox": health.mailbox,
                "portal": health.portal,
                "upstream": health.upstream,
            }

            breaker = self.enforce_circuit_breakers(started_at)
            summary.update(breaker)
            if health.mailbox:
                summary["replies"] = self.reply_processor.poll()

            breaker = self.enforce_circuit_breakers(started_at)
            summary.update(breaker)
            if self._is_paused():
                summary["status"] = "paused"
                return self._record_summary(summary, started_at)

            if not health.healthy:
                failures = ",".join(health.failures)
                self.store.set_setting("last_health_error", failures)
                summary["status"] = "unhealthy"
                summary["error"] = failures
                return self._record_summary(summary, started_at)
            self.store.set_setting("last_health_error", "")

            candidates = self.discoverer.discover(started_at)
            summary["discovered"] = len(candidates)
            qualified_ids = self._score_compose_and_store(candidates, started_at)
            summary["qualified"] = len(qualified_ids)

            if self.config.mode == "dry-run":
                return self._record_summary(summary, started_at)

            ready_ids = list(
                dict.fromkeys(
                    [
                        *qualified_ids,
                        *[
                            int(lead["id"])
                            for lead in self.store.list_leads(
                                {"status": "qualified", "min_score": 75},
                                limit=self.config.daily_limit,
                            )
                        ],
                    ]
                )
            )
            summary["queued"] = self._queue_initials(ready_ids, started_at)
            self._queue_due_followups()

            breaker = self.enforce_circuit_breakers(started_at)
            summary.update(breaker)
            if self._is_paused():
                summary["status"] = "paused"
                return self._record_summary(summary, started_at)

            send_result = self.mailer.process_due(
                now=started_at,
                limit=self.config.daily_limit,
            )
            for key in ("sent", "dry_run", "blocked", "failed"):
                summary[key] = int(send_result.get(key, 0))
            return self._record_summary(summary, started_at)
        except Exception as exc:
            summary["status"] = "failed"
            summary["error"] = _safe_error(exc)
            self._record_summary(summary, started_at)
            raise

    def enforce_circuit_breakers(self, now: int) -> dict[str, Any]:
        sent, bounced = self._rolling_delivery_counts(now)
        rate = (bounced / sent) if sent else 0.0
        complaint = bool(self.store.get_setting("last_complaint_at", "").strip())
        if complaint:
            self._pause("complaint_signal")
        elif rate > 0.03:
            self._pause("hard_bounce_rate_above_3_percent")
        return {
            "hard_bounce_rate": rate,
            "rolling_sent": sent,
            "rolling_hard_bounces": bounced,
        }

    def _pause(self, reason: str) -> None:
        self.store.set_setting("pause_reason", reason)
        self.store.set_setting("sending_paused", "1")
        self.store.set_setting("outreach_paused", "1")

    def _is_paused(self) -> bool:
        return (
            self.store.get_setting("sending_paused", "0") == "1"
            or self.store.get_setting("outreach_paused", "0") == "1"
        )

    def _rolling_delivery_counts(self, now: int) -> tuple[int, int]:
        start = int(now) - THIRTY_DAYS_SECONDS
        with self.store._connect() as con:
            sent = int(
                con.execute(
                    """
                    select count(*) from outreach_messages
                    where status = 'sent' and sent_at >= ? and sent_at <= ?
                    """,
                    (start, int(now)),
                ).fetchone()[0]
            )
            bounced = int(
                con.execute(
                    """
                    select count(*) from outreach_suppressions
                    where reason = 'hard_bounce'
                      and created_at >= ? and created_at <= ?
                    """,
                    (start, int(now)),
                ).fetchone()[0]
            )
        return sent, bounced

    def _score_compose_and_store(
        self,
        candidates: list[Mapping[str, Any]],
        now: int,
    ) -> list[int]:
        qualified: list[int] = []
        for candidate in candidates:
            prepared = prepare_candidate_for_scoring(candidate, now=now)
            result = dict(self.scorer(prepared))
            enriched = {**prepared, **result}
            composition = self.composer.compose(enriched)
            eligible = bool(result.get("eligible")) and bool(
                composition.get("eligible")
            )
            lead_id = self.store.upsert_discovered_lead(
                company_name=str(prepared.get("company_name") or ""),
                domain=str(prepared.get("domain") or ""),
                website_url=str(prepared.get("website_url") or ""),
                country=str(prepared.get("country") or ""),
                segment=str(prepared.get("segment") or ""),
                employee_band=str(prepared.get("employee_band") or ""),
                contact_name=str(prepared.get("contact_name") or ""),
                contact_email=str(prepared.get("contact_email") or ""),
                contact_source_url=str(
                    prepared.get("contact_source_url") or ""
                ),
                consent_basis=str(
                    prepared.get("consent_basis")
                    or result.get("country_compliance")
                    or ""
                ),
                evidence_json=str(result.get("evidence_json") or "[]"),
                fit_reason=str(prepared.get("fit_reason") or ""),
                score=int(result.get("score") or 0),
                partner_candidate=bool(result.get("partner_candidate")),
                discovered_at=now,
                verified_at=now if prepared.get("mx_verified_at") else None,
            )
            current = self.store.get_lead(lead_id)
            if eligible and current and current["status"] in {
                "discovered",
                "qualified",
            }:
                self.store.transition_lead(
                    lead_id,
                    current["status"],
                    "qualified",
                )
                qualified.append(lead_id)
        return qualified

    def _queue_initials(self, qualified_ids: list[int], now: int) -> int:
        queued = 0
        for lead_id in qualified_ids[: self.config.daily_limit]:
            if self.store.get_message_for_lead_kind(lead_id, "initial"):
                continue
            try:
                self.mailer.queue_initial(lead_id, now=now)
            except ComplianceError:
                continue
            queued += 1
        return queued

    def _queue_due_followups(self) -> None:
        for message in self.store.list_messages({"status": "sent"}, limit=500):
            kind = str(message.get("kind") or "")
            if kind == "initial":
                next_kind = "followup_day3"
                anchor = message.get("sent_at")
            elif kind == "followup_day3":
                next_kind = "followup_day7"
                initial = self.store.get_message_for_lead_kind(
                    int(message["lead_id"]),
                    "initial",
                )
                anchor = initial.get("sent_at") if initial else message.get("sent_at")
            else:
                continue
            if anchor:
                self.mailer.queue_follow_up(
                    int(message["lead_id"]),
                    next_kind,
                    anchor_at=int(anchor),
                )

    def _record_summary(
        self,
        summary: dict[str, Any],
        started_at: int,
    ) -> dict[str, Any]:
        finished_at = int(time.time())
        with self.store._connect() as con:
            con.execute(
                """
                insert into outreach_runs (
                  mode, status, discovered, qualified, queued, sent,
                  error, started_at, finished_at
                ) values (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    summary["mode"],
                    summary["status"],
                    int(summary["discovered"]),
                    int(summary["qualified"]),
                    int(summary["queued"]),
                    int(summary["sent"]),
                    str(summary["error"])[:500],
                    int(started_at),
                    finished_at,
                ),
            )
        return summary


def _timestamp(value: int | datetime | None) -> int:
    if value is None:
        return int(time.time())
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError("datetime must be timezone-aware")
        return int(value.astimezone(timezone.utc).timestamp())
    return int(value)


def _safe_error(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:500]


def _query_json(sql: str) -> Any:
    from fulfill import psql_json

    return psql_json(sql)


def build_worker(requested_mode: str) -> OutreachWorker:
    db_path = Path(
        os.environ.get(
            "OUTREACH_DB_PATH",
            Path(__file__).resolve().with_name("events.sqlite3"),
        )
    )
    init_outreach_db(db_path)
    store = OutreachStore(db_path)
    config = WorkerConfig.from_env(requested_mode)
    graph = GraphClient.from_env()
    trial = OutreachTrialService(
        store=store,
        secret=os.environ.get("OUTREACH_SECRET_KEY", ""),
        credit_trial=PostgresTrialCreditor(_query_json),
    )
    replies = ReplyProcessor(store=store, graph=graph, trial_service=trial)
    discoverer = DefaultDiscoverer(
        BraveSearchClient.from_env(),
        PublicEvidenceCollector(),
    )
    composer = OutreachComposer(
        client=OutreachComposer.from_env().client,
        postal_address=config.physical_postal_address,
    )
    mailer = OutreachMailer(
        store,
        graph,
        MailerConfig(
            legal_business_name=config.legal_business_name,
            physical_postal_address=config.physical_postal_address,
            daily_limit=config.daily_limit,
            send_mode="live" if config.mode == "production" else "dry_run",
        ),
    )
    health = RuntimeHealthChecker(
        graph=graph,
        portal_url=os.environ.get(
            "OUTREACH_PORTAL_HEALTH_URL",
            "http://127.0.0.1:8787/health",
        ),
        upstream_url=os.environ.get(
            "OUTREACH_UPSTREAM_HEALTH_URL",
            "http://127.0.0.1:8080/health",
        ),
    )
    return OutreachWorker(
        store=store,
        config=config,
        health_checker=health,
        reply_processor=replies,
        discoverer=discoverer,
        scorer=score_lead,
        composer=composer,
        mailer=mailer,
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="IWantToken outreach worker")
    parser.add_argument(
        "--mode",
        choices=("dry-run", "production"),
        default="dry-run",
    )
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--health", action="store_true")
    args = parser.parse_args(argv)
    if not args.once and not args.health:
        parser.error("one of --once or --health is required")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    worker = build_worker(args.mode)
    if args.health:
        health = worker.health_checker()
        print(
            json.dumps(
                {
                    "mailbox": health.mailbox,
                    "portal": health.portal,
                    "upstream": health.upstream,
                    "healthy": health.healthy,
                    "details": dict(health.details or {}),
                },
                sort_keys=True,
            )
        )
        return 0 if health.healthy else 1
    summary = worker.run_cycle()
    print(json.dumps(summary, sort_keys=True))
    return 0 if summary["status"] in {"completed", "paused"} else 1


if __name__ == "__main__":
    sys.exit(main())

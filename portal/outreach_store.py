from __future__ import annotations

import sqlite3
import time
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


PathValue = str | Path


SCHEMA = """
create table if not exists outreach_leads (
  id integer primary key autoincrement,
  company_name text not null,
  domain text not null unique,
  website_url text not null default '',
  country text not null default '',
  segment text not null default '',
  employee_band text not null default '',
  contact_name text not null default '',
  contact_email text not null default '',
  contact_source_url text not null default '',
  consent_basis text not null default '',
  evidence_json text not null default '[]',
  fit_reason text not null default '',
  score integer not null default 0 check(score between 0 and 100),
  partner_candidate integer not null default 0,
  status text not null default 'discovered',
  suppression_reason text not null default '',
  discovered_at integer not null,
  verified_at integer,
  created_at integer not null,
  updated_at integer not null
);

create table if not exists outreach_messages (
  id integer primary key autoincrement,
  lead_id integer not null references outreach_leads(id),
  kind text not null,
  subject text not null,
  body_text text not null,
  body_html text not null default '',
  scheduled_at integer not null,
  sent_at integer,
  status text not null default 'queued',
  graph_message_id text not null default '',
  conversation_id text not null default '',
  error text not null default '',
  created_at integer not null,
  updated_at integer not null,
  unique(lead_id, kind)
);

create table if not exists outreach_replies (
  id integer primary key autoincrement,
  lead_id integer not null references outreach_leads(id),
  graph_message_id text not null unique,
  conversation_id text not null default '',
  sender_email text not null,
  subject text not null default '',
  body_excerpt text not null default '',
  classification text not null,
  action_status text not null default 'pending',
  manual_reason text not null default '',
  received_at integer not null,
  created_at integer not null
);

create table if not exists outreach_suppressions (
  id integer primary key autoincrement,
  email text not null default '',
  domain text not null default '',
  reason text not null,
  source text not null,
  created_at integer not null,
  unique(email, domain)
);

create table if not exists b2b_trial_codes (
  id integer primary key autoincrement,
  lead_id integer not null references outreach_leads(id),
  email text not null collate nocase,
  code_hash text not null unique,
  code_ciphertext text not null,
  status text not null default 'active',
  expires_at integer not null,
  visited_at integer,
  visit_count integer not null default 0,
  redeemed_user_id integer,
  redeemed_at integer,
  created_at integer not null,
  unique(lead_id),
  unique(email)
);

create unique index if not exists idx_b2b_trial_redeemed_user
on b2b_trial_codes(redeemed_user_id)
where redeemed_user_id is not null;

create table if not exists outreach_settings (
  key text primary key,
  value text not null,
  updated_at integer not null
);

create table if not exists outreach_runs (
  id integer primary key autoincrement,
  mode text not null,
  status text not null,
  discovered integer not null default 0,
  qualified integer not null default 0,
  queued integer not null default 0,
  sent integer not null default 0,
  error text not null default '',
  started_at integer not null,
  finished_at integer
);

create index if not exists idx_outreach_leads_status_score
on outreach_leads(status, score desc);

create index if not exists idx_outreach_messages_due
on outreach_messages(status, scheduled_at);

create index if not exists idx_outreach_replies_lead_received
on outreach_replies(lead_id, received_at desc);

create index if not exists idx_outreach_suppressions_email
on outreach_suppressions(email);

create index if not exists idx_outreach_suppressions_domain
on outreach_suppressions(domain);
"""


def _timestamp(value: int | None = None) -> int:
    return int(time.time()) if value is None else int(value)


def _normalize_domain(value: str) -> str:
    return value.strip().lower().removeprefix("@")


def _normalize_email(value: str) -> str:
    return value.strip().lower()


def _row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def init_outreach_db(db_path: PathValue) -> None:
    con = sqlite3.connect(str(db_path))
    try:
        with con:
            con.execute("pragma foreign_keys = on")
            con.executescript(SCHEMA)
    finally:
        con.close()


class OutreachStore:
    def __init__(self, db_path: PathValue):
        self.db_path = str(db_path)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(self.db_path, timeout=30)
        con.row_factory = sqlite3.Row
        con.execute("pragma foreign_keys = on")
        con.execute("pragma busy_timeout = 30000")
        try:
            with con:
                yield con
        finally:
            con.close()

    def table_names(self) -> set[str]:
        with self._connect() as con:
            rows = con.execute(
                "select name from sqlite_master where type = ?",
                ("table",),
            ).fetchall()
        return {str(row["name"]) for row in rows}

    def insert_lead(
        self,
        *,
        company_name: str,
        domain: str,
        website_url: str = "",
        country: str = "",
        segment: str = "",
        employee_band: str = "",
        contact_name: str = "",
        contact_email: str = "",
        contact_source_url: str = "",
        consent_basis: str = "",
        evidence_json: str = "[]",
        fit_reason: str = "",
        score: int = 0,
        partner_candidate: bool | int = False,
        status: str = "discovered",
        suppression_reason: str = "",
        discovered_at: int | None = None,
        verified_at: int | None = None,
        created_at: int | None = None,
    ) -> int:
        now = _timestamp(created_at)
        discovered = _timestamp(discovered_at) if discovered_at is not None else now
        values = (
            company_name.strip(),
            _normalize_domain(domain),
            website_url.strip(),
            country.strip(),
            segment.strip(),
            employee_band.strip(),
            contact_name.strip(),
            _normalize_email(contact_email),
            contact_source_url.strip(),
            consent_basis.strip(),
            evidence_json,
            fit_reason.strip(),
            int(score),
            int(bool(partner_candidate)),
            status,
            suppression_reason,
            discovered,
            verified_at,
            now,
            now,
        )
        with self._connect() as con:
            cursor = con.execute(
                """
                insert into outreach_leads (
                  company_name, domain, website_url, country, segment,
                  employee_band, contact_name, contact_email,
                  contact_source_url, consent_basis, evidence_json, fit_reason,
                  score, partner_candidate, status, suppression_reason,
                  discovered_at, verified_at, created_at, updated_at
                ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                values,
            )
            return int(cursor.lastrowid)

    def upsert_discovered_lead(
        self,
        *,
        company_name: str,
        domain: str,
        website_url: str = "",
        country: str = "",
        segment: str = "",
        employee_band: str = "",
        contact_name: str = "",
        contact_email: str = "",
        contact_source_url: str = "",
        consent_basis: str = "",
        evidence_json: str = "[]",
        fit_reason: str = "",
        score: int = 0,
        partner_candidate: bool | int = False,
        discovered_at: int | None = None,
        verified_at: int | None = None,
    ) -> int:
        now = _timestamp()
        discovered = _timestamp(discovered_at) if discovered_at is not None else now
        normalized_domain = _normalize_domain(domain)
        values = (
            company_name.strip(),
            normalized_domain,
            website_url.strip(),
            country.strip(),
            segment.strip(),
            employee_band.strip(),
            contact_name.strip(),
            _normalize_email(contact_email),
            contact_source_url.strip(),
            consent_basis.strip(),
            evidence_json,
            fit_reason.strip(),
            int(score),
            int(bool(partner_candidate)),
            discovered,
            verified_at,
            now,
            now,
        )
        with self._connect() as con:
            con.execute(
                """
                insert into outreach_leads (
                  company_name, domain, website_url, country, segment,
                  employee_band, contact_name, contact_email,
                  contact_source_url, consent_basis, evidence_json, fit_reason,
                  score, partner_candidate, discovered_at, verified_at,
                  created_at, updated_at
                ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                on conflict(domain) do update set
                  company_name = excluded.company_name,
                  website_url = excluded.website_url,
                  country = excluded.country,
                  segment = excluded.segment,
                  employee_band = excluded.employee_band,
                  contact_name = excluded.contact_name,
                  contact_email = excluded.contact_email,
                  contact_source_url = excluded.contact_source_url,
                  consent_basis = excluded.consent_basis,
                  evidence_json = excluded.evidence_json,
                  fit_reason = excluded.fit_reason,
                  score = excluded.score,
                  partner_candidate = excluded.partner_candidate,
                  discovered_at = excluded.discovered_at,
                  verified_at = excluded.verified_at,
                  updated_at = excluded.updated_at
                """,
                values,
            )
            row = con.execute(
                "select id from outreach_leads where domain = ?",
                (normalized_domain,),
            ).fetchone()
            if row is None:
                raise RuntimeError("lead upsert did not return a row")
            return int(row["id"])

    def get_lead(self, lead_id: int) -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute(
                "select * from outreach_leads where id = ?",
                (int(lead_id),),
            ).fetchone()
        return _row_dict(row)

    def list_leads(
        self,
        filters: Mapping[str, Any] | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        filters = filters or {}
        clauses: list[str] = []
        params: list[Any] = []
        exact_fields = {
            "status",
            "country",
            "segment",
            "contact_email",
            "domain",
            "partner_candidate",
        }
        for field in exact_fields:
            if field in filters and filters[field] not in (None, ""):
                clauses.append(f"{field} = ?")
                value = filters[field]
                if field == "domain":
                    value = _normalize_domain(str(value))
                elif field == "contact_email":
                    value = _normalize_email(str(value))
                elif field == "partner_candidate":
                    value = int(bool(value))
                params.append(value)
        if filters.get("min_score") not in (None, ""):
            clauses.append("score >= ?")
            params.append(int(filters["min_score"]))
        if filters.get("max_score") not in (None, ""):
            clauses.append("score <= ?")
            params.append(int(filters["max_score"]))
        if filters.get("search"):
            clauses.append(
                "(company_name like ? or domain like ? or contact_email like ?)"
            )
            needle = f"%{str(filters['search']).strip()}%"
            params.extend((needle, needle, needle))

        where = f" where {' and '.join(clauses)}" if clauses else ""
        params.extend((max(0, min(int(limit), 500)), max(0, int(offset))))
        with self._connect() as con:
            rows = con.execute(
                f"""
                select * from outreach_leads
                {where}
                order by score desc, id asc
                limit ? offset ?
                """,
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def transition_lead(
        self,
        lead_id: int,
        expected_status: str,
        new_status: str,
    ) -> bool:
        now = _timestamp()
        with self._connect() as con:
            cursor = con.execute(
                """
                update outreach_leads
                set status = ?, updated_at = ?
                where id = ? and status = ?
                """,
                (new_status, now, int(lead_id), expected_status),
            )
            return cursor.rowcount == 1

    def queue_message(
        self,
        *,
        lead_id: int,
        kind: str,
        subject: str,
        body_text: str,
        scheduled_at: int,
        body_html: str = "",
    ) -> int:
        now = _timestamp()
        with self._connect() as con:
            cursor = con.execute(
                """
                insert into outreach_messages (
                  lead_id, kind, subject, body_text, body_html, scheduled_at,
                  created_at, updated_at
                ) values (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(lead_id),
                    kind,
                    subject,
                    body_text,
                    body_html,
                    int(scheduled_at),
                    now,
                    now,
                ),
            )
            return int(cursor.lastrowid)

    def get_message(self, message_id: int) -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute(
                "select * from outreach_messages where id = ?",
                (int(message_id),),
            ).fetchone()
        return _row_dict(row)

    def get_message_for_lead_kind(
        self,
        lead_id: int,
        kind: str,
    ) -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute(
                """
                select * from outreach_messages
                where lead_id = ? and kind = ?
                """,
                (int(lead_id), kind),
            ).fetchone()
        return _row_dict(row)

    def list_messages(
        self,
        filters: Mapping[str, Any] | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        filters = filters or {}
        clauses: list[str] = []
        params: list[Any] = []
        for field in (
            "lead_id",
            "kind",
            "status",
            "graph_message_id",
            "conversation_id",
        ):
            if field in filters and filters[field] not in (None, ""):
                clauses.append(f"m.{field} = ?")
                params.append(filters[field])
        if filters.get("domain"):
            clauses.append("l.domain = ?")
            params.append(_normalize_domain(str(filters["domain"])))
        where = f" where {' and '.join(clauses)}" if clauses else ""
        params.append(max(0, min(int(limit), 500)))
        with self._connect() as con:
            rows = con.execute(
                f"""
                select m.*
                from outreach_messages m
                join outreach_leads l on l.id = m.lead_id
                {where}
                order by m.scheduled_at asc, m.id asc
                limit ?
                """,
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def has_active_contact_for_domain(
        self,
        domain: str,
        *,
        exclude_kind: str = "",
    ) -> bool:
        params: list[Any] = [_normalize_domain(domain)]
        kind_clause = ""
        if exclude_kind:
            kind_clause = "and m.kind <> ?"
            params.append(exclude_kind)
        with self._connect() as con:
            row = con.execute(
                f"""
                select 1
                from outreach_messages m
                join outreach_leads l on l.id = m.lead_id
                where l.domain = ?
                  and m.status in ('queued', 'sending', 'sent', 'dry_run')
                  {kind_clause}
                limit 1
                """,
                params,
            ).fetchone()
        return row is not None

    def count_initial_scheduled_between(self, start: int, end: int) -> int:
        with self._connect() as con:
            row = con.execute(
                """
                select count(*)
                from outreach_messages
                where kind = 'initial'
                  and status in ('queued', 'sending', 'sent', 'dry_run')
                  and scheduled_at >= ? and scheduled_at < ?
                """,
                (int(start), int(end)),
            ).fetchone()
        return int(row[0])

    def count_initial_sent_between(self, start: int, end: int) -> int:
        with self._connect() as con:
            row = con.execute(
                """
                select count(*)
                from outreach_messages
                where kind = 'initial'
                  and status = 'sent'
                  and sent_at >= ? and sent_at < ?
                """,
                (int(start), int(end)),
            ).fetchone()
        return int(row[0])

    def lead_has_reply(self, lead_id: int) -> bool:
        with self._connect() as con:
            row = con.execute(
                "select 1 from outreach_replies where lead_id = ? limit 1",
                (int(lead_id),),
            ).fetchone()
        return row is not None

    def claim_due_messages(self, now: int, limit: int) -> list[dict[str, Any]]:
        claimed_ids: list[int] = []
        with self._connect() as con:
            con.execute("begin immediate")
            rows = con.execute(
                """
                select id
                from outreach_messages
                where status = ? and scheduled_at <= ?
                order by scheduled_at asc, id asc
                limit ?
                """,
                ("queued", int(now), max(0, int(limit))),
            ).fetchall()
            claimed_ids = [int(row["id"]) for row in rows]
            con.executemany(
                """
                update outreach_messages
                set status = ?, updated_at = ?
                where id = ? and status = ?
                """,
                [
                    ("sending", int(now), message_id, "queued")
                    for message_id in claimed_ids
                ],
            )
            if not claimed_ids:
                return []
            placeholders = ",".join("?" for _ in claimed_ids)
            claimed = con.execute(
                f"""
                select * from outreach_messages
                where id in ({placeholders}) and status = ?
                order by scheduled_at asc, id asc
                """,
                [*claimed_ids, "sending"],
            ).fetchall()
        return [dict(row) for row in claimed]

    def mark_message_sent(
        self,
        message_id: int,
        *,
        graph_message_id: str = "",
        conversation_id: str = "",
        sent_at: int | None = None,
    ) -> bool:
        sent = _timestamp(sent_at)
        with self._connect() as con:
            cursor = con.execute(
                """
                update outreach_messages
                set status = ?, sent_at = ?, graph_message_id = ?,
                    conversation_id = ?, error = '', updated_at = ?
                where id = ? and status = ?
                """,
                (
                    "sent",
                    sent,
                    graph_message_id,
                    conversation_id,
                    sent,
                    int(message_id),
                    "sending",
                ),
            )
            return cursor.rowcount == 1

    def persist_graph_draft(
        self,
        message_id: int,
        *,
        graph_message_id: str,
        conversation_id: str = "",
    ) -> bool:
        now = _timestamp()
        with self._connect() as con:
            cursor = con.execute(
                """
                update outreach_messages
                set graph_message_id = ?, conversation_id = ?, updated_at = ?
                where id = ? and status = 'sending'
                  and (graph_message_id = '' or graph_message_id = ?)
                """,
                (
                    graph_message_id,
                    conversation_id,
                    now,
                    int(message_id),
                    graph_message_id,
                ),
            )
            return cursor.rowcount == 1

    def set_message_status(
        self,
        message_id: int,
        expected_status: str,
        new_status: str,
        *,
        error: str = "",
    ) -> bool:
        now = _timestamp()
        with self._connect() as con:
            cursor = con.execute(
                """
                update outreach_messages
                set status = ?, error = ?, updated_at = ?
                where id = ? and status = ?
                """,
                (
                    new_status,
                    error,
                    now,
                    int(message_id),
                    expected_status,
                ),
            )
            return cursor.rowcount == 1

    def set_message_error(self, message_id: int, error: str) -> bool:
        now = _timestamp()
        with self._connect() as con:
            cursor = con.execute(
                """
                update outreach_messages
                set error = ?, updated_at = ?
                where id = ? and status = 'sending'
                """,
                (error, now, int(message_id)),
            )
            return cursor.rowcount == 1

    def reschedule_message(self, message_id: int, scheduled_at: int) -> bool:
        now = _timestamp()
        with self._connect() as con:
            cursor = con.execute(
                """
                update outreach_messages
                set scheduled_at = ?, status = 'queued', error = '',
                    updated_at = ?
                where id = ? and status in ('queued', 'sending', 'blocked')
                """,
                (int(scheduled_at), now, int(message_id)),
            )
            return cursor.rowcount == 1

    def record_reply(
        self,
        *,
        lead_id: int,
        graph_message_id: str,
        sender_email: str,
        classification: str,
        received_at: int,
        conversation_id: str = "",
        subject: str = "",
        body_excerpt: str = "",
        action_status: str = "pending",
        manual_reason: str = "",
    ) -> int:
        with self._connect() as con:
            cursor = con.execute(
                """
                insert into outreach_replies (
                  lead_id, graph_message_id, conversation_id, sender_email,
                  subject, body_excerpt, classification, action_status,
                  manual_reason, received_at, created_at
                ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(lead_id),
                    graph_message_id,
                    conversation_id,
                    _normalize_email(sender_email),
                    subject,
                    body_excerpt,
                    classification,
                    action_status,
                    manual_reason,
                    int(received_at),
                    _timestamp(),
                ),
            )
            return int(cursor.lastrowid)

    def add_suppression(
        self,
        email: str,
        domain: str,
        reason: str,
        source: str,
        created_at: int | None = None,
    ) -> int:
        normalized_email = _normalize_email(email)
        normalized_domain = _normalize_domain(domain)
        if not normalized_email and not normalized_domain:
            raise ValueError("email or domain is required")
        now = _timestamp() if created_at is None else int(created_at)
        with self._connect() as con:
            con.execute(
                """
                insert into outreach_suppressions (
                  email, domain, reason, source, created_at
                ) values (?, ?, ?, ?, ?)
                on conflict(email, domain) do update set
                  reason = excluded.reason,
                  source = excluded.source
                """,
                (normalized_email, normalized_domain, reason, source, now),
            )
            row = con.execute(
                """
                select id from outreach_suppressions
                where email = ? and domain = ?
                """,
                (normalized_email, normalized_domain),
            ).fetchone()
            if row is None:
                raise RuntimeError("suppression upsert did not return a row")
            return int(row["id"])

    def is_suppressed(self, email: str, domain: str) -> bool:
        normalized_email = _normalize_email(email)
        normalized_domain = _normalize_domain(domain)
        with self._connect() as con:
            row = con.execute(
                """
                select 1
                from outreach_suppressions
                where (email <> '' and email = ?)
                   or (domain <> '' and domain = ?)
                limit 1
                """,
                (normalized_email, normalized_domain),
            ).fetchone()
        return row is not None

    def insert_trial_code(
        self,
        *,
        lead_id: int,
        email: str,
        code_hash: str,
        code_ciphertext: str,
        expires_at: int,
        created_at: int | None = None,
    ) -> dict[str, Any]:
        now = _timestamp(created_at)
        with self._connect() as con:
            con.execute(
                """
                insert into b2b_trial_codes (
                  lead_id, email, code_hash, code_ciphertext,
                  expires_at, created_at
                ) values (?, ?, ?, ?, ?, ?)
                """,
                (
                    int(lead_id),
                    _normalize_email(email),
                    code_hash,
                    code_ciphertext,
                    int(expires_at),
                    now,
                ),
            )
            row = con.execute(
                "select * from b2b_trial_codes where lead_id = ?",
                (int(lead_id),),
            ).fetchone()
        if row is None:
            raise RuntimeError("trial insert did not return a row")
        return dict(row)

    def get_trial_by_hash(self, code_hash: str) -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute(
                "select * from b2b_trial_codes where code_hash = ?",
                (code_hash,),
            ).fetchone()
        return _row_dict(row)

    def get_trial_by_lead(self, lead_id: int) -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute(
                "select * from b2b_trial_codes where lead_id = ?",
                (int(lead_id),),
            ).fetchone()
        return _row_dict(row)

    def get_trial_by_email(self, email: str) -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute(
                "select * from b2b_trial_codes where email = ? collate nocase",
                (_normalize_email(email),),
            ).fetchone()
        return _row_dict(row)

    def dump_trial_row(self, lead_id: int) -> dict[str, Any] | None:
        return self.get_trial_by_lead(lead_id)

    def has_redeemed_trial(
        self,
        *,
        email: str = "",
        user_id: int | None = None,
        exclude_lead_id: int | None = None,
    ) -> bool:
        clauses = ["status = 'redeemed'"]
        identity_clauses: list[str] = []
        params: list[Any] = []
        if email:
            identity_clauses.append("email = ? collate nocase")
            params.append(_normalize_email(email))
        if user_id is not None:
            identity_clauses.append("redeemed_user_id = ?")
            params.append(int(user_id))
        if not identity_clauses:
            return False
        clauses.append(f"({' or '.join(identity_clauses)})")
        if exclude_lead_id is not None:
            clauses.append("lead_id <> ?")
            params.append(int(exclude_lead_id))
        with self._connect() as con:
            row = con.execute(
                f"""
                select 1 from b2b_trial_codes
                where {' and '.join(clauses)}
                limit 1
                """,
                params,
            ).fetchone()
        return row is not None

    def mark_trial_redeemed(
        self,
        code_hash: str,
        user_id: int,
        redeemed_at: int,
    ) -> bool:
        with self._connect() as con:
            con.execute("begin immediate")
            row = con.execute(
                """
                select status, redeemed_user_id
                from b2b_trial_codes where code_hash = ?
                """,
                (code_hash,),
            ).fetchone()
            if row is None:
                return False
            if row["status"] == "redeemed":
                return int(row["redeemed_user_id"]) == int(user_id)
            if row["status"] != "active":
                return False
            cursor = con.execute(
                """
                update b2b_trial_codes
                set status = 'redeemed', redeemed_user_id = ?,
                    redeemed_at = ?, code_ciphertext = ''
                where code_hash = ? and status = 'active'
                """,
                (int(user_id), int(redeemed_at), code_hash),
            )
            return cursor.rowcount == 1

    def revoke_trial(self, lead_id: int) -> bool:
        with self._connect() as con:
            cursor = con.execute(
                """
                update b2b_trial_codes
                set status = 'revoked', code_ciphertext = ''
                where lead_id = ? and status = 'active'
                """,
                (int(lead_id),),
            )
            return cursor.rowcount == 1

    def expire_trial(self, code_hash: str, now: int) -> bool:
        with self._connect() as con:
            cursor = con.execute(
                """
                update b2b_trial_codes
                set status = 'expired', code_ciphertext = ''
                where code_hash = ? and status = 'active' and expires_at <= ?
                """,
                (code_hash, int(now)),
            )
            return cursor.rowcount == 1

    def cleanup_expired_trials(self, now: int) -> int:
        with self._connect() as con:
            cursor = con.execute(
                """
                update b2b_trial_codes
                set status = 'expired', code_ciphertext = ''
                where status = 'active' and expires_at <= ?
                """,
                (int(now),),
            )
            return int(cursor.rowcount)

    def set_setting(self, key: str, value: str) -> None:
        now = _timestamp()
        with self._connect() as con:
            con.execute(
                """
                insert into outreach_settings (key, value, updated_at)
                values (?, ?, ?)
                on conflict(key) do update set
                  value = excluded.value,
                  updated_at = excluded.updated_at
                """,
                (key, value, now),
            )

    def get_setting(self, key: str, default: str = "") -> str:
        with self._connect() as con:
            row = con.execute(
                "select value from outreach_settings where key = ?",
                (key,),
            ).fetchone()
        return default if row is None else str(row["value"])

    def dashboard_metrics(self) -> dict[str, Any]:
        with self._connect() as con:
            leads_total = int(
                con.execute("select count(*) from outreach_leads").fetchone()[0]
            )
            replies_total = int(
                con.execute("select count(*) from outreach_replies").fetchone()[0]
            )
            positive_replies = int(
                con.execute(
                    """
                    select count(*) from outreach_replies
                    where classification = ?
                    """,
                    ("positive",),
                ).fetchone()[0]
            )
            lead_rows = con.execute(
                """
                select status, count(*) as count
                from outreach_leads group by status
                """
            ).fetchall()
            message_rows = con.execute(
                """
                select status, count(*) as count
                from outreach_messages group by status
                """
            ).fetchall()
        return {
            "leads_total": leads_total,
            "leads_by_status": {
                str(row["status"]): int(row["count"]) for row in lead_rows
            },
            "messages_by_status": {
                str(row["status"]): int(row["count"]) for row in message_rows
            },
            "replies_total": replies_total,
            "positive_replies": positive_replies,
        }

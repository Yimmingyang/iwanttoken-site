from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping
from typing import Any

from outreach_store import OutreachStore
from outreach_trial import OutreachTrialService, TrialError


def require_admin(user: Mapping[str, Any] | None) -> None:
    if not user or user.get("role") != "admin":
        raise PermissionError("admin access required")


def _query_value(query: Mapping[str, Any], key: str, default: str = "") -> str:
    value = query.get(key, default)
    if isinstance(value, list):
        value = value[0] if value else default
    return str(value)


def _page(query: Mapping[str, Any]) -> tuple[int, int]:
    try:
        limit = max(1, min(int(_query_value(query, "limit", "50")), 200))
        offset = max(0, int(_query_value(query, "offset", "0")))
    except ValueError as exc:
        raise ValueError("invalid pagination") from exc
    return limit, offset


def _mask_email(email: str) -> str:
    local, separator, domain = email.partition("@")
    if not separator:
        return "***"
    if len(local) <= 2:
        masked = local[:1] + "***"
    else:
        masked = local[0] + "***" + local[-1]
    return f"{masked}@{domain}"


def _parse_evidence(value: str) -> list[Any]:
    try:
        parsed = json.loads(value or "[]")
    except (TypeError, json.JSONDecodeError):
        return []
    return parsed if isinstance(parsed, list) else []


def _lead_public(row: Mapping[str, Any]) -> dict[str, Any]:
    allowed = (
        "id",
        "company_name",
        "domain",
        "website_url",
        "country",
        "segment",
        "employee_band",
        "contact_name",
        "contact_email",
        "contact_source_url",
        "consent_basis",
        "fit_reason",
        "score",
        "partner_candidate",
        "status",
        "suppression_reason",
        "discovered_at",
        "verified_at",
        "created_at",
        "updated_at",
    )
    result = {key: row.get(key) for key in allowed}
    result["evidence"] = _parse_evidence(str(row.get("evidence_json", "[]")))
    return result


def _trial_public(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row.get("id"),
        "lead_id": row.get("lead_id"),
        "email": row.get("email"),
        "status": row.get("status"),
        "expires_at": row.get("expires_at"),
        "visited_at": row.get("visited_at"),
        "visit_count": row.get("visit_count"),
        "redeemed_user_id": row.get("redeemed_user_id"),
        "redeemed_at": row.get("redeemed_at"),
        "created_at": row.get("created_at"),
    }


def _redact_trial_links(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    return re.sub(
        r"([?&]code=)[^&#\s\"']+",
        r"\1[redacted]",
        value,
        flags=re.IGNORECASE,
    )


def _message_public(row: Mapping[str, Any]) -> dict[str, Any]:
    blocked = {
        "access_token",
        "refresh_token",
        "code_hash",
        "code_ciphertext",
    }
    return {
        key: _redact_trial_links(value)
        for key, value in row.items()
        if key not in blocked
    }


class OutreachAPI:
    def __init__(
        self,
        *,
        store: OutreachStore,
        trial_service: OutreachTrialService,
        query_json: Callable[[str], Any],
        public_site_url: str = "https://iwanttoken.online",
    ):
        self.store = store
        self.trial_service = trial_service
        self.query_json = query_json
        self.public_site_url = public_site_url.rstrip("/")

    def inspect_trial(
        self,
        body: Mapping[str, Any],
        *,
        now: int | None = None,
    ) -> dict[str, Any]:
        raw_code = str(body.get("code") or "").strip()
        if not raw_code:
            raise TrialError("Trial code is required.")
        current = int(time.time()) if now is None else int(now)
        trial = self.trial_service.inspect(raw_code, now=current)
        lead = self.store.get_lead(int(trial["lead_id"]))
        if lead is None:
            raise TrialError("Trial code is invalid.")
        with self.store._connect() as con:
            con.execute("begin immediate")
            cursor = con.execute(
                """
                update b2b_trial_codes
                set visited_at = coalesce(visited_at, ?),
                    visit_count = visit_count + 1
                where lead_id = ? and status = 'active'
                """,
                (current, int(trial["lead_id"])),
            )
            if cursor.rowcount != 1:
                raise TrialError("Trial code is no longer available.")
        return {
            "company_name": str(lead["company_name"]),
            "email": _mask_email(str(trial["email"])),
            "amount": str(trial["amount"]),
            "currency": "USD",
            "expires_at": int(trial["expires_at"]),
        }

    def redeem_trial(
        self,
        user: Mapping[str, Any] | None,
        body: Mapping[str, Any],
        *,
        now: int | None = None,
    ) -> dict[str, Any]:
        if not user or not user.get("id") or not user.get("email"):
            raise PermissionError("authentication required")
        raw_code = str(body.get("code") or "").strip()
        if not raw_code:
            raise TrialError("Trial code is required.")
        return self.trial_service.redeem(
            raw_code,
            str(user["email"]),
            int(user["id"]),
            now=now,
        )

    def admin_dashboard(
        self,
        user: Mapping[str, Any] | None,
        query: Mapping[str, Any],
    ) -> dict[str, Any]:
        require_admin(user)
        metrics = self.store.dashboard_metrics()
        leads = self._list_lead_rows(query)
        customers = self._customer_metrics(leads)
        return {
            **metrics,
            "paused": self.store.get_setting("outreach_paused", "1") == "1",
            "customers": list(customers.values()),
        }

    def admin_list_leads(
        self,
        user: Mapping[str, Any] | None,
        query: Mapping[str, Any],
    ) -> list[dict[str, Any]]:
        require_admin(user)
        return [_lead_public(row) for row in self._list_lead_rows(query)]

    def admin_lead_detail(
        self,
        user: Mapping[str, Any] | None,
        lead_id: int,
    ) -> dict[str, Any]:
        require_admin(user)
        lead = self.store.get_lead(int(lead_id))
        if lead is None:
            raise ValueError("lead not found")
        trial = self.store.get_trial_by_lead(int(lead_id))
        customer = self._customer_metrics([lead]).get(
            int(trial["redeemed_user_id"])
            if trial and trial.get("redeemed_user_id") is not None
            else -1,
            {},
        )
        return {
            "lead": _lead_public(lead),
            "trial": _trial_public(trial) if trial else None,
            "customer": customer,
            **self.admin_thread(user, int(lead_id)),
        }

    def admin_list_messages(
        self,
        user: Mapping[str, Any] | None,
        query: Mapping[str, Any],
    ) -> list[dict[str, Any]]:
        require_admin(user)
        limit, offset = _page(query)
        clauses: list[str] = []
        params: list[Any] = []
        for key in ("status", "kind"):
            value = _query_value(query, key)
            if value:
                clauses.append(f"m.{key} = ?")
                params.append(value)
        where = f"where {' and '.join(clauses)}" if clauses else ""
        params.extend((limit, offset))
        rows = self._rows(
            f"""
            select m.*, l.company_name, l.contact_email
            from outreach_messages m
            join outreach_leads l on l.id = m.lead_id
            {where}
            order by m.created_at desc, m.id desc
            limit ? offset ?
            """,
            params,
        )
        return [_message_public(row) for row in rows]

    def admin_list_replies(
        self,
        user: Mapping[str, Any] | None,
        query: Mapping[str, Any],
    ) -> list[dict[str, Any]]:
        require_admin(user)
        limit, offset = _page(query)
        classification = _query_value(query, "classification")
        where = "where r.classification = ?" if classification else ""
        params: list[Any] = [classification] if classification else []
        params.extend((limit, offset))
        return self._rows(
            f"""
            select r.*, l.company_name
            from outreach_replies r
            join outreach_leads l on l.id = r.lead_id
            {where}
            order by r.received_at desc, r.id desc
            limit ? offset ?
            """,
            params,
        )

    def admin_list_trials(
        self,
        user: Mapping[str, Any] | None,
        query: Mapping[str, Any],
    ) -> list[dict[str, Any]]:
        require_admin(user)
        limit, offset = _page(query)
        status = _query_value(query, "status")
        where = "where t.status = ?" if status else ""
        params: list[Any] = [status] if status else []
        params.extend((limit, offset))
        rows = self._rows(
            f"""
            select t.*, l.company_name, l.domain
            from b2b_trial_codes t
            join outreach_leads l on l.id = t.lead_id
            {where}
            order by t.created_at desc, t.id desc
            limit ? offset ?
            """,
            params,
        )
        return [
            {
                **_trial_public(row),
                "company_name": row["company_name"],
                "domain": row["domain"],
            }
            for row in rows
        ]

    def admin_analytics(
        self,
        user: Mapping[str, Any] | None,
        query: Mapping[str, Any],
    ) -> dict[str, Any]:
        del query
        require_admin(user)
        metrics = self.store.dashboard_metrics()
        with self.store._connect() as con:
            trial = con.execute(
                """
                select
                  count(*) as issued,
                  count(*) filter (where visited_at is not null) as visited,
                  count(*) filter (where status = 'redeemed') as redeemed
                from b2b_trial_codes
                """
            ).fetchone()
        return {
            **metrics,
            "trials_issued": int(trial["issued"]),
            "trials_visited": int(trial["visited"]),
            "trials_redeemed": int(trial["redeemed"]),
        }

    def admin_list_suppressions(
        self,
        user: Mapping[str, Any] | None,
        query: Mapping[str, Any],
    ) -> list[dict[str, Any]]:
        require_admin(user)
        limit, offset = _page(query)
        return self._rows(
            """
            select id, email, domain, reason, source, created_at
            from outreach_suppressions
            order by created_at desc, id desc
            limit ? offset ?
            """,
            (limit, offset),
        )

    def admin_thread(
        self,
        user: Mapping[str, Any] | None,
        lead_id: int,
    ) -> dict[str, Any]:
        require_admin(user)
        messages = [
            _message_public(row)
            for row in self._rows(
            """
            select * from outreach_messages
            where lead_id = ?
            order by created_at asc, id asc
            """,
            (int(lead_id),),
            )
        ]
        replies = self._rows(
            """
            select * from outreach_replies
            where lead_id = ?
            order by received_at asc, id asc
            """,
            (int(lead_id),),
        )
        return {"messages": messages, "replies": replies}

    def admin_pause(self, user: Mapping[str, Any] | None) -> dict[str, Any]:
        require_admin(user)
        self.store.set_setting("outreach_paused", "1")
        return {"paused": True}

    def admin_resume(self, user: Mapping[str, Any] | None) -> dict[str, Any]:
        require_admin(user)
        self.store.set_setting("outreach_paused", "0")
        return {"paused": False}

    def admin_suppress(
        self,
        user: Mapping[str, Any] | None,
        body: Mapping[str, Any],
    ) -> dict[str, Any]:
        require_admin(user)
        email = str(body.get("email") or "")
        domain = str(body.get("domain") or "")
        reason = str(body.get("reason") or "admin")
        suppression_id = self.store.add_suppression(
            email,
            domain,
            reason,
            "admin",
        )
        return {"suppressed": True, "id": suppression_id}

    def admin_revoke_trial(
        self,
        user: Mapping[str, Any] | None,
        body: Mapping[str, Any],
    ) -> dict[str, Any]:
        require_admin(user)
        lead_id = int(body.get("lead_id") or 0)
        if not lead_id:
            raise ValueError("lead_id is required")
        return {"revoked": self.trial_service.revoke(lead_id)}

    def admin_resend_trial(
        self,
        user: Mapping[str, Any] | None,
        body: Mapping[str, Any],
    ) -> dict[str, Any]:
        require_admin(user)
        lead_id = int(body.get("lead_id") or 0)
        if not lead_id:
            raise ValueError("lead_id is required")
        self.trial_service.recover_active_code(lead_id)
        existing = self._rows(
            """
            select id from outreach_messages
            where lead_id = ? and kind = 'trial_resend'
            limit 1
            """,
            (lead_id,),
        )
        if not existing:
            lead = self.store.get_lead(lead_id)
            if lead is None:
                raise ValueError("lead not found")
            self.store.queue_message(
                lead_id=lead_id,
                kind="trial_resend",
                subject="Your iwanttoken DeepSeek trial",
                body_text="{{trial_url}}",
                scheduled_at=int(time.time()),
            )
        else:
            with self.store._connect() as con:
                con.execute(
                    """
                    update outreach_messages
                    set status = 'queued', scheduled_at = ?, sent_at = null,
                        graph_message_id = '', conversation_id = '',
                        error = '', updated_at = ?
                    where id = ?
                    """,
                    (
                        int(time.time()),
                        int(time.time()),
                        int(existing[0]["id"]),
                    ),
                )
        return {"queued": True, "lead_id": lead_id}

    def admin_record_complaint(
        self,
        user: Mapping[str, Any] | None,
        body: Mapping[str, Any],
    ) -> dict[str, Any]:
        require_admin(user)
        lead_id = int(body.get("lead_id") or 0)
        lead = self.store.get_lead(lead_id) if lead_id else None
        email = str(body.get("email") or (lead or {}).get("contact_email") or "")
        domain = str((lead or {}).get("domain") or "")
        if not email and not domain:
            raise ValueError("complaint identity is required")
        self.store.add_suppression(
            email,
            domain,
            "recipient complaint",
            "admin_complaint",
        )
        return {"recorded": True, "lead_id": lead_id or None}

    def _list_lead_rows(
        self,
        query: Mapping[str, Any],
    ) -> list[dict[str, Any]]:
        limit, offset = _page(query)
        filters = {
            key: _query_value(query, key)
            for key in (
                "status",
                "country",
                "segment",
                "contact_email",
                "domain",
                "min_score",
                "max_score",
                "search",
            )
            if _query_value(query, key)
        }
        if _query_value(query, "partner_candidate"):
            filters["partner_candidate"] = _query_value(
                query,
                "partner_candidate",
            ) in {"1", "true", "yes"}
        return self.store.list_leads(filters, limit=limit, offset=offset)

    def _customer_metrics(
        self,
        leads: list[Mapping[str, Any]],
    ) -> dict[int, dict[str, Any]]:
        lead_ids = [int(row["id"]) for row in leads]
        if not lead_ids:
            return {}
        placeholders = ",".join("?" for _ in lead_ids)
        with self.store._connect() as con:
            trials = con.execute(
                f"""
                select lead_id, redeemed_user_id
                from b2b_trial_codes
                where lead_id in ({placeholders})
                  and redeemed_user_id is not null
                """,
                lead_ids,
            ).fetchall()
        lead_by_id = {int(row["id"]): row for row in leads}
        lead_for_user = {
            int(row["redeemed_user_id"]): int(row["lead_id"]) for row in trials
        }
        user_ids = sorted({int(row["redeemed_user_id"]) for row in trials})
        if not user_ids:
            return {}
        ids_sql = ",".join(str(value) for value in user_ids)
        rows = self.query_json(
            f"""
            select coalesce(json_agg(row_to_json(result)), '[]'::json)
            from (
              select
                u.id as user_id,
                u.created_at as registered_at,
                (
                  select count(*)::int from api_keys k
                  where k.user_id = u.id and k.deleted_at is null
                ) as api_key_count,
                (
                  select min(logs.created_at) from usage_logs logs
                  where logs.user_id = u.id
                ) as first_api_call_at,
                (
                  select count(*)::int from usage_logs logs
                  where logs.user_id = u.id
                ) as request_count,
                coalesce((
                  select sum(
                    coalesce(logs.input_tokens, 0)
                    + coalesce(logs.output_tokens, 0)
                    + coalesce(logs.cache_creation_tokens, 0)
                    + coalesce(logs.cache_read_tokens, 0)
                    + coalesce(logs.image_output_tokens, 0)
                  ) from usage_logs logs
                  where logs.user_id = u.id
                ), 0)::bigint as total_tokens,
                coalesce((
                  select sum(logs.total_cost) from usage_logs logs
                  where logs.user_id = u.id
                ), 0)::text as total_usage_cost,
                coalesce((
                  select sum(po.pay_amount)
                  from payment_orders po
                  where po.user_id = u.id
                    and po.status = 'COMPLETED'
                    and po.payment_type <> 'b2b_trial'
                ), 0)::text as paid_recharge_total
              from users u
              where u.id in ({ids_sql})
            ) result;
            """
        )
        result: dict[int, dict[str, Any]] = {}
        for row in rows or []:
            item = dict(row)
            user_id = int(item["user_id"])
            lead_id = lead_for_user.get(user_id)
            lead = lead_by_id.get(lead_id or -1, {})
            item["lead_id"] = lead_id
            item["company_name"] = lead.get("company_name", "")
            result[user_id] = item
        return result

    def _rows(
        self,
        sql: str,
        params: Any = (),
    ) -> list[dict[str, Any]]:
        with self.store._connect() as con:
            rows = con.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

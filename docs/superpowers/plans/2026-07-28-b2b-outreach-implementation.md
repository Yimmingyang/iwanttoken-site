# iwanttoken Overseas B2B Outreach Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use $superpower-subagents (recommended) or $superpower-executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking via update_plan.

**Goal:** Build and safely launch an autonomous, low-volume overseas B2B lead discovery, Outlook outreach, reply handling, and single-use USD 5 trial system connected to the existing iwanttoken portal.

**Architecture:** Keep the existing Sub2API container unchanged. Extend the active Python portal service on port 8787 with focused SQLite-backed outreach modules, add a separate administrator UI at `admin.iwanttoken.online/outreach`, and run discovery/mail work in a systemd timer process. Use Microsoft Graph delegated OAuth for the personal Outlook mailbox, Brave Search API for discovery, deterministic scoring for send eligibility, and the existing Sub2API PostgreSQL database only for account credit and usage joins.

**Tech Stack:** Python 3.12, standard-library HTTP server, SQLite, PostgreSQL through the existing `psql` helper, Microsoft Graph and MSAL, Requests, Beautiful Soup, dnspython, Brave Search API, vanilla HTML/CSS/JavaScript, nginx, systemd, pytest.

---

## Delivery Order

1. Portal source control, B2B lead/trial storage, redemption, and admin API.
2. Customer trial page and administrator outreach console.
3. Outlook OAuth, message queue, sending, reply classification, and suppression.
4. Brave discovery, evidence collection, scoring, personalization, and scheduler.
5. Dry-run audit, compliance gate, limited production launch, and monitoring.

No live prospect email is sent before every task in phases 1-4 passes and the
production gate in Task 15 is explicitly enabled.

## File Map

### Existing files to bring under source control

- `portal/fulfill.py`: exact copy of the active server portal at
  `/home/ubuntu/stripe-fulfillment/fulfill.py`; keeps login, registration,
  Stripe, Resend, referral, monitoring, and Sub2API integration.
- `site/index.html`: copy of `iwanttoken-index.html`; customer-facing SPA.

### New portal modules

- `portal/outreach_store.py`: SQLite schema, transactions, status transitions,
  suppression, settings, and aggregate queries.
- `portal/outreach_trial.py`: opaque code creation, validation, redemption, and
  idempotent USD 5 Sub2API credit.
- `portal/outreach_api.py`: authenticated customer and administrator endpoint
  functions.
- `portal/outlook_graph.py`: encrypted MSAL cache and Microsoft Graph HTTP
  client.
- `portal/outlook_auth.py`: one-time device-code authorization command.
- `portal/outreach_mailer.py`: templates, queue scheduling, sending, follow-ups,
  and legal footer.
- `portal/outreach_replies.py`: reply polling, classification, suppression, and
  positive-intent trial response.
- `portal/brave_search.py`: Brave Search API adapter.
- `portal/lead_discovery.py`: public-page fetch, robots checks, evidence and
  business-email extraction.
- `portal/lead_scoring.py`: deterministic 100-point score and compliance gate.
- `portal/outreach_composer.py`: evidence-bounded LLM opener and message
  generation.
- `portal/outreach_worker.py`: one-cycle orchestrator and dry-run/production
  controls.
- `portal/requirements.txt`: pinned runtime and test dependencies.

### New user interfaces

- `outreach-admin/index.html`: administrator-only outreach console hosted at
  `admin.iwanttoken.online/outreach`.
- `assets/outreach/iwanttoken-b2b-poster-concept.png`: approved poster source;
  deployed as
  `/home/ubuntu/stripe-fulfillment/assets/iwanttoken-b2b-poster.png`.

### Tests and deployment

- `portal/tests/conftest.py`: isolated SQLite and fake Sub2API/Graph fixtures.
- `portal/tests/test_outreach_store.py`
- `portal/tests/test_outreach_trial.py`
- `portal/tests/test_outreach_api.py`
- `portal/tests/test_outlook_graph.py`
- `portal/tests/test_outreach_mailer.py`
- `portal/tests/test_outreach_replies.py`
- `portal/tests/test_lead_discovery.py`
- `portal/tests/test_lead_scoring.py`
- `portal/tests/test_outreach_composer.py`
- `portal/tests/test_outreach_worker.py`
- `tests/test_b2b_trial_ui.py`
- `tests/test_outreach_admin_ui.py`
- `deploy/stripe-fulfillment.service`
- `deploy/iwanttoken-outreach.service`
- `deploy/iwanttoken-outreach.timer`
- `deploy/nginx-outreach.conf`
- `scripts/deploy-outreach.ps1`

### Runtime files that are never committed

- `/home/ubuntu/stripe-fulfillment/events.sqlite3`
- `/home/ubuntu/stripe-fulfillment/outlook-token-cache.enc`
- `/home/ubuntu/stripe-fulfillment/env`
- Any API key, OAuth token, customer email export, or live lead database.

---

### Task 1: Synchronize The Active Deployment Into The Repository

**Files:**
- Create: `portal/fulfill.py`
- Create: `site/index.html`
- Create: `portal/requirements.txt`
- Modify: `.gitignore`

- [ ] **Step 1: Copy the active server source without copying secrets or data**

Run from the repository root:

```powershell
New-Item -ItemType Directory -Force portal,site | Out-Null
scp root@47.250.163.2:/home/ubuntu/stripe-fulfillment/fulfill.py portal/fulfill.py
Copy-Item iwanttoken-index.html site/index.html
```

Expected: both destination files exist; `portal/env` and `events.sqlite3` do not.

- [ ] **Step 2: Add deterministic dependencies**

Create `portal/requirements.txt`:

```text
beautifulsoup4==4.13.4
cryptography==41.0.7
dnspython==2.7.0
msal==1.32.3
pytest==8.4.1
requests==2.32.4
```

- [ ] **Step 3: Ignore runtime secrets and data**

Append to `.gitignore`:

```text
portal/env
portal/*.sqlite3
portal/*.enc
portal/orders.log
portal/.pytest_cache/
```

- [ ] **Step 4: Verify the synchronized source**

Run:

```powershell
python -m py_compile portal/fulfill.py
Select-String -Path portal/fulfill.py -Pattern 'HTTPServer.+8787'
Select-String -Path site/index.html -Pattern 'api.iwanttoken.online/v1'
```

Expected: compilation succeeds and both searches return matches.

- [ ] **Step 5: Commit**

```powershell
git add .gitignore portal/fulfill.py portal/requirements.txt site/index.html
git commit -m "chore: track active iwanttoken portal source"
```

---

### Task 2: Add The Outreach SQLite Store

**Files:**
- Create: `portal/outreach_store.py`
- Create: `portal/tests/conftest.py`
- Create: `portal/tests/test_outreach_store.py`

- [ ] **Step 1: Write failing schema and transition tests**

Create tests that initialize a temporary database and assert:

```python
def test_init_creates_all_outreach_tables(store):
    names = store.table_names()
    assert {
        "outreach_leads",
        "outreach_messages",
        "outreach_replies",
        "outreach_suppressions",
        "b2b_trial_codes",
        "outreach_settings",
        "outreach_runs",
    } <= names


def test_lead_status_transition_is_compare_and_swap(store):
    lead_id = store.insert_lead(company_name="Acme AI", domain="acme.ai")
    assert store.transition_lead(lead_id, "discovered", "qualified")
    assert not store.transition_lead(lead_id, "discovered", "queued")
```

- [ ] **Step 2: Run the tests and verify failure**

```powershell
python -m pytest portal/tests/test_outreach_store.py -v
```

Expected: import failure for `outreach_store`.

- [ ] **Step 3: Implement the schema**

`init_outreach_db(db_path)` must create the seven tables above with these
invariants:

```sql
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
```

Implement all writes with `with sqlite3.connect(db_path) as con` and explicit
parameterized SQL. Never interpolate lead or email values.

- [ ] **Step 4: Implement store methods**

Provide typed methods for:

```python
insert_lead(...)
upsert_discovered_lead(...)
get_lead(lead_id)
list_leads(filters, limit, offset)
transition_lead(lead_id, expected_status, new_status)
queue_message(...)
claim_due_messages(now, limit)
mark_message_sent(...)
record_reply(...)
add_suppression(email, domain, reason, source)
is_suppressed(email, domain)
set_setting(key, value)
get_setting(key, default="")
dashboard_metrics()
```

`claim_due_messages` must atomically change selected rows from `queued` to
`sending` before returning them.

- [ ] **Step 5: Run tests**

```powershell
python -m pytest portal/tests/test_outreach_store.py -v
```

Expected: all tests pass.

- [ ] **Step 6: Commit**

```powershell
git add portal/outreach_store.py portal/tests
git commit -m "feat: add outreach data store"
```

---

### Task 3: Implement Single-Use USD 5 Trial Codes

**Files:**
- Create: `portal/outreach_trial.py`
- Create: `portal/tests/test_outreach_trial.py`
- Modify: `portal/outreach_store.py`

- [ ] **Step 1: Write failing trial tests**

Cover:

```python
def test_issue_code_returns_raw_code_but_stores_only_hash(trial):
    raw = trial.issue(lead_id=7, email="buyer@example.com", now=1000)
    assert raw
    assert raw not in trial.store.dump_trial_row(7)["code_hash"]


def test_redeem_requires_matching_email(trial):
    raw = trial.issue(7, "buyer@example.com", now=1000)
    with pytest.raises(TrialError, match="email"):
        trial.redeem(raw, "other@example.com", user_id=11, now=1001)


def test_redeem_is_idempotent(trial):
    raw = trial.issue(7, "buyer@example.com", now=1000)
    first = trial.redeem(raw, "buyer@example.com", 11, now=1001)
    second = trial.redeem(raw, "buyer@example.com", 11, now=1002)
    assert first["credited"] is True
    assert second["credited"] is False
    assert trial.credit_calls == [(11, "b2b-trial:7", "5.00000000")]


def test_same_email_or_user_cannot_claim_a_second_lead_trial(trial):
    first = trial.issue(7, "buyer@example.com", now=1000)
    trial.redeem(first, "buyer@example.com", 11, now=1001)
    with pytest.raises(TrialError, match="already received"):
        trial.issue(8, "buyer@example.com", now=1002)
    with pytest.raises(TrialError, match="already received"):
        trial.redeem(
            trial.issue(9, "other@example.com", now=1003),
            "other@example.com",
            11,
            now=1004,
        )
```

- [ ] **Step 2: Verify failure**

```powershell
python -m pytest portal/tests/test_outreach_trial.py -v
```

Expected: import failure for `outreach_trial`.

- [ ] **Step 3: Implement code issue and validation**

Use:

```python
TRIAL_AMOUNT = Decimal("5.00000000")
TRIAL_TTL_SECONDS = 14 * 24 * 60 * 60


def hash_code(raw_code: str, secret: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        raw_code.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
```

Generate raw codes with `secrets.token_urlsafe(32)`. Store the HMAC hash for
lookup and store the active raw token only as Fernet ciphertext using
`OUTREACH_SECRET_KEY`. This encrypted value exists only so a failed automatic
reply or an administrator resend can reproduce the same URL. Clear
`code_ciphertext` immediately on redemption or revocation and during expiry
cleanup. Validation rejects missing, expired, revoked, redeemed-by-another-user,
email-mismatched, and previously rewarded email/user codes.

- [ ] **Step 4: Implement idempotent PostgreSQL credit**

Use a single PostgreSQL CTE keyed by `out_trade_no = b2b-trial:<lead_id>`:

```sql
with inserted as (
  insert into payment_orders (
    user_id, user_email, user_name, amount, pay_amount, payment_type,
    payment_trade_no, order_type, status, expires_at, paid_at, completed_at,
    client_ip, src_host, out_trade_no, provider_key, created_at, updated_at
  )
  values (
    :user_id, :email, :email, 5.00000000, 0, 'b2b_trial',
    :trade_no, 'balance', 'COMPLETED', now() + interval '1 day', now(), now(),
    '', 'b2b-outreach', :trade_no, 'b2b-outreach', now(), now()
  )
  on conflict (out_trade_no) where out_trade_no <> '' do nothing
  returning 1
)
update users
set balance = balance + 5.00000000, updated_at = now()
where id = :user_id and exists (select 1 from inserted)
returning id;
```

Do not increment `total_recharged` because the trial is not paid revenue.
Before the CTE, query `payment_orders` for either the normalized trial email or
user ID with `payment_type='b2b_trial'`; any existing row rejects redemption.

- [ ] **Step 5: Make SQLite completion retry-safe**

After the PostgreSQL CTE:

- If PostgreSQL returns a user ID, mark the code redeemed and return
  `credited=True`.
- If no row returns, query `payment_orders` by `out_trade_no`; if it exists for
  the same user, mark SQLite redeemed and return `credited=False`.
- Any mismatched user is an error and never changes SQLite.
- Two simultaneous attempts for the same code, email, or user produce exactly
  one PostgreSQL payment row and one balance increment.

- [ ] **Step 6: Run tests and commit**

```powershell
python -m pytest portal/tests/test_outreach_trial.py -v
git add portal/outreach_trial.py portal/outreach_store.py portal/tests/test_outreach_trial.py
git commit -m "feat: add single-use B2B trial credit"
```

---

### Task 4: Add Trial And Outreach Portal Endpoints

**Files:**
- Create: `portal/outreach_api.py`
- Create: `portal/tests/test_outreach_api.py`
- Modify: `portal/fulfill.py`

- [ ] **Step 1: Write failing API-function tests**

Test:

- Public code inspection returns company name, masked email, amount, and expiry.
- Public code inspection atomically records `visited_at` and increments
  `visit_count` without exposing the lead email.
- Redeem requires a valid portal bearer token.
- All `/portal/admin/outreach/*` functions reject non-admin users.
- Admin lead list never returns a raw trial code or Outlook token.
- Pause and resume settings require admin.

- [ ] **Step 2: Verify failure**

```powershell
python -m pytest portal/tests/test_outreach_api.py -v
```

- [ ] **Step 3: Implement endpoint functions**

`outreach_api.py` must expose:

```python
inspect_trial(body)
redeem_trial(user, body)
admin_dashboard(user, query)
admin_list_leads(user, query)
admin_lead_detail(user, lead_id)
admin_list_messages(user, query)
admin_list_replies(user, query)
admin_list_trials(user, query)
admin_analytics(user, query)
admin_list_suppressions(user, query)
admin_thread(user, lead_id)
admin_pause(user)
admin_resume(user)
admin_suppress(user, body)
admin_revoke_trial(user, body)
admin_resend_trial(user, body)
admin_record_complaint(user, body)
```

Use one `require_admin(user)` function that checks `user["role"] == "admin"`.
For redeemed trial leads, `admin_dashboard` and `admin_lead_detail` must join
Sub2API PostgreSQL by `redeemed_user_id` and return:

```text
registered_at
api_key_count
first_api_call_at
request_count
total_tokens
total_usage_cost
paid_recharge_total
```

Paid recharge excludes `payment_type='b2b_trial'`.

- [ ] **Step 4: Integrate modules into `fulfill.py`**

Add imports:

```python
from outreach_store import OutreachStore, init_outreach_db
from outreach_trial import OutreachTrialService
from outreach_api import OutreachAPI
```

Initialize with the existing `DB`, `RESET_SECRET`, `psql`, and `psql_json`.
Call `init_outreach_db(DB)` from `init_db()`.

Add routes:

```text
POST /portal/b2b-trial/inspect
POST /portal/b2b-trial/redeem
GET  /portal/admin/outreach/dashboard
GET  /portal/admin/outreach/leads
GET  /portal/admin/outreach/lead
GET  /portal/admin/outreach/messages
GET  /portal/admin/outreach/replies
GET  /portal/admin/outreach/trials
GET  /portal/admin/outreach/analytics
GET  /portal/admin/outreach/suppressions
GET  /portal/admin/outreach/thread
POST /portal/admin/outreach/pause
POST /portal/admin/outreach/resume
POST /portal/admin/outreach/suppress
POST /portal/admin/outreach/revoke-trial
POST /portal/admin/outreach/resend-trial
POST /portal/admin/outreach/complaint
```

Parse query strings with `urllib.parse.parse_qs`; do not hand-split query text.

- [ ] **Step 5: Extend registration without breaking ordinary referrals**

Read `b2b_trial_code` from the registration body. Before Sub2API registration,
inspect the code and require the registration email to match. After a successful
registration, call `redeem_trial`. If crediting fails after account creation,
return the account and `trial_pending=True` so the user can sign in and retry.

Ordinary registration with no B2B code must keep the current referral behavior.

- [ ] **Step 6: Run all portal tests**

```powershell
python -m pytest portal/tests/test_outreach_store.py portal/tests/test_outreach_trial.py portal/tests/test_outreach_api.py -v
python -m py_compile portal/fulfill.py portal/outreach_*.py
```

Expected: all pass.

- [ ] **Step 7: Commit**

```powershell
git add portal
git commit -m "feat: expose B2B trial and outreach admin APIs"
```

---

### Task 5: Add The Customer Trial Experience

**Files:**
- Modify: `site/index.html`
- Create: `tests/test_b2b_trial_ui.py`
- Modify: `test_customer_cost_labels.py`

- [ ] **Step 1: Write failing static-contract tests**

Assert the site contains:

```python
assert "function b2bTrialPage()" in html
assert "'/b2b/trial'" in html
assert "/portal/b2b-trial/inspect" in html
assert "/portal/b2b-trial/redeem" in html
assert "b2b_trial_code" in html
assert "USD 5 technical trial" in html
```

Also assert the raw code is never written to analytics, console output, or
visible HTML after redemption.

- [ ] **Step 2: Verify failure**

```powershell
python -m unittest tests.test_b2b_trial_ui -v
```

- [ ] **Step 3: Add `/b2b/trial` routing**

The page:

- Reads `code` through `URLSearchParams`.
- Calls `/portal/b2b-trial/inspect`.
- Shows company, masked email, USD 5 amount, expiry, and sign-in/register CTA.
- Stores the raw code only in `sessionStorage`.
- Prefills and locks the inspected email on registration.
- Passes `b2b_trial_code` in the registration request.
- Lets an existing signed-in matching user call the redeem endpoint.
- Replaces the URL with `/b2b/trial` after successful redemption.
- Shows clear expired, used, wrong-email, and revoked states.

- [ ] **Step 4: Keep language behavior complete**

Add English, Chinese, French, and Russian strings for the new page and error
states. The trial is always USD 5 because the campaign targets overseas B2B
customers; language selection does not convert this campaign credit to CNY.

- [ ] **Step 5: Run UI tests**

```powershell
python -m unittest tests.test_b2b_trial_ui test_customer_cost_labels -v
node -e "const fs=require('fs');const h=fs.readFileSync('site/index.html','utf8');const s=[...h.matchAll(/<script>([\\s\\S]*?)<\\/script>/g)].map(m=>m[1]).join('\\n');new Function(s);console.log('JavaScript syntax OK')"
```

- [ ] **Step 6: Commit**

```powershell
git add site/index.html tests test_customer_cost_labels.py
git commit -m "feat: add B2B trial claim experience"
```

---

### Task 6: Build The Administrator Outreach Console

**Files:**
- Create: `outreach-admin/index.html`
- Create: `tests/test_outreach_admin_ui.py`
- Create: `deploy/nginx-outreach.conf`

- [ ] **Step 1: Write failing administrator UI contract tests**

Assert:

- Login uses `/portal/login`.
- Every outreach data request sends the bearer token.
- Tabs exist for overview, leads, email queue, replies, trials, analytics, and
  suppression.
- Pause, resume, suppress, and revoke actions exist.
- Raw OAuth tokens and raw trial codes never appear.

- [ ] **Step 2: Implement the console**

Use the approved restrained visual system:

- Warm white work surface, near-black text, forest-green status/action color.
- Dense operational tables, no marketing hero, no decorative cards.
- Responsive desktop and mobile layouts.
- Lead detail contains score breakdown, evidence URLs, exact personalized line,
  message history, replies, trial state, user ID, recharge, and usage.
- Manual-review requests are visually distinct and cannot be auto-approved.

- [ ] **Step 3: Add nginx routing without changing Sub2API root**

`deploy/nginx-outreach.conf` must add inside the existing
`admin.iwanttoken.online` server block:

```nginx
location = /outreach {
    alias /home/ubuntu/iwanttoken-outreach-admin/index.html;
    default_type text/html;
}

location = /outreach/ {
    return 302 /outreach;
}

location /portal/ {
    proxy_pass http://127.0.0.1:8787;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

The existing `location /` must continue proxying to Sub2API.

- [ ] **Step 4: Test and commit**

```powershell
python -m unittest tests.test_outreach_admin_ui -v
git add outreach-admin deploy/nginx-outreach.conf tests/test_outreach_admin_ui.py
git commit -m "feat: add overseas outreach admin console"
```

---

### Task 7: Add Microsoft Graph Delegated OAuth

**Files:**
- Create: `portal/outlook_graph.py`
- Create: `portal/outlook_auth.py`
- Create: `portal/tests/test_outlook_graph.py`
- Modify: `portal/requirements.txt`

- [ ] **Step 1: Register the mailbox application**

Create one Microsoft identity application with:

- Supported account type: personal Microsoft accounts and organizational
  accounts.
- Public client flow enabled.
- Delegated permissions: `Mail.Send`, `Mail.ReadWrite`, `User.Read`.
- Authority used by the server: `https://login.microsoftonline.com/consumers`.

Do not create a client secret. Store only the application client ID in
`OUTLOOK_CLIENT_ID`.

- [ ] **Step 2: Write failing encrypted-cache and Graph tests**

Test:

- Plain access/refresh tokens never appear in the cache file.
- Silent token acquisition is used after initial device authorization.
- A 401 clears the access token and retries once.
- A 429 honors `Retry-After` once and then fails closed.
- Graph scopes are exactly the approved delegated scopes.

- [ ] **Step 3: Implement encrypted MSAL cache**

Use `msal.PublicClientApplication` and `msal.SerializableTokenCache`.
Encrypt serialized cache bytes with `cryptography.fernet.Fernet` and
`OUTLOOK_TOKEN_KEY`. Write with mode `0600` through a temporary file and
`os.replace`.

Required environment names:

```text
OUTLOOK_CLIENT_ID
OUTLOOK_SENDER_EMAIL
OUTLOOK_TOKEN_KEY
OUTLOOK_TOKEN_CACHE
```

- [ ] **Step 4: Implement one-time device authorization**

`python portal/outlook_auth.py` must print Microsoft's verification URI and
device code, wait for completion, verify `/me` matches
`OUTLOOK_SENDER_EMAIL`, save the encrypted cache, and exit nonzero on mismatch.

- [ ] **Step 5: Implement Graph methods**

```python
create_draft(to_email, subject, text_body, html_body="", headers=None)
send_draft(message_id)
get_message(message_id)
list_inbox_since(received_after, top=50)
reply(message_id, comment)
```

Use `https://graph.microsoft.com/v1.0`. Initial mail is text-only. The final
follow-up may use HTML and the approved poster as an inline attachment.

- [ ] **Step 6: Test and commit**

```powershell
python -m pytest portal/tests/test_outlook_graph.py -v
git add portal/outlook_graph.py portal/outlook_auth.py portal/requirements.txt portal/tests/test_outlook_graph.py
git commit -m "feat: add encrypted Outlook Graph connection"
```

---

### Task 8: Implement Compliant Message Queue And Follow-Ups

**Files:**
- Create: `portal/outreach_mailer.py`
- Create: `portal/tests/test_outreach_mailer.py`
- Modify: `portal/outreach_store.py`

- [ ] **Step 1: Write failing queue and compliance tests**

Cover:

- Maximum 10 initial messages per local calendar day.
- One active contact per domain.
- Only score 75+ and compliance-approved leads can queue.
- US messages require legal name, physical address, ad identification, and
  unsubscribe text.
- Canadian messages require a valid recorded consent basis.
- Follow-ups schedule at Day 3 and Day 7 only.
- Suppressed, bounced, complained, or replied leads never receive follow-ups.
- Missing configuration causes a hard stop, not a partial email.

- [ ] **Step 2: Implement exact templates**

Keep the approved subject:

```text
A DeepSeek option for {{company}}'s client builds
```

Use the approved body, append:

```text
This is a business solicitation from {{legal_business_name}}.
{{physical_postal_address}}
If this is not relevant, reply "unsubscribe" and I won't contact you again.
```

Configuration:

```text
OUTREACH_LEGAL_BUSINESS_NAME
OUTREACH_PHYSICAL_POSTAL_ADDRESS
OUTREACH_DAILY_LIMIT=10
OUTREACH_SEND_MODE=dry_run
OUTREACH_POSTER_PATH=/home/ubuntu/stripe-fulfillment/assets/iwanttoken-b2b-poster.png
```

- [ ] **Step 3: Implement scheduling**

Use `zoneinfo.ZoneInfo` and country-to-time-zone defaults:

- US: recipient region when known; otherwise `America/New_York`.
- Canada: recipient region when known; otherwise `America/Toronto`.
- Other approved English markets: stored IANA time zone.

Schedule between 09:30 and 15:30 Tuesday through Thursday. Spread messages with
a deterministic 17-43 minute interval. Do not send on configured holidays or
weekends.

- [ ] **Step 4: Implement send idempotency**

For each claimed message:

1. Recheck lead score, suppression, compliance, pause, and daily limit.
2. Create a Graph draft with `X-IWantToken-Lead-ID` and
   `X-IWantToken-Message-ID`.
3. Store Graph IDs before sending.
4. Send the draft.
5. Mark sent and queue the next follow-up only after Graph succeeds.
6. A retry with an existing Graph message ID inspects Graph rather than creating
   another draft.

- [ ] **Step 5: Test and commit**

```powershell
python -m pytest portal/tests/test_outreach_mailer.py -v
git add portal/outreach_mailer.py portal/outreach_store.py portal/tests/test_outreach_mailer.py
git commit -m "feat: queue compliant B2B outreach emails"
```

---

### Task 9: Implement Reply Monitoring And Automatic Trial Replies

**Files:**
- Create: `portal/outreach_replies.py`
- Create: `portal/tests/test_outreach_replies.py`

- [ ] **Step 1: Write failing classification/action tests**

Use fixed fixtures for:

- `test`, `interested`, `send details` -> `positive_trial`.
- `unsubscribe`, `remove me`, `not interested` -> `negative`.
- Out-of-office headers/body -> `out_of_office`.
- Contract, DPA, security, SLA, bulk discount, custom model -> `manual_review`.
- A clear request to resell, partner, or use the service across many client
  accounts -> `partnership_interest`.
- Postmaster/non-delivery reports -> `delivery_failure`.
- A recipient reply containing an explicit spam/report-abuse complaint ->
  `complaint`.
- Unknown -> `manual_review`.

Assert negative replies create suppression before any other action.

- [ ] **Step 2: Implement deterministic classification first**

Use normalized text and explicit phrase sets. Call the LLM only when no
deterministic rule matches. The LLM output schema is:

```json
{
  "classification": "positive_trial|partnership_interest|negative|out_of_office|delivery_failure|complaint|manual_review",
  "confidence": 0.0,
  "reason": "short evidence-based explanation"
}
```

Only auto-act on LLM classification when confidence is at least `0.92`;
otherwise use `manual_review`.
`partnership_interest` always enters manual review after being highlighted in
the administrator console. `delivery_failure` suppresses the address and
contributes to the hard-bounce circuit breaker.
`complaint` immediately suppresses the address and domain, stores
`last_complaint_at`, and globally pauses outreach.

- [ ] **Step 3: Implement positive trial response**

Issue the code before composing the reply. Send:

```text
Hi {{first_name}},

Thanks for the interest. Here is your single-use $5 technical trial:
{{trial_url}}

It is tied to {{masked_email}} and expires in 14 days. After registration, you
can create a private API key and use:

Base URL: https://api.iwanttoken.online/v1
Model: deepseek-v4-flash

Best,
Yang
```

Retries must reuse the existing lead trial record and URL.

- [ ] **Step 4: Implement mailbox cursor**

Store the latest processed `receivedDateTime` and Graph message ID in
`outreach_settings`. Record each reply by unique Graph message ID before action.
After a crash, replaying the inbox may not send a second trial response.

Microsoft Graph for a personal Outlook mailbox does not expose a complete
provider feedback-loop complaint feed. Implementable complaint inputs are:

1. An explicit complaint received as a reply and classified as `complaint`.
2. An administrator entering a complaint through the admin complaint endpoint.

Do not claim provider-level complaint monitoring. Both supported inputs trigger
the same immediate global pause.

- [ ] **Step 5: Test and commit**

```powershell
python -m pytest portal/tests/test_outreach_replies.py -v
git add portal/outreach_replies.py portal/tests/test_outreach_replies.py
git commit -m "feat: process outreach replies safely"
```

---

### Task 10: Add Brave Search And Public Evidence Collection

**Files:**
- Create: `portal/brave_search.py`
- Create: `portal/lead_discovery.py`
- Create: `portal/tests/test_lead_discovery.py`

- [ ] **Step 1: Write failing search/fetch tests**

Mock:

- Brave success, 401, 429, timeout, and empty results.
- `robots.txt` deny.
- Oversized, non-HTML, redirect-to-private-IP, and timeout responses.
- Visible `mailto:` business address.
- Personal Gmail/Yahoo/Outlook addresses rejected.
- Same-domain public business addresses accepted with source URL.
- A same-domain address with no MX record is rejected.

- [ ] **Step 2: Implement Brave adapter**

Use:

```text
GET https://api.search.brave.com/res/v1/web/search
X-Subscription-Token: BRAVE_SEARCH_API_KEY
```

Parameters: `count=20`, `search_lang=en`, `safesearch=strict`, and country
`us`, `ca`, `gb`, or `au`. Use no more than five search requests per daily run.

Initial queries:

```text
"AI automation agency" "OpenAI" clients
"chatbot development agency" "OpenAI integration"
"AI software development studio" agents
"LLM application development" agency
"generative AI consulting" software studio
```

- [ ] **Step 3: Implement safe public-page fetch**

- Resolve DNS before fetch and reject loopback, private, link-local, and
  reserved IPs.
- Honor `robots.txt`.
- Use HTTPS only.
- Allow at most three pages per domain: home, services/product, contact.
- Timeout at 10 seconds, maximum 1 MiB response, HTML only.
- User agent identifies `iwanttoken-research` and provides the website.
- Never submit forms, bypass authentication, or access login-gated pages.

- [ ] **Step 4: Extract evidence and business contact**

Return:

```python
{
    "company_name": str,
    "domain": str,
    "country": str,
    "segment_signals": list[str],
    "service_evidence": list[{"url": str, "text": str}],
    "contact_name": str,
    "contact_email": str,
    "contact_source_url": str,
    "anti_solicitation_found": bool,
    "last_updated_signal": str,
}
```

Prefer founder, technical lead, partnerships, `hello@`, or `contact@` addresses
on the company domain. Reject role addresses that indicate support tickets,
privacy, abuse, billing, careers, or legal.
Resolve MX records with dnspython and store the verification timestamp. MX
verification is necessary but is not treated as proof that an individual
mailbox exists.

- [ ] **Step 5: Test and commit**

```powershell
python -m pytest portal/tests/test_lead_discovery.py -v
git add portal/brave_search.py portal/lead_discovery.py portal/tests/test_lead_discovery.py
git commit -m "feat: discover public B2B lead evidence"
```

---

### Task 11: Add Deterministic Scoring And Compliance Eligibility

**Files:**
- Create: `portal/lead_scoring.py`
- Create: `portal/tests/test_lead_scoring.py`

- [ ] **Step 1: Write failing score fixtures**

Fixtures must prove:

- Strong AI agency with case study and business email scores 75+.
- Generic web agency with no AI evidence scores below 75.
- Personal email scores zero and is ineligible.
- Canada without stored consent basis is ineligible.
- Canada with public address, no anti-solicitation statement, and role relevance
  may be eligible with `conspicuous_publication`.
- Excluded industries are always ineligible.
- An AI agency scoring at least 90 with evidence of multiple client builds is
  marked as a partner candidate.

- [ ] **Step 2: Implement the score**

Use this fixed rubric:

```text
+25 explicit AI automation/chatbot/agent services
+15 explicit OpenAI/LLM integration
+15 relevant client case study
+10 active product, case study, or article in last 12 months
+10 public same-domain business email
+10 founder/technical/partnerships role match
+10 company size 2-100
+05 United States or approved secondary English market
-20 no relevant service evidence
-30 no same-domain business email
-40 anti-solicitation statement
-100 excluded industry or private/personal email
```

Clamp to 0-100. Eligibility requires score >= 75, all mandatory evidence,
country compliance, and no suppression.
Set `partner_candidate=1` only when the lead is an AI agency, scores at least
90, and has explicit public evidence that it delivers AI work for multiple
clients.

- [ ] **Step 3: Persist score breakdown**

Store the list of rule IDs, points, and evidence URLs in `evidence_json`.
The administrator UI must be able to explain the exact total.

- [ ] **Step 4: Test and commit**

```powershell
python -m pytest portal/tests/test_lead_scoring.py -v
git add portal/lead_scoring.py portal/tests/test_lead_scoring.py
git commit -m "feat: score and gate outreach leads"
```

---

### Task 12: Add Evidence-Bounded Personalization

**Files:**
- Create: `portal/outreach_composer.py`
- Create: `portal/tests/test_outreach_composer.py`

- [ ] **Step 1: Write failing output-validation tests**

Reject output that:

- Mentions facts absent from stored evidence.
- Claims official direct access, smartest model, lowest price, SLA, or unsupported
  models.
- Exceeds 120 words before the legal footer.
- Omits the China-based provider statement, USD 5 reply CTA, or unsubscribe.
- Produces malformed JSON.
- Uses the ordinary retail body for a partner candidate.

- [ ] **Step 2: Implement the OpenAI-compatible LLM client**

Configuration:

```text
OUTREACH_LLM_BASE_URL
OUTREACH_LLM_API_KEY
OUTREACH_LLM_MODEL
```

Call `/chat/completions` with temperature `0.2`, timeout `30`, and JSON response
format when supported. Never log the API key or raw customer email.

- [ ] **Step 3: Use an evidence-only prompt**

The system prompt must state:

```text
Write one concise B2B outreach opener and body using only the supplied evidence.
Do not infer clients, team size, technology, results, location, or needs.
Do not use superlatives. Do not claim official direct access. Return JSON with
subject, opener, and body. If evidence is insufficient, return
{"eligible": false, "reason": "..."}.
```

Validate every named phrase against normalized evidence. If validation fails,
do not queue the lead.

For `partner_candidate=1`, use a separate body that asks whether the agency
wants a low-cost DeepSeek option across client builds. It may still offer the
USD 5 technical trial, but it must not promise commission, resale rights,
volume pricing, white labeling, or contractual terms.

- [ ] **Step 4: Test and commit**

```powershell
python -m pytest portal/tests/test_outreach_composer.py -v
git add portal/outreach_composer.py portal/tests/test_outreach_composer.py
git commit -m "feat: compose evidence-bounded outreach"
```

---

### Task 13: Build The Daily Worker And Safety Circuit Breakers

**Files:**
- Create: `portal/outreach_worker.py`
- Create: `portal/tests/test_outreach_worker.py`
- Create: `deploy/iwanttoken-outreach.service`
- Create: `deploy/iwanttoken-outreach.timer`

- [ ] **Step 1: Write failing worker tests**

Assert:

- `dry_run` discovers, verifies, scores, and composes but sends nothing.
- Global pause prevents discovery and sending.
- Mailbox auth, portal health, or upstream API failure prevents sends.
- Hard-bounce rate above 3 percent pauses the system.
- Any complaint signal pauses the system.
- Fewer than 10 qualified leads results in fewer sends.
- A second run is idempotent.

- [ ] **Step 2: Implement one-cycle order**

```python
def run_cycle(now):
    assert_runtime_configuration()
    health = check_dependencies()
    enforce_circuit_breakers(health)
    poll_and_process_replies(now)
    discover_and_score_candidates(now)
    queue_eligible_initial_messages(now)
    queue_due_followups(now)
    send_due_messages(now)
    record_run_summary(now)
```

Replies are always processed before new sends so an unsubscribe received since
the previous cycle cannot race with a follow-up.
Calculate hard-bounce rate over messages sent in the rolling previous 30 days:
`delivery_failure_count / sent_count`. A value above `0.03` pauses immediately,
including at low volume; this deliberately favors sender safety.

- [ ] **Step 3: Add CLI**

Support:

```text
python outreach_worker.py --mode dry-run --once
python outreach_worker.py --mode production --once
python outreach_worker.py --health
```

The environment remains authoritative; a CLI flag cannot override a global
pause or missing compliance fields.

- [ ] **Step 4: Add systemd units**

`iwanttoken-outreach.service`:

```ini
[Unit]
Description=IWantToken overseas outreach worker
After=network-online.target stripe-fulfillment.service
Wants=network-online.target

[Service]
Type=oneshot
User=ubuntu
WorkingDirectory=/home/ubuntu/stripe-fulfillment
EnvironmentFile=/home/ubuntu/stripe-fulfillment/env
ExecStart=/home/ubuntu/stripe-fulfillment/.venv/bin/python /home/ubuntu/stripe-fulfillment/outreach_worker.py --mode production --once
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=/home/ubuntu/stripe-fulfillment
```

`iwanttoken-outreach.timer`:

```ini
[Unit]
Description=Run IWantToken outreach worker every 30 minutes

[Timer]
OnCalendar=*:0/30
Persistent=true
RandomizedDelaySec=120

[Install]
WantedBy=timers.target
```

- [ ] **Step 5: Test and commit**

```powershell
python -m pytest portal/tests/test_outreach_worker.py -v
git add portal/outreach_worker.py portal/tests/test_outreach_worker.py deploy
git commit -m "feat: automate safe outreach cycles"
```

---

### Task 14: Build Reproducible Backup And Deployment

**Files:**
- Create: `scripts/deploy-outreach.ps1`
- Modify: `deploy/stripe-fulfillment.service`

- [ ] **Step 1: Make the deployment script refuse a dirty or failing build**

The script must:

1. Run all Python, static UI, and JavaScript syntax tests.
2. Require a clean committed Git state for tracked files.
3. Create a timestamped remote backup of:
   - `/home/ubuntu/stripe-fulfillment`
   - `/home/ubuntu/iwanttoken-site/index.html`
   - `/etc/nginx/sites-available/iwanttoken`
   - both systemd unit files.
4. Never include `env`, SQLite, token cache, logs, or PostgreSQL data in an
   upload archive.
5. Upload to temporary paths and use atomic renames.
6. Copy `assets/outreach/iwanttoken-b2b-poster-concept.png` to
   `/home/ubuntu/stripe-fulfillment/assets/iwanttoken-b2b-poster.png`.
7. Create `/home/ubuntu/stripe-fulfillment/.venv` and install pinned
   requirements.
8. Run `python -m py_compile`, `nginx -t`, and systemd unit verification before
   restart.
9. Restart the portal, leave the outreach timer disabled, and run health checks.

- [ ] **Step 2: Update the portal systemd unit**

Change `ExecStart` to the venv interpreter and add:

```ini
User=ubuntu
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=/home/ubuntu/stripe-fulfillment
```

Ensure files are owned by `ubuntu:ubuntu`; nginx only needs read access to
static files.

- [ ] **Step 3: Test deployment in dry-run mode**

```powershell
powershell -ExecutionPolicy Bypass -File scripts/deploy-outreach.ps1 -DryRun
```

Expected: tests and packaging complete; no SSH mutation occurs.

- [ ] **Step 4: Commit**

```powershell
git add scripts deploy
git commit -m "ops: add reproducible outreach deployment"
```

---

### Task 15: End-To-End Verification And Controlled Launch

**Files:**
- Create: `docs/outreach-runbook.md`
- Modify: `portal/tests/test_outreach_worker.py`

- [ ] **Step 1: Run the complete local test suite**

```powershell
python -m pytest portal/tests -v
python -m unittest tests.test_b2b_trial_ui tests.test_outreach_admin_ui test_customer_cost_labels -v
node -e "const fs=require('fs');for(const f of ['site/index.html','outreach-admin/index.html']){const h=fs.readFileSync(f,'utf8');const s=[...h.matchAll(/<script>([\\s\\S]*?)<\\/script>/g)].map(m=>m[1]).join('\\n');new Function(s)};console.log('JavaScript syntax OK')"
```

Expected: all pass.

- [ ] **Step 2: Deploy with sending disabled**

Set:

```text
OUTREACH_SEND_MODE=dry_run
```

Deploy and verify:

```text
https://iwanttoken.online/health
https://iwanttoken.online/b2b/trial?code=invalid
https://admin.iwanttoken.online/outreach
```

- [ ] **Step 3: Complete required external configuration**

Before production:

- Add a Brave Search API subscription token.
- Add the dedicated outreach LLM key.
- Complete Microsoft device-code authorization for the Outlook sender.
- Configure legal business name and valid physical postal address.
- Confirm sender-domain SPF, DKIM, and DMARC.
- Confirm poster image and exact email footer.

The worker health endpoint must report all six as ready.

- [ ] **Step 4: Run internal synthetic flow**

Use two addresses controlled by the owner:

1. Import a synthetic US agency lead.
2. Dry-run the score and generated email.
3. Temporarily allow only the controlled recipient.
4. Send one initial email.
5. Reply `test`.
6. Confirm one automatic reply and one trial URL.
7. Register through the URL.
8. Confirm exactly USD 5 is credited once.
9. Call `deepseek-v4-flash`.
10. Confirm the admin UI shows the lead, thread, registration, first call, cost,
    and no duplicate credit.
11. Reply `unsubscribe` from the second controlled address and confirm permanent
    suppression.

- [ ] **Step 5: Run a 48-hour dry-run discovery audit**

Review every discovered lead, evidence URL, email source, score, consent basis,
and composed message. Require zero invented facts, zero personal addresses, and
zero ineligible Canadian contacts.

- [ ] **Step 6: Enable a two-email production canary**

Set `OUTREACH_SEND_MODE=production` and `OUTREACH_DAILY_LIMIT=2`.
Enable the timer. After 24 hours, verify no hard bounce, complaint, duplicate,
or compliance failure.

- [ ] **Step 7: Raise to the approved daily limit**

Increase in this order:

```text
Day 1-2: 2 initial emails/day
Day 3-4: 5 initial emails/day
Day 5+: 10 initial emails/day
```

Never increase after a hard bounce or negative deliverability signal.

- [ ] **Step 8: Write the operator runbook**

Document:

- Pause/resume.
- Outlook reauthorization.
- Brave/LLM key rotation.
- Suppression and trial revocation.
- Bounce/complaint response.
- Backup restore.
- Manual-review handling.
- Daily metrics and acceptable thresholds.

- [ ] **Step 9: Final verification and commit**

```powershell
git add docs/outreach-runbook.md
git commit -m "docs: add outreach operations runbook"
git status --short
```

Expected: only intentionally untracked files remain.

---

## Verification Matrix

| Requirement | Verification |
|---|---|
| Find suitable overseas B2B prospects | Brave adapter fixtures plus 48-hour dry-run evidence audit |
| US/Canada priority | Country-specific queries, score rules, and compliance tests |
| AI agencies and software studios | Segment evidence and 75-point score gate |
| Ten messages per day | Queue tests and production configuration |
| Yang founder identity | Exact template snapshot |
| China-based positioning | Composer validation |
| No unsupported superlatives | Forbidden-claim validator |
| Reply-triggered USD 5 trial | Reply fixture through live internal registration |
| Website/account synchronization | Trial payment record, account balance, key, usage, and admin joins |
| Administrator visibility | Admin API and UI contract tests |
| Automatic opt-out and bounce protection | Reply and worker circuit-breaker tests |
| No hidden open tracking | Static message inspection |
| Outlook password not stored | Delegated OAuth and encrypted token-cache test |
| No live send before approval | Dry-run default and production health gate |

## External Inputs Required Before Production

These are configuration values, not implementation decisions:

- Microsoft application client ID and one-time delegated mailbox consent.
- Brave Search API token.
- Dedicated outreach LLM API key and model.
- Legal business name.
- Valid physical postal address.

The complete system can be built, deployed, and tested in dry-run mode before
these values are supplied. Live sending must remain disabled until all are
present and verified.

## Official References

- Microsoft Graph mail API:
  `https://learn.microsoft.com/en-us/graph/api/resources/mail-api-overview`
- Microsoft device authorization:
  `https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-device-code`
- Microsoft Graph `sendMail`:
  `https://learn.microsoft.com/en-us/graph/api/user-sendmail`
- Brave Search API:
  `https://api-dashboard.search.brave.com/api-reference/web/search/get`
- FTC CAN-SPAM compliance:
  `https://www.ftc.gov/business-guidance/resources/can-spam-act-compliance-guide-business`
- CRTC CASL implied consent guidance:
  `https://crtc.gc.ca/eng/com500/guide.htm`

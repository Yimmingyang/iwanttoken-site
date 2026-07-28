# IWantToken Overseas Outreach Operations Runbook

## 1. Purpose And Safety Boundary

This runbook covers the overseas B2B lead discovery, Outlook outreach, reply
handling, suppression, and single-use USD 5 trial workflow.

The system is **not production-ready merely because it is deployed or its
health command succeeds**. A production launch requires both:

1. Runtime health: Outlook mailbox, customer portal, and upstream API are
   healthy.
2. Operator approval: every item in the external configuration and controlled
   launch checklists below is complete.

The deployment process intentionally leaves `iwanttoken-outreach.timer`
disabled. Keep it disabled until the 48-hour dry-run audit and the internal
synthetic flow have passed.

> **Hard production prohibition:** do not set production mode or enable the
> timer without a truthful legal business name and a valid physical postal
> address. A mailbox name, website URL, virtual label, or invented address is
> not a substitute.

This document is an operational checklist, not legal advice. The operator is
responsible for confirming that each recipient and campaign complies with the
laws that apply to the sender and recipient.

## 2. Paths, Services, And Access

Production paths:

| Item | Path or service |
| --- | --- |
| Portal and outreach code | `/home/ubuntu/stripe-fulfillment` |
| Environment file | `/home/ubuntu/stripe-fulfillment/env` |
| Outreach database | `OUTREACH_DB_PATH`, normally an SQLite file in the portal directory |
| Outlook encrypted cache | `OUTLOOK_TOKEN_CACHE` |
| Customer site | `/home/ubuntu/iwanttoken-site/index.html` |
| Outreach admin site | `/home/ubuntu/iwanttoken-outreach-admin/index.html` |
| Portal service | `stripe-fulfillment.service` |
| Outreach worker | `iwanttoken-outreach.service` |
| Outreach schedule | `iwanttoken-outreach.timer` |
| Deployment backups | `/home/ubuntu/backups/outreach-<timestamp>` |

The admin console is available at
`https://admin.iwanttoken.online/outreach`. Use a Sub2API administrator account;
never share the administrator bearer token or store it in this repository.

## 3. Default State And Immediate Pause

### 3.1 Verify The Safe Default

After every deployment:

```bash
sudo systemctl disable --now iwanttoken-outreach.timer
sudo systemctl is-enabled iwanttoken-outreach.timer
sudo systemctl is-active iwanttoken-outreach.timer
```

Expected results are `disabled` and `inactive`.

The environment must contain:

```text
OUTREACH_SEND_MODE=dry_run
```

The service command includes `--mode production`, but the environment is the
upper safety gate: a command-line request cannot override `dry_run`.

### 3.2 Pause

Use the **暂停发信** action in the outreach admin console. Then disable the timer:

```bash
sudo systemctl disable --now iwanttoken-outreach.timer
```

Confirm the dashboard shows a paused state. Existing Graph requests cannot be
recalled, but no new messages may be sent.

Pause immediately for any of these conditions:

- Any explicit recipient complaint or administrator-recorded complaint.
- Rolling 30-day hard-bounce rate above 3%.
- A suspected duplicate, wrong recipient, personal email, or consent failure.
- A removed or inaccurate legal footer.
- Outlook account mismatch, unexpected mailbox access, or token-cache concern.
- Brave or LLM output containing invented facts.
- Portal, upstream API, mailbox, or database health failure.
- Unexpected message volume or a daily limit higher than the approved stage.

### 3.3 Resume

Do not resume by clearing only the visible alert. Complete this sequence:

1. Keep the timer disabled.
2. Identify and document the pause reason.
3. Add affected addresses or domains to the suppression list.
4. Resolve the underlying configuration, deliverability, or content issue.
5. Run the worker health check and one dry-run cycle.
6. Review all pending messages and manual-review items.
7. Use **恢复发信** in the admin console.
8. Resume at the previous approved daily limit, never at a higher limit.
9. Enable the timer only if the production checklist remains complete.

```bash
cd /home/ubuntu/stripe-fulfillment
set -a
. ./env
set +a
./.venv/bin/python outreach_worker.py --mode dry-run --health
./.venv/bin/python outreach_worker.py --mode dry-run --once
```

If the pause was caused by a complaint or hard bounce, require a fresh
operator review before enabling the timer.

## 4. Required External Configuration

Store values only in the protected production environment file. Never put
secrets in Git, screenshots, tickets, logs, or this runbook.

### 4.1 Discovery And Composition

- `BRAVE_SEARCH_API_KEY`: active Brave Search API subscription token.
- `OUTREACH_LLM_BASE_URL`: OpenAI-compatible HTTPS endpoint.
- `OUTREACH_LLM_API_KEY`: dedicated outreach-only API key.
- `OUTREACH_LLM_MODEL`: supported model identifier.
- `OUTREACH_SECRET_KEY`: long random secret for trial-code protection.

The LLM key must be dedicated to outreach and restricted by provider controls
where available. Missing or invalid LLM configuration falls back to a safe
template; it is not permission to send unreviewed copy.

### 4.2 Outlook Delegated OAuth

- `OUTLOOK_CLIENT_ID`: Microsoft Entra public client application ID.
- `OUTLOOK_SENDER_EMAIL`: exact authorized sending mailbox.
- `OUTLOOK_TOKEN_KEY`: strong Fernet-compatible encryption key.
- `OUTLOOK_TOKEN_CACHE`: absolute path to the encrypted token cache.

The Entra application must support personal Microsoft accounts and device-code
flow, with delegated `Mail.Send`, `Mail.ReadWrite`, and `User.Read`
permissions. Do not create or store an Outlook password or client secret.

### 4.3 Legal And Campaign Controls

- `OUTREACH_LEGAL_BUSINESS_NAME`: truthful legal sender identity.
- `OUTREACH_PHYSICAL_POSTAL_ADDRESS`: valid physical postal address.
- `OUTREACH_SEND_MODE=dry_run` until launch approval.
- `OUTREACH_DAILY_LIMIT=2` for the first production stage.
- `OUTREACH_DB_PATH`: explicit persistent SQLite path.
- `OUTREACH_PORTAL_HEALTH_URL`: normally the local portal health URL.
- `OUTREACH_UPSTREAM_HEALTH_URL`: normally the local Sub2API health URL.

The exact sender name must remain `Yang, Founder at iwanttoken`, and the
approved initial subject is:

```text
A DeepSeek option for {{company}}'s client builds
```

The first message is text-only. The approved poster is reserved for a final
follow-up or a positive reply.

### 4.4 Domain And Content Checks

Before production, manually confirm:

- SPF authorizes the actual sending infrastructure.
- DKIM signing passes for the sender.
- DMARC exists and aligns with the sender.
- The From identity and reply address are accurate.
- The footer contains the legal business name, physical postal address, and a
  working reply-to-unsubscribe instruction.
- The poster is the approved asset and contains no unsupported claim.
- Copy mentions only models and capabilities actually sold by IWantToken.
- No claim says "official direct", "smartest", "lowest price", or promises an
  unsupported SLA.

The worker health command checks mailbox, portal, and upstream runtime health.
It does not replace the legal, DNS, poster, or footer checks in this section.

## 5. Outlook Authorization And Reauthorization

### 5.1 Initial Authorization

Keep the timer disabled and run as the service user:

```bash
sudo -u ubuntu -H bash
cd /home/ubuntu/stripe-fulfillment
set -a
. ./env
set +a
./.venv/bin/python outlook_auth.py
```

Open the displayed Microsoft verification URL on a trusted device and enter the
device code. Sign in only to the mailbox matching `OUTLOOK_SENDER_EMAIL`.
Authorization fails and removes the cache if the mailbox identity does not
match.

After authorization:

```bash
./.venv/bin/python outreach_worker.py --mode dry-run --health
```

Expected: mailbox, portal, and upstream are all healthy.

### 5.2 Reauthorization

Reauthorize after permission revocation, account change, repeated 401 errors,
or token-cache corruption:

1. Pause outreach and disable the timer.
2. Back up the encrypted cache for incident evidence; do not open or print it.
3. Remove the active cache file.
4. Run `outlook_auth.py` and verify the exact mailbox.
5. Run health and dry-run checks.
6. Review the last mailbox cursor and recent reply processing for duplicates.
7. Resume only after the checks pass.

### 5.3 Rotate `OUTLOOK_TOKEN_KEY`

The old cache cannot be decrypted with a new key. Therefore:

1. Pause and disable the timer.
2. Back up the current encrypted cache.
3. Replace `OUTLOOK_TOKEN_KEY` in the protected environment file.
4. Remove the old active cache.
5. Reauthorize with `outlook_auth.py`.
6. Verify cache ownership is `ubuntu` and permissions are no broader than
   `0600`.
7. Run health and dry-run checks before resuming.

## 6. Brave And LLM Key Rotation

For either key:

1. Pause outreach and disable the timer.
2. Create a replacement key with the minimum necessary permissions and quota.
3. Update the protected environment file without printing the value.
4. Run one worker health check and one dry-run cycle.
5. Inspect discovery evidence and composed copy in the admin console.
6. Revoke the old provider key.
7. Record rotation date, owner, and provider key identifier, never the secret.

For an LLM base URL or model change, rerun the full copy review: evidence
citations, subject, 120-word body limit, legal footer, unsupported claims, and
partner-candidate wording.

For a Brave key change, confirm a successful response, no 401/429 condition,
and no unexpected quota increase. The collector must still obey `robots.txt`,
reject private network targets, and use only public business contact evidence.

## 7. Suppression, Unsubscribe, And Trial Revocation

### 7.1 Add A Suppression

Use **新增抑制** in the admin console. Prefer email-level suppression for a
single opt-out and domain-level suppression for an explicit organization-wide
complaint or prohibition.

Suppress immediately when:

- The recipient says stop, unsubscribe, remove me, or equivalent.
- The address hard-bounces.
- The recipient explicitly complains about spam or abuse.
- The website states that the address must not receive solicitations.
- The contact is personal, unrelated to the role, or lacks a valid Canadian
  consent basis.

Suppression is permanent unless the same person gives documented, affirmative
permission to reverse it. Do not delete suppression records merely to retry a
campaign.

### 7.2 Revoke A Trial

In **试用**, choose **撤销** for the affected active trial. Revocation clears the
recoverable trial-code ciphertext and prevents later redemption. It does not
remove credit that was already redeemed; any credited-account adjustment
requires a separate, documented administrator action.

Use revocation for a wrong recipient, suspected abuse, duplicate campaign,
expired commercial discussion, or an explicit opt-out before redemption.

### 7.3 Trial Integrity Checks

- One trial per lead, email, and user.
- Credit is exactly USD 5 and is idempotent.
- Trial links must never appear in admin list responses, logs, or tickets.
- A retry may reuse the same active trial URL; it must not issue a second trial.
- Registration, redemption, and first API use must be attributable to the same
  lead.

## 8. Bounce And Complaint Response

### 8.1 Hard Bounce

The system suppresses the original recipient and records the hard-bounce time.
The rolling 30-day hard-bounce rate is:

```text
hard-bounced outreach recipients / sent outreach messages
```

If the rate is above 3%, the circuit breaker pauses outreach. Even one hard
bounce blocks advancement to the next launch stage.

Operator response:

1. Disable the timer.
2. Confirm the bounced address is suppressed.
3. Check the source page, MX result, address spelling, and evidence date.
4. Review all queued leads from the same source or discovery query.
5. Remove or suppress unreliable addresses and domains.
6. Stay at or reduce the daily limit after remediation.

### 8.2 Complaint

Supported complaint signals are:

1. An explicit complaint received as a recipient reply.
2. A complaint entered by an administrator in the outreach admin API.

Microsoft Graph personal mailbox access does not provide a complete
provider-wide complaint feedback loop. Do not claim that it does.

Any supported complaint signal must:

- Suppress the recipient email and domain.
- Pause outreach immediately.
- Stop progression to a higher daily limit.
- Trigger manual review of the full thread, source evidence, footer, and target
  criteria.

Do not resume until the complaint is documented, the affected domain is
suppressed, and the operator has reviewed all pending recipients for the same
failure pattern.

## 9. Manual Review Queue

Replies involving partnerships, contracts, DPA, SLA, security review, custom
pricing, unsupported models, or low-confidence classification require manual
review. The automatic-action confidence threshold is 0.92.

For every manual-review item:

1. Open the complete thread and original evidence.
2. Confirm the sender, recipient, company, and lead are correctly linked.
3. Check whether the recipient requested an opt-out or introduced a complaint.
4. Never promise a model, SLA, compliance certification, discount, or contract
   term that is not approved.
5. Draft a human response; do not reuse the cold-email automation blindly.
6. Record the resolution and suppress when the recipient declines.

Partnership interest is not an automatic-send event. It always remains a human
commercial decision.

## 10. Backup And Restore

### 10.1 Backups

Every deployment creates a timestamped directory under:

```text
/home/ubuntu/backups/outreach-<timestamp>
```

It may contain the portal archive, customer site, outreach admin site, Nginx
configuration, and systemd units. Runtime data and encrypted token caches are
preserved during the atomic release swap.

Before a manual restore:

1. Pause outreach and disable the timer.
2. Record the current deployment and incident time.
3. Back up the current portal directory, SQLite database and sidecar files,
   protected environment file, and encrypted Outlook cache.
4. Verify ownership and permissions on the backup.

### 10.2 Restore

Restore only from a known timestamped backup:

1. Stop `stripe-fulfillment.service`.
2. Restore the portal archive to `/home/ubuntu/stripe-fulfillment`.
3. Restore the matching site, admin page, Nginx config, and systemd units when
   those files were part of the failed release.
4. Preserve the newest valid environment, outreach database, and encrypted
   token cache unless the incident specifically requires rolling them back.
5. Restore ownership to `ubuntu:ubuntu`.
6. Reload systemd, validate Nginx, and start the portal.
7. Keep the outreach timer disabled.
8. Run portal health, worker health, dry-run, and database integrity checks.
9. Confirm suppression, trial, reply cursor, and message records before any
   production resume.

Never restore an old outreach database over newer unsubscribe, complaint, or
suppression records without reconciling them first.

## 11. Daily Metrics And Thresholds

Review the admin dashboard before each limit increase and at least once per
business day during production.

| Metric | Acceptable threshold | Required action |
| --- | --- | --- |
| Explicit complaints | 0 | Any complaint pauses immediately |
| Rolling 30-day hard-bounce rate | At or below 3% | Above 3% pauses automatically |
| Hard bounces during a launch stage | 0 | Do not increase; investigate and suppress |
| Duplicate recipient or company messages | 0 | Pause, suppress duplicates, audit idempotency |
| Personal or unrelated addresses | 0 | Suppress and audit discovery source |
| Invented facts or unsupported claims | 0 | Pause and review composer/model configuration |
| Ineligible Canadian contacts | 0 | Suppress and review documented consent basis |
| Unsubscribe enforcement | 100% | Any failure pauses immediately |
| Trial duplicate credit | 0 | Pause trial promotion and investigate |
| Portal, upstream, mailbox health | 100% healthy before sends | Unhealthy state blocks sending |
| Initial emails per day | Current stage only: 2, then 5, then 10 | Never exceed 10 |
| Manual-review backlog | 0 overdue items before limit increase | Resolve before increasing |

Also record:

- Discovered, qualified, queued, sent, replied, and suppressed counts.
- Positive trial replies, issued links, visits, registrations, redemptions,
  first API calls, token use, cost, and paid recharge.
- Brave 401/429/timeout events and LLM validation fallback counts.
- Resend, duplicate-prevention, and mailbox-cursor anomalies.

## 12. Forty-Eight-Hour Dry-Run Audit

Keep `OUTREACH_SEND_MODE=dry_run` and the timer disabled. Run controlled dry-run
cycles manually for 48 hours at the same schedule the timer would use.

For every discovered lead, review and record:

- Company, country, approximate employee range, and target segment.
- Public evidence URL and capture time.
- Public business email source and MX verification time.
- Role relevance and anti-solicitation check.
- Deterministic score and all evidence-backed score components.
- For Canadian contacts, documented valid consent basis, conspicuous
  publication, role relevance, and absence of an anti-solicitation statement.
- Subject and body against the source evidence.
- Legal footer and unsubscribe wording.
- Whether the lead is a normal prospect or partner candidate.

The audit passes only with:

- Zero invented facts.
- Zero personal mailbox addresses.
- Zero duplicate companies or recipients.
- Zero ineligible Canadian contacts.
- Zero unsupported model, price, SLA, certification, or official-direct claims.
- All evidence URLs accessible and relevant.
- All generated messages acceptable without relying on hidden context.

Any failure resets the audit after remediation; do not count the previous
failed period toward the required 48 hours.

## 13. Internal Synthetic Acceptance Flow

Use only addresses controlled by the owner:

1. Import a synthetic US agency lead.
2. Dry-run scoring and email composition.
3. Temporarily allow only the controlled recipient.
4. Send one initial email.
5. Reply exactly `test`.
6. Confirm one automatic reply and one trial URL.
7. Register through the URL.
8. Confirm exactly USD 5 is credited once.
9. Call `deepseek-v4-flash`.
10. Confirm the admin console shows the lead, thread, registration, API key,
    first call, usage, cost, and no duplicate credit.
11. Reply `unsubscribe` from a second controlled address.
12. Confirm permanent suppression and no follow-up.

Delete or clearly label synthetic records after acceptance, but retain
suppression evidence and audit results needed to prove the checks occurred.

## 14. Controlled Production Launch

Production is forbidden until:

- The complete local test suite passes.
- Deployment is complete with the timer still disabled.
- All external configuration items are complete.
- Runtime health is fully green.
- The internal synthetic flow passes.
- The 48-hour dry-run audit passes.
- Legal business name and physical postal address are verified.
- An operator explicitly approves the first two recipients.

Only then set:

```text
OUTREACH_SEND_MODE=live
OUTREACH_DAILY_LIMIT=2
```

Run one production health check, inspect the two approved queued messages, then
enable the schedule:

```bash
sudo systemctl enable --now iwanttoken-outreach.timer
sudo systemctl list-timers iwanttoken-outreach.timer
```

Use this progression:

| Stage | Daily initial email limit | Minimum review |
| --- | ---: | --- |
| Day 1-2 | 2 | Review after each send and after 24 hours |
| Day 3-4 | 5 | Increase only after two clean days at 2 |
| Day 5+ | 10 | Increase only after two clean days at 5 |

Never skip a stage. Never increase after a hard bounce, complaint, negative
deliverability signal, duplicate, compliance failure, health failure, or
unresolved manual-review item. After a pause, restart at the previous or a
lower approved stage.

## 15. Final Local Acceptance Record

The local implementation is acceptable for deployment with sending disabled
when all of the following pass:

```powershell
python -m pytest portal/tests -v
python -m unittest tests.test_b2b_trial_ui tests.test_outreach_admin_ui test_customer_cost_labels -v
node -e "const fs=require('fs');for(const f of ['site/index.html','outreach-admin/index.html']){const h=fs.readFileSync(f,'utf8');const s=[...h.matchAll(/<script>([\\s\\S]*?)<\\/script>/g)].map(m=>m[1]).join('\\n');new Function(s)};console.log('JavaScript syntax OK')"
```

Local acceptance does **not** authorize production sending. Record each item
below separately:

| Gate | Evidence | Status before external setup |
| --- | --- | --- |
| Portal tests | Test command output | Must pass |
| Customer and admin UI tests | Test command output | Must pass |
| JavaScript syntax | Syntax command output | Must pass |
| Secret scan | Repository scan output | Must pass |
| Timer default | Deployment contract and service status | Disabled |
| Runtime health | Production health command | Pending external setup |
| Outlook authorization | Matching mailbox profile | Pending external setup |
| DNS authentication | SPF, DKIM, DMARC results | Pending operator verification |
| Legal identity and address | Operator evidence | Pending until supplied |
| 48-hour dry-run audit | Reviewed lead audit record | Pending |
| Synthetic flow | End-to-end controlled evidence | Pending |
| Production canary | 2 -> 5 -> 10 stage log | Pending |

Until every pending production gate is complete, the correct system state is:

```text
OUTREACH_SEND_MODE=dry_run
iwanttoken-outreach.timer = disabled
```

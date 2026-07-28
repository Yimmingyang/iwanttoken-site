# iwanttoken Overseas B2B Outreach System

## Summary

Build a low-volume, autonomous outbound system that finds suitable overseas
business customers for iwanttoken, verifies and scores them, sends personalized
emails from Yang's Outlook account, processes replies, and connects qualified
prospects to a single-use USD 5 trial inside the existing iwanttoken website.

The initial objective is quality and validated demand, not maximum email volume.
The system sends no more than 10 qualified messages per day and sends fewer when
the available lead quality is insufficient.

## Product Positioning

iwanttoken is presented as a China-based API provider that helps international
teams access DeepSeek through an OpenAI-compatible API.

Permitted positioning:

- China-based DeepSeek API provider.
- OpenAI-compatible endpoint.
- Private API keys, usage visibility, and prepaid billing.
- Competitive pricing.
- USD 5 technical trial for qualified B2B prospects.

Prohibited positioning:

- "The smartest model" or "the lowest price."
- Official-direct claims unless the active upstream can prove them.
- Unsupported SLA, TPS, latency, privacy, or availability guarantees.
- Models that are not currently available on the website.
- Invented customers, testimonials, case studies, or company facts.

## Target Customers

### Primary segments

1. AI automation agencies that build chatbots, agents, support automation, or
   workflow integrations for their clients.
2. Software studios and small development teams that deliver AI-enabled client
   projects.

### Markets

- Priority: United States and Canada.
- Secondary: other English-speaking markets.
- Initial company size: 2 to 100 employees.
- Large enterprise procurement is excluded until iwanttoken has stronger SLA,
  compliance, support, and company-verification materials.

### Exclusions

Do not contact gambling, adult, scam, weapons, high-risk finance, or clearly
abusive businesses. Do not use private personal email addresses or contact a
company that explicitly prohibits marketing contact.

## Lead Discovery And Scoring

The discovery process may use public company websites, public product pages,
public directories, case studies, and public business contact details. It must
not bypass logins, access controls, rate limits, or website restrictions.

Every lead record stores:

- Company name, domain, country, and estimated size.
- Segment: AI agency or software studio.
- Public business email and public contact source URL.
- Evidence URLs and a short explanation of fit.
- Score, score reasons, discovery date, and last verification date.
- Contact, reply, suppression, trial, registration, payment, and usage status.

Positive scoring signals include:

- AI automation, chatbot, agent, LLM, or OpenAI integration services.
- Relevant client case studies or an actively maintained AI product.
- A public business email for a founder, technical lead, partnerships, or the
  company.
- Recent website activity and clear English-language services.

Only leads scoring at least 75 out of 100 may enter the send queue. The system
must deduplicate by company domain and contact email. One person per company is
contacted.

## Email Strategy

### Sender

- Display identity: `Yang, Founder at iwanttoken`.
- The connected Outlook account is the sending mailbox.
- Daily initial-send limit: 10.
- Messages are distributed across the recipient's local business hours.
- Production sending is disabled until the legal business name and a valid
  physical postal address are configured.

### Subject

`A DeepSeek option for {{company}}'s client builds`

### Initial message

```text
Hi {{first_name}},

I noticed {{company}} works on {{specific_service_or_project}}.

We are a China-based API provider helping international teams access DeepSeek,
one of China's most capable AI models, at highly competitive pricing.

Our service works with OpenAI-style SDKs and includes private API keys, clear
usage visibility, and simple prepaid billing.

I can add a $5 technical trial for your team. Reply with "test" and I'll send a
single-use access link.

Best,
Yang
Founder, iwanttoken
iwanttoken.online

This is a business solicitation from {{legal_business_name}}.
{{physical_postal_address}}
If this is not relevant, reply "unsubscribe" and I won't contact you again.
```

The first sentence must be generated only from stored public evidence. Generic
or unverifiable compliments are not allowed.

### Follow-up schedule

- Day 0: concise personalized text email.
- Day 3: short text-only follow-up if there is no reply.
- Day 7: final follow-up with the approved poster.
- After Day 7: stop automatically.

The poster is not attached to the first email in order to protect deliverability.
The final version follows the approved typography-only direction: warm white,
near-black type, deep forest-green details, generous whitespace, and no object,
illustration, dashboard, terminal, or AI visual cliche.

Selected visual concept:
`assets/outreach/iwanttoken-b2b-poster-concept.png`

## Reply Processing

Replies are classified into:

- Positive trial intent.
- General interest or request for details.
- Partnership potential.
- Later or out-of-office.
- Negative or unsubscribe.
- Delivery failure.
- Contract, security, privacy, custom pricing, or other manual-review request.

Clear positive intent such as `test`, `interested`, or `send details` receives a
single-use trial link automatically. Negative replies and unsubscribe requests
are suppressed permanently. Out-of-office replies are deferred.

The system must not automatically promise contracts, SLAs, security terms,
privacy terms, volume discounts, custom integrations, or unavailable models.
Those messages appear in the administrator's manual-review queue.

## Website Trial Integration

The positive-reply flow is:

1. Generate a cryptographically random, single-use B2B trial code.
2. Associate it with the lead, company, source email, campaign, and expiration.
3. Send a link such as
   `https://iwanttoken.online/b2b/trial?code={{opaque_code}}`.
4. Require sign-in or registration.
5. Bind the code to the registered email and account.
6. Credit USD 5 exactly once.
7. Record registration, first API key, first call, recharge, and usage.

Trial controls:

- One code, one email, one account, one redemption.
- Codes expire after 14 days.
- Trial balance cannot be transferred.
- Existing trial recipients cannot claim another B2B trial.
- Redemption and crediting must be transactional and idempotent.
- The active raw code is stored only as encrypted ciphertext so failed replies
  and administrator resends can reuse the same URL. It is deleted on
  redemption, revocation, or expiry; the retained lookup value is hashed.

## Administrator Experience

Add an administrator-only `Overseas Outreach` section to
`admin.iwanttoken.online`.

Views:

- Overview: discovered, qualified, queued, sent, replied, and converted totals.
- Leads: company, segment, country, score, evidence, contact, and status.
- Email queue: scheduled time, message version, attempts, and delivery status.
- Replies: classification, full thread, automatic action, and manual-review
  queue.
- Trials: link status, registration, USD 5 credit, first API call, recharge, and
  usage.
- Analytics: reply, trial, activation, recharge, and revenue conversion.
- Suppression: unsubscribes, complaints, hard bounces, and blocked domains.

The administrator can pause all sends, suppress a lead or domain, revoke an
unused code, resend a trial link, and inspect the public evidence used to create
each personalized sentence.

## Components And Data Flow

1. `Lead discovery`: collects public candidate companies and evidence.
2. `Lead verifier`: validates fit, contact source, domain, and freshness.
3. `Lead scorer`: applies deterministic scoring and queues scores of 75+.
4. `Message composer`: selects the segment template and evidence-backed opener.
5. `Outlook sender`: enforces limits, business hours, and suppression rules.
6. `Reply monitor`: classifies replies and performs approved automatic actions.
7. `Trial service`: creates, redeems, and audits single-use USD 5 codes.
8. `Outreach admin API`: exposes leads, messages, replies, trials, and metrics.
9. `Outreach admin UI`: provides control, review, and reporting.

All components communicate through persisted records and explicit status
transitions. A failed send or webhook can be retried without creating duplicate
messages, trial codes, or account credits.

## Safety And Deliverability

- No hidden open-tracking pixel.
- Track sends, replies, link visits, registrations, and conversions.
- One contact per company and at most three messages in 30 days.
- Every commercial message uses accurate sender information, identifies the
  business outreach, includes the configured physical postal address, and
  offers a reply-based unsubscribe mechanism.
- United States contacts must pass the CAN-SPAM compliance check before queueing.
- Canadian contacts require a recorded consent basis. When relying on
  conspicuous publication, the system must retain the source URL, capture that
  the address was publicly displayed without an anti-solicitation statement,
  and explain why the message is relevant to the recipient's business role.
  Otherwise, the Canadian lead is suppressed.
- Hard bounces and unsubscribes are suppressed immediately.
- Pause automatically if hard-bounce rate exceeds 3 percent.
- Pause immediately after a complaint signal.
- Complaint signals available to this Outlook integration are an explicit
  recipient complaint reply or an administrator-recorded complaint. The system
  does not claim access to a provider-wide complaint feedback loop.
- Pause when Outlook authentication, the website API, or trial crediting is
  unhealthy.
- Do not lower the score threshold to meet the daily target.
- Store only the minimum business-contact and campaign data required.

## Testing And Acceptance

Before enabling live sending:

- Verify Outlook authentication and sender identity.
- Verify SPF, DKIM, and DMARC for the sending domain where applicable.
- Test lead deduplication, scoring, suppression, and business-hour scheduling.
- Test all reply classifications with synthetic threads.
- Test trial-code expiration, replay prevention, email binding, and concurrent
  redemption.
- Confirm USD 5 is credited exactly once to the correct account.
- Confirm the admin dashboard matches lead, email, registration, recharge, and
  usage records.
- Run the complete flow with internal test addresses before contacting a real
  company.

Initial production acceptance:

- Maximum 10 qualified initial emails per day.
- No message is sent below the score threshold.
- Negative replies stop all future contact.
- Positive replies receive a working single-use trial link.
- Trial registration and usage are visible in the administrator dashboard.
- Any unsafe or ambiguous business request enters manual review.

## Delivery Phases

1. Website data model, trial API, redemption page, and admin views.
2. Outlook connection, send queue, suppression, and internal end-to-end test.
3. Discovery, verification, scoring, and evidence-backed personalization.
4. Reply monitoring, automatic trial replies, and manual-review handling.
5. Daily scheduler, monitoring, reporting, and gradual production launch.

## Chosen Approach

Use a precision-first autonomous system, with a partner-oriented message variant
for strong agency leads. This approach was selected over mass cold email because
it protects mailbox reputation, reduces legal and brand risk, and better matches
iwanttoken's current product maturity.

## Open Risks

- Outlook permissions and unattended sending behavior must be verified.
- The live backend source is not present in this local workspace and must be
  inspected on the server before implementation planning is finalized.
- Company legal identity, support commitments, upstream privacy, and SLA
  materials remain limited.
- Claims about model capability and pricing must remain non-absolute and be
  reviewed when prices or upstreams change.
- Fully automatic lead discovery depends on stable, permitted public sources;
  the system may send fewer than 10 emails on low-quality days.

## Next Skill

`$superpower-writing-plans`

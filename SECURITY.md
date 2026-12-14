# Security policy

## Scope

This repository contains the public-facing website. Treat gateway API keys, upstream provider credentials, payment secrets, customer records and private server configuration as confidential.

## Reporting

Report security concerns privately to the repository owner, using GitHub private vulnerability reporting if enabled. Include a sanitized description, affected component and impact. Do not post secrets or customer data in public issues.

## Handling credentials

Never put secret keys in browser-delivered code or public commits. Use server-side secret storage for confidential credentials. If a credential is exposed, revoke and rotate it immediately and review the commit history and access logs.

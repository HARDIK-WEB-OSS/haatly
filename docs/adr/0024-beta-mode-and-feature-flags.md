# 0024 Beta mode: checkout behind a feature flag

- Status: Implemented (e26f439)
- Date: 2026-11-30

## Context

The first deployment may go live before Razorpay KYC is done and before the owner wants real money
to move. Discovery, stores, memberships and catalogs are useful on their own (a private
catalog that members browse). Everything from M4 onwards (stock, orders, payments, webhooks,
aftercare, payouts, reconciliation, the platform-fee route) needs Razorpay credentials and a
running provider.

## Decision

- `HAATLY_FEATURE_CHECKOUT` (default `false`) is the only feature flag. With it off:
  - the API does not mount the commerce routers or the `/checkout/{order_id}` page, so every
    commerce route answers 404 and is absent from the OpenAPI schema;
  - the webhook path is not exempt from the origin check, because there is no webhook route;
  - the API and the worker do not open a payment provider, so production starts without any
    Razorpay setting;
  - the worker runs only the core jobs (outbox, ledger intents, reconciler of intents, pruning).
    Pruning moved out of `Commerce` because it is not commerce.
- Decided autonomously: flags are environment settings read at start, not a database table. A
  flag that changes at runtime would need every request and job to agree on its value mid-flight;
  a restart is a clean boundary, and there is only one flag.
- Decided autonomously: the policy pages (`/privacy`, `/terms`) name the operator
  (`HAATLY_OPERATOR_NAME`) and a contact address (`HAATLY_SUPPORT_EMAIL`). Production and staging
  refuse to start with a missing or `@localhost` support address, because DPDP requires a contact
  for data requests.
- The core pages never mention checkout, Razorpay or orders' routes while the flag is off (test).

## Consequences

- Turning checkout on is a configuration change plus a restart; turning it off again leaves
  existing orders untouched in the database but unreachable until it is on again. Do not turn it
  off while orders are live (runbook).
- Tests prove both states: every commerce route is 404 with the flag off, the schema and core
  pages carry no commerce markers, and production boots with no Razorpay variables.

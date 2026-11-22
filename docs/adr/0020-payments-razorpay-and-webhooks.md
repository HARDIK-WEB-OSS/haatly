# 0020 Payments: Razorpay, webhooks and refunds

- Status: Implemented (8f32497). The live test-mode run is an owner task.
- Date: 2026-11-21

## Context

ADR 0010 sets the checkout and refund lifecycle. The owner's M4 rulings: one inline Razorpay
order creation with a retry job and polling; a webhook inbox; HMAC verification before anything
else; a minimal refunds table with full, system-initiated refunds whose Razorpay idempotency key is
the refund id; checkout.js from Razorpay's CDN; httpx approved; keys only in `.env`.

Razorpay facts this design relies on, read from razorpay.com/docs on 2026-11-21:

- `POST /v1/orders` takes `amount` (paise), `currency` and `receipt` (at most 40 characters,
  unique; a repeat is refused as a duplicate). Order states: `created`, `attempted`, `paid`.
- `GET /v1/orders/:id/payments` lists the order's payments: `created`, `authorized`,
  `captured`, `refunded`, `failed`.
- `POST /v1/payments/:id/refund` takes `amount`, `speed`, `notes`, `receipt`, and honours the
  `X-Refund-Idempotency` header (10+ characters, letters, digits, `-` and `_`; the same key with a
  different body is refused, a request still in flight gets 409). Refund states: `pending`,
  `processed`, `failed`.
- `GET /v1/payments/:id/refunds` lists a payment's refunds.
- Webhooks carry `X-Razorpay-Signature`, the hex HMAC-SHA256 of the raw body under the webhook
  secret, and `x-razorpay-event-id`, unique per event. Delivery is at least once, unordered, must
  be answered within 5 s, and is retried for 24 h.
- Checkout.js is `https://checkout.razorpay.com/v1/checkout.js`. Its handler receives
  `razorpay_payment_id`, `razorpay_order_id` and `razorpay_signature`, the HMAC-SHA256 of
  `order_id|payment_id` under the key secret.

The documentation pages read did not show the webhook envelope or the domains checkout.js needs
in a Content-Security-Policy. Both are checked in the owner's live test-mode run (below).

## Decision

### Port and adapters

- `PaymentProvider` is a `Protocol` in `payments.app.ports`: `create_order`,
  `order_by_receipt`, `order_payments`, `create_refund`, `payment_refunds`. Results are plain dataclasses; money is integer paise.
- `RazorpayHttp` (httpx, basic auth with the key id and secret, 10 s timeout) is the real
  adapter. Any transport error or 5xx raises `ProviderUnavailableError`; a 4xx raises
  `ProviderRejectedError` with Razorpay's error code, never the request body.
- `FakeRazorpay` is an in-memory adapter for tests, the Playwright run and local development
  without keys. It is selected only when `HAATLY_PAYMENTS_PROVIDER=fake`, which production refuses.
- The adapter is tested against recorded request and response fixtures through an
  `httpx.MockTransport`. The fixtures in `tests/payments/fixtures` are written from the
  documented shapes, not captured from Razorpay: no test-mode keys exist yet. Replacing them with
  captured test-mode traffic is an owner task.

### Payment rows

`payments.payments(id, order_id unique, store_id, buyer_user_id, amount_paise, status,
provider_order_id unique, provider_payment_id, …)`, created in the checkout transaction
(ADR 0019). States: `awaiting_provider_order -> awaiting_payment -> captured | failed`. The
payment id is the Razorpay `receipt`, so a repeated create cannot open a second Razorpay order.

- After commit the request handler calls `create_order` once. Success stores the provider order
  id with a conditional update.
- The checkout transaction also enqueued `payments.open_provider_order`, delayed 15 s. It is a
  no-op once the id is stored. Before creating, a retry looks the order up with
  `GET /v1/orders?receipt=<payment id>` and adopts it if an earlier attempt landed but its answer
  was lost. The `receipt` filter is from memory of the API, not from a page read on 2026-11-21;
  the owner's live run confirms it (decisions-for-review).
- The checkout page polls `GET /v1/orders/{id}/payment` until the provider order id exists.
- A scheduled `payments.poll` asks Razorpay for the payments of every order still
  `awaiting_payment` between 2 minutes and 24 hours old, and feeds a captured one into the same
  path as the webhook. Webhooks are an optimisation; correctness does not depend on them.

### Webhooks

`POST /v1/webhooks/razorpay`:

1. Read the raw body (Caddy caps it at 1 MB). Compute the HMAC and compare with
   `hmac.compare_digest`. A missing or wrong signature is 401, and nothing is written: no inbox
   row, no job, no log line with the body.
2. Insert into `payments.webhook_inbox` keyed by `x-razorpay-event-id` (falling back to the
   SHA-256 of the body). A repeat is a no-op 200.
3. Enqueue `payments.process_webhook` (dedupe key `webhook:<inbox id>`), and answer 200.

The route has no session and is exempt from the Origin check; the signature is its
authentication. The inbox is `system` only.

### The worker

- The payload is parsed into a discriminated union on `event`: `payment.captured`,
  `payment.failed`, `order.paid`, `refund.processed`, `refund.failed`. Anything else is stored as
  `ignored`.
- A payload that fails validation is `dead_lettered` with the validation error; the job does not
  retry it, and the admin dead-letter view lists it.
- Routing runs as `system`: it finds the payment by provider order id and reads the context that
  placed the order. The state change itself runs in that context (ADR 0019).
- Twenty replays of one event change state once: the inbox absorbs repeats with the same id, and
  every transition is conditional, so a replay with a fresh id finds nothing to change.

### Refunds

- `payments.refunds(id, payment_id, order_id, amount_paise, reason, status, provider_refund_id,
  …)`, states `requested -> submitted -> processed | failed`.
- The row exists before the provider is called. `payments.submit_refund` posts it with
  `X-Refund-Idempotency: <refund id>` and `receipt = <refund id>`. Before posting, a retry lists
  the payment's refunds and adopts one whose receipt is the refund id.
- `refund.processed` moves the refund to `processed` and the order to `refunded` when the
  processed total equals the captured amount. Partial refunds arrive in M5.
- M4 refunds only in full and only on the system's initiative: a late capture, or a captured
  amount that differs from the order total.

### Checkout page

- `GET /checkout/{order_id}` is a minimal HTML page for the signed-in buyer. Its script is served
  from the app; checkout.js comes from Razorpay's CDN.
- Its `Content-Security-Policy` is `default-src 'self'; script-src 'self'
  https://checkout.razorpay.com; frame-src https://checkout.razorpay.com; connect-src 'self'
  https://checkout.razorpay.com; img-src 'self' data:; style-src 'self'; base-uri 'none';
  form-action 'self'; frame-ancestors 'none'` (owner ruling 4). If the live run shows checkout.js
  also needs `api.razorpay.com`, that is a new owner decision.
- The page never changes state from the browser's success callback. It polls the order until the
  webhook or the poll job has moved it.

### Operator views (roadmap: dead jobs in admin)

- `GET /v1/admin/jobs/dead` lists dead jobs (id, kind, attempts, last error, time), never their
  payloads. `POST /v1/admin/jobs/{id}/retry` revives one and writes a `platform.job_retried`
  audit row in the same transaction.
- `GET /v1/admin/webhooks/dead-lettered` lists inbox rows that failed validation: id, event key,
  type, error and time. The payload is not returned, because Razorpay payment entities carry the
  buyer's email and phone.
- These run in the admin's own context, not `system` (CONTRIBUTING rule on `system`). Migration
  0017 lets an admin read dead jobs and dead-lettered inbox rows.
- Reviving goes through `platform.revive_dead_job(id, at)`, a `SECURITY DEFINER` function owned
  by the platform schema. It refuses any caller but `admin` or `system`, switches to `system`
  for the one conditional update and restores the caller's role, like the stores functions
  (ADR 0015). Decided autonomously: an admin `UPDATE` policy was tried first, and Postgres refused
  it, because an updated row must also pass the read policies, and admin may not read queued
  jobs, whose payloads carry tenant ids. Widening admin's read access was rejected.

### Secrets

`HAATLY_RAZORPAY_KEY_ID`, `HAATLY_RAZORPAY_KEY_SECRET` and `HAATLY_RAZORPAY_WEBHOOK_SECRET` are
`SecretStr` settings, read by pydantic-settings only. Production refuses to start without them.

## Owner tasks

- A live test-mode payment through the checkout page, with webhooks reaching the laptop through
  a cloudflared tunnel. Capture the real webhook bodies and API responses into the fixtures.
- Confirm the CSP above is enough for checkout.js.

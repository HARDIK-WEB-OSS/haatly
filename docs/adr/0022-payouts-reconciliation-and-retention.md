# 0022 Payouts, reconciliation and retention

- Status: Implemented (5d3077a, cf0bd5a)
- Date: 2026-11-22

## Context

ADR 0011 placed payouts behind a `PayoutGateway` with `SimulatedPayouts` and `RazorpayRoute`, and
required that a payout is made only after the return window. ADR 0009 and ADR 0014 reconcile
Postgres with TigerBeetle for intents; M6 adds money reconciliation against Razorpay. ADR 0003 and
ADR 0004 left a retention job to M6, and the roadmap added session and rate-limit pruning.

## Decision

### Payouts

- A weekly `payouts.sweep` (as `system`, a job that acts for no tenant) finds stores with
  `completed` orders and enqueues one `payouts.pay_store` job per store. That job runs in the
  store owner's seller context (review finding L2); the owner comes from `stores.owner_of`.
- The store's earning per completed order is `(G − F) − Σ(r − f_r)` over processed refunds
  (ADR 0021). Each order is paid once: `payouts.payout_items` has the order id as its primary
  key, written in the same transaction as the payout.
- Bank path (`SimulatedPayouts`, and the bank path the owner may wire later): a pending
  `seller_payable → payouts_in_transit` hold is recorded with the payout and applied before the
  gateway is called; `paid` posts it and moves `payouts_in_transit → bank`; `failed` voids it,
  so the money goes back to the seller. A hold TigerBeetle refuses marks the payout failed
  without calling the gateway.
- `RazorpayRoute` posts `/v1/transfers` to the store's linked account. It is built and
  contract-tested against recorded-shape fixtures but not enabled: Route activation and the
  linked-account mapping are owner tasks. A pending Route transfer leaves the payout
  `submitted`; confirming submitted payouts is wired when Route is enabled.
- An order whose earning is 0 (fully refunded) is still marked paid out, inside an `empty`
  payout with no ledger movement.

### Daily reconciliation

`reconciliation.daily` runs as `system` and records `reconciliation.exceptions`, one open row per
`(kind, reference)`, resolved automatically when a later run no longer sees it:

| Kind | Check |
|---|---|
| `missing_capture` | a payment Razorpay captured in the last 2 days that Postgres does not know |
| `amount_mismatch` | Razorpay's captured amount differs from Postgres |
| `ledger_mismatch` | a store's `seller_payable` in TigerBeetle (posted minus pending debits) differs from Postgres: captured G − F, minus processed refunds' seller parts, minus payouts held or paid |

- **Stuck refunds** (`submitted` for over 30 minutes) are settled from Razorpay's own record,
  matched by receipt (the refund id), never by manual SQL (v1 audit F-4).
- `GET /v1/admin/reconciliation/exceptions` lists open exceptions; admins have read access only.
- `unexplained_paise` is the sum of |expected − actual| over the run's exceptions.

### Retention

`platform.prune`, daily, as `system`: sessions past the absolute (14 d) or idle (24 h) limit;
rate-limit counters older than a day; published outbox events, processed events, succeeded jobs
and completed idempotency keys older than 7 days. Audit rows are never pruned.

### Coverage

`reconciliation` joins the 100% branch coverage gate with `payouts`.

## Consequences

- The M6 exit runs 20 orders across 4 stores with partial refunds, completion and payouts, and
  requires 0 paise unexplained; it plants one mismatch of each kind and a stuck refund.

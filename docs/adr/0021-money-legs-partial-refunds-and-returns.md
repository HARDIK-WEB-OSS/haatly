# 0021 Money legs, partial refunds and returns

- Status: Implemented (6d7f8eb)
- Date: 2026-11-22

## Context

ADR 0011 fixed the money ledger: accounts, the platform fee `F = floor(G × bps / 10 000)`, and the
legs of capture, refund, settlement and payout. ADR 0010 fixed the refund and return lifecycle.
M4 posted inventory holds only (owner ruling 3). M5 posts the money legs, adds partial refunds
and returns, and closes delivered orders after the 7-day window.

## Decision

### Money legs on TigerBeetle ledger 1

- Platform accounts (`gateway_receivable`, `platform_revenue`, `gateway_fee_expense`, `bank`,
  `payouts_in_transit`) have ids derived from one fixed UUIDv7. Each store has a
  `seller_payable` with `DEBITS_MUST_NOT_EXCEED_CREDITS`, so no refund can take more from a
  seller than its orders paid in.
- **Capture.** Every captured payment posts its legs, whatever the order does next:
  `gateway_receivable → seller_payable` (G − F) and `gateway_receivable → platform_revenue` (F),
  with G the captured amount and F from the fee snapshotted on the order. A late capture is
  posted and then reversed by its refund, so the books show both.
- **Refund of r paise.** `seller_payable → gateway_receivable` (r − f_r) and
  `platform_revenue → gateway_receivable` (f_r), with the cumulative split
  `f_r = floor((R + r) × F / G) − floor(R × F / G)`, R being what was refunded before. This
  corrects ADR 0011, whose per-refund floor could overdraw the seller; the property test found
  the case, which is pinned as an explicit example.
  The legs are posted when the refund is `processed`, in the same transaction that records it.
- **Settlement.** `bank → gateway_receivable` (net) and `gateway_fee_expense →
  gateway_receivable` (Razorpay's fee). Recorded by a system job from Razorpay's settlement data;
  fetching that data is M6 reconciliation.
- A zero-paise leg is left out; TigerBeetle refuses zero-amount movements.
- Each set of legs is one ledger intent, recorded in the transaction of its state change and
  applied after commit (ADR 0009), so the money ledger cannot drift from Postgres without the
  reconciler seeing it.

### Partial refunds

- `POST /v1/seller/orders/{order_id}/refunds` (`{"amount_paise": n, "reason": "..."}`, with an
  `Idempotency-Key`) lets the store's seller refund part of a captured order that is `paid`,
  `shipped` or `delivered`.
- Decided autonomously: a seller refund must leave something unrefunded unless the order is
  still `paid`. A full refund of a paid order moves it `paid → refund_pending → refunded`. A
  shipped or delivered order is refunded in full only through a return, because ADR 0010 has
  no `shipped → refund_pending` or `delivered → refund_pending` transition.
- Refund rows belong to the buyer's payment (row-level security, ADR 0020), so the seller's
  route validates the order and amount in the seller's context and enqueues
  `payments.start_refund`, which creates and submits the refund in the context that placed the
  order (review finding L2). Each refund carries a `request_key` unique per payment
  (`full`, `seller:<idempotency key>`, `return:<return id>`), so a retried request never
  creates a second refund.

### Returns

`requested → approved → received → refunded`, or `requested → rejected`.

- The buyer asks within 7 days of delivery: `POST /v1/orders/{order_id}/returns`. The order
  moves `delivered → return_requested`.
- The seller approves or rejects. Rejecting moves the order `return_requested → completed`.
- The seller marks it received. The returned units are restocked with a new inventory movement
  (`restock`, sold → stock, ADR 0009), the order moves to `refund_pending`, and a refund of
  everything not yet refunded starts. When it is processed, the return and the order become
  `refunded`.

### Completion

Orders store `delivered_at`. A scheduled sweep moves `delivered` orders older than 7 days to
`completed`, each in its own job in the context that placed the order.

## Consequences

- Payouts (M6) pay only completed orders, so a refund can never hit money already paid out.
- The M5 exit property test drives random sequences of capture, partial refund, full refund,
  return and settlement through the real leg builders and a TigerBeetle-like balance model,
  and checks that every account stays consistent and every order state is legal.

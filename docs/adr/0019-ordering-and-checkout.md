# 0019 Ordering and checkout

- Status: Implemented (8f32497, 4b6b4bb). Ordering and checkout in 8f32497; keyset pages of the older lists and the platform-fee route in 4b6b4bb.
- Date: 2026-11-21

## Context

ADR 0010 fixed the order states and the checkout rules; ADR 0018 gave inventory holds on
TigerBeetle. The owner's M4 rulings 1, 7, 8, 9 and 11 settle the rest: an order and its hold
commit together and the losers of a race are cancelled synchronously with 409; the delivery
address is snapshotted; `platform_fee_bps` is a per-store setting, default 0, changed by an
admin only; at most 10 units per line and per variant across a buyer's live orders, and at most
3 live orders across all stores; `shipped -> delivered` in M4.

## Decision

### One store per order

- An order belongs to one store. A cart over several stores becomes several checkouts.
- Lines name distinct variants of that store, 1 to 10 units each, at most 20 lines.
- Prices are read through `catalog.storefront_variants` in the buyer's own context. A price the
  buyer may not see reads as `NULL`, and the checkout answers 404 exactly as for a variant that
  does not exist (ADR 0016, v1 audit F-2).
- The unit price, the variant label and the store's `platform_fee_bps` are copied onto the order.
  The fee is read by `stores.checkout_fee_bps(store_id)`, a `SECURITY DEFINER` function owned by
  the stores schema that answers only for live stores (ADR 0001), so buyers never read the
  column itself.
- A seller cannot buy from its own store and an admin cannot check out at all (403).
- An admin sets the fee with `PUT /v1/admin/stores/{store_id}/platform-fee`
  (`{"platform_fee_bps": 0..10000}`), audited as `store.platform_fee_changed` in the same
  transaction. A trigger (`stores.guard_platform_fee`, migration 0014) refuses the change for
  any role but `admin` and `system`, because a seller may update other columns of its own store.

### Limits under one lock

The checkout transaction takes `pg_advisory_xact_lock(hashtextextended('checkout:' || user, 0))`
first. Under it, it counts the buyer's live orders (`pending_payment` and `expires_at` in the
future) and the units per variant across them. More than 3 live orders, or more than 10 units of
one variant, is 409 `limit_reached`. Two simultaneous checkouts by one buyer are serialised, so
neither can slip past a limit the other is about to fill.

### Placing an order

One transaction writes the order, its lines, an `order_events` row, the inventory hold movement
and its ledger intent (ADR 0018), the payment row (ADR 0020), the payment's retry job and an
outbox event. After commit, outside any transaction:

1. The hold intent is applied inline, in the buyer's context (ADR 0009).
2. `rejected` (`exceeds_credits`: someone else holds the last unit) cancels the order with
   reason `out_of_stock` in the same request, and the answer is 409 `out_of_stock`.
3. `applied` opens the Razorpay order inline (ADR 0020) and answers 201.
4. TigerBeetle unreachable leaves the intent pending, answers 202, and the backstop job applies
   it later; the order then moves from the settled event.

The same transition is reachable from the `ledger.intent_settled` event and from the request, so
every transition is a conditional update on the current state and exactly one caller wins.

### States

`pending_payment -> paid | expired | cancelled | refund_pending`, `expired -> refund_pending`,
`paid -> shipped | refund_pending`, `shipped -> delivered`, `refund_pending -> refunded`.
`delivered -> completed` and returns arrive in M5. The table of legal transitions is one pure
function, and every change writes an `order_events` row and an `ordering.order_changed` outbox
event in its transaction.

- **Expiry.** `expires_at = placed_at + hold timeout` (600 s in production). A scheduled sweep
  finds overdue `pending_payment` orders and enqueues one `ordering.expire_order` job each; the
  job expires the order and records a release for every line in the buyer's context.
- **Cancel.** The buyer may cancel a `pending_payment` order; its lines are released.
- **Capture.** A captured payment on a `pending_payment` order moves it to `paid` and records an
  inventory capture. On an `expired` or `cancelled` order, or when the capture intent comes back
  `pending_transfer_expired`, it is a late capture: the order moves to `refund_pending` and a
  full automatic refund starts (ADR 0010, v1 audit F-3).
- **Seller.** The store's seller moves `paid -> shipped -> delivered`.

### Jobs act in the order's context

Review finding L2: a job acting for a tenant runs in that tenant's context, not `system`. Each
order records the context that placed it (role, user, store). The sweep runs as `system` only to
find overdue ids; every per-order job carries that context in its payload and opens its unit of
work with it, so RLS applies. A test runs a job carrying store B's context against store A's
order and expects no change.

### Row-level security

| Table | Who sees or changes what |
|---|---|
| `orders` | the buyer reads and moves its own orders; the store's seller reads and moves its store's orders; admins read all; `system` all |
| `order_lines`, `order_events` | follow their order |

Column grants limit updates to `status`, `updated_at` and the capture movement id.

### Delivery address

Free text up to 500 characters and a 6-digit PIN, snapshotted on the order. It is personal data
under the DPDP Act, and its retention is set in M7.

### Lists

Every list route pages by keyset: `limit` (1 to 100, default 50) and an opaque `after` cursor that
encodes `(created_at, id)` of the last row. The four lists from M2 and M3 (`/seller/members`,
`/seller/invitations`, `/me/memberships`, `/admin/stores`) move to the same helper.

## Consequences

- The fee a seller pays is fixed when the buyer presses Pay.
- A hold expires inside TigerBeetle even if the app is down; the sweep catches the order up
  afterwards.

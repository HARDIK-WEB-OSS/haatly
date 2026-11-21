# 0018 Inventory on TigerBeetle holds

- Status: Implemented (6371e30)
- Date: 2026-11-21

## Context

M4 sells stock that sellers count by hand. Two buyers must never both get the last unit, and a
seller must never be able to type a stock number that hides an oversell. ADR 0011 already put
inventory on its own TigerBeetle ledger; ADR 0014 gave every module the intent pattern (record in
Postgres, apply to TigerBeetle after commit, backstop job and reconciler). The owner's M4 rulings
3 and 10 say M4 posts inventory holds only, and stock changes only by receipts and write-downs,
never "set stock to n".

## Decision

### Accounts and transfers

- Units live on `Ledger.INVENTORY`, one unit per item. Each variant has a stock account
  (`derive_id(variant, "inventory.account.stock")`, code 21) with
  `DEBITS_MUST_NOT_EXCEED_CREDITS`, so TigerBeetle itself refuses to take a unit that is not
  there. Each store has a supply account (code 20), where units come from and go back to, and a
  sold account (code 22), where captured units end.
- A receipt moves supply → stock (code 30); a write-down moves stock → supply (code 31). Each is
  one transfer of one line.
- A hold is one pending transfer per line, stock → sold (code 32), linked into one chain, with a
  TigerBeetle timeout. Either every line is held or none is. A hold's lines name distinct
  variants.
- A capture posts every pending transfer of the hold. A release voids one line, by position, so
  a partial cancel can return one line's units.
- Every id is derived from the movement id, so a retry of the same movement is the same transfer.

### Postgres records

- `inventory.movements` records each change (kind, status, the hold it resolves, the creating
  actor) and `inventory.movement_lines` its lines. A movement and its ledger intent are written in
  one transaction; the intent is applied after commit (ADR 0009). The movement id is the intent's
  reference.
- `inventory.stock_levels` is a projection: `on_hand` and `held` per variant, adjusted by the
  `inventory.stock_levels` consumer of `ledger.intent_settled`, exactly once per movement (the
  movement settles from `pending` once; only an applied, newly settled movement moves the
  levels). It is never the source of truth: availability is decided by TigerBeetle.
- The reconciler gains the `inventory.on_hand` projection: for every stock account it compares
  `credits_posted - debits_posted` with `on_hand`, and drift is recorded like any other.
- Lines reference `(store_id, variant_id)` of `catalog.variants`, so a seller cannot move stock
  of another store's variant; the foreign-key violation becomes 404.

### Row-level security

- All three tables have `FORCE ROW LEVEL SECURITY`. The creator columns are written in SQL from
  `platform.actor_*()`, as in the ledger (ADR 0014, step 0 of M4).
- A store's seller reads its movements and levels. The creator reads its own movements.
- A seller may record receipts and write-downs for its own store only. Holds, captures and
  releases are recorded by the buyer, seller or admin driving an order (M4 step 2).
- Lines follow their movement. Everything else is the system's.

### HTTP

- `POST /v1/seller/variants/{variant_id}/stock/receipts` and `/write-downs` take
  `{"quantity": n}`, 1 ≤ n ≤ 100 000, and need an `Idempotency-Key` (ADR 0004, scope
  `stock:{store_id}`).
- 201 when TigerBeetle applied it, 202 when TigerBeetle was unreachable and the backstop will
  apply it, 409 `insufficient_stock` when a write-down would take more than is on hand, 404 when
  the variant is not the store's.
- `GET /v1/seller/stock` lists the store's levels.

## Consequences

- Overselling is impossible by construction: the last unit can be held once.
- A seller who miscounts writes down or receives the difference; every change stays in the
  history.
- The level a seller reads lags TigerBeetle by one consumer run. The reconciler catches any
  divergence.
- Holds expire inside TigerBeetle, so an abandoned checkout returns its units even if the app is
  down. Postgres learns about the expiry when the order is expired (M4 step 4).

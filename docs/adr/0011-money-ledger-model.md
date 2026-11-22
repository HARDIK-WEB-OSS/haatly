# 0011 Money ledger model (TigerBeetle ledger 1, INR in paise)

- Status: Implemented (6d7f8eb) for capture, refund and settlement legs; payouts are Accepted for M6. Corrected on 2026-11-22 (refund fee split).
- Date: 2026-11-18

## Decision

### Amounts

- **G** is the gross amount captured from the buyer, in paise.
- **F** is the platform fee:
  `F = floor(G × platform_fee_bps / 10 000)`, computed in integers.
  `platform_fee_bps` is a per-store setting, default 0, and is **snapshotted onto the order at
  checkout** so later changes never touch existing orders.
- The seller always receives **G − F**.
- The Razorpay gateway fee is absorbed by the platform into `gateway_fee_expense`. That includes the
  part Razorpay does not return on refunds.
- No floats or Decimals anywhere on this path.

### Accounts

- `gateway_receivable`, `platform_revenue`, `gateway_fee_expense`, `bank`, `payouts_in_transit`.
- One `seller_payable` per store, with `debits_must_not_exceed_credits`.

### Transfers (debit → credit)

| Event | Legs |
|---|---|
| Capture | linked: `gateway_receivable → seller_payable` (G − F); `gateway_receivable → platform_revenue` (F) |
| Refund of r paise | linked reversal legs, split in proportion: `seller_payable → gateway_receivable` (r − f_r); `platform_revenue → gateway_receivable` (f_r), where `f_r = floor(r × F / G)` and the last refund takes the remainder so the totals reverse exactly |
| Settlement from Razorpay | `bank → gateway_receivable` (net settled); `gateway_fee_expense → gateway_receivable` (fee) |
| Payout (SimulatedPayouts / bank path) | pending `seller_payable → payouts_in_transit`; posted on confirmation; then `payouts_in_transit → bank` when confirmed |
| Payout (RazorpayRoute) | `seller_payable → gateway_receivable` (money leaves the Razorpay balance directly to the seller's linked account) |

- Payouts sit behind a `PayoutGateway` port with two adapters, `RazorpayRoute` and
  `SimulatedPayouts`. `SimulatedPayouts` mirrors the bank path so tests exercise the full chain.
- A payout is made only after the return window has closed, so a refund can never hit a seller
  payable that was already paid out.

## Correction (2026-11-22, M5)

The refund split above, `f_r = floor(r × F / G)` with the remainder on the last refund, is wrong.
The M5 property test found a sequence that overdraws the seller: G = 425 paise at 1906 bps
(F = 81), refunds of 372 and 46 leave 4 paise in `seller_payable`, and a third refund of 5
paise takes 5 from it. Rounding each refund's fee part down rounds the seller's part up.

Decided autonomously: the fee part is cumulative,
`f_r = floor((R + r) × F / G) − floor(R × F / G)` where R is what was refunded before. The
seller's part stays at or below what it holds after any sequence, because
`F − floor(R × F / G) ≤ G − R` whenever `F ≤ G`, and the last refund still reverses exactly,
because `floor(G × F / G) = F`. ADR 0021 implements this.

## Consequences

- The M5 exit property test drives random event sequences and asserts that every account stays
  consistent. Balances never go negative where flagged, and the sum of all legs is zero.
- The M6 exit reconciles N simulated orders with refunds and payouts to 0 paise unexplained.

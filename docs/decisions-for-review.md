# Decisions for review

Every decision taken autonomously in the M4–M7 session. One line each: decision; alternatives;
why; where it is recorded.

1. Build M4–M7 in one session and report once, instead of stopping after each milestone
   (CONTRIBUTING rule 6, rule 11); alternative: stop after M4; why: the owner's explicit
   instruction for this session, with the local gate replacing CI; recorded in
   [build-log](build-log.md).
2. Leave the TigerBeetle start script unchanged instead of adding a small cache (pending fix
   (b)); alternatives: `--cache-grid` or the experimental memory flags; why: measured, neither
   gets a 0.17.9 replica below 1.45 GiB, so a flag would only look like a fix;
   [ADR 0014](adr/0014-ledger-intents-and-tigerbeetle-adapter.md).
3. Add `cancelled -> refund_pending` to ADR 0010's states; alternative: leave a buyer who cancels
   and then pays charged until someone notices; why: the late-capture rule (v1 audit F-3) must
   cover every terminal state that money can still reach;
   [ADR 0019](adr/0019-ordering-and-checkout.md).
4. Webhook and API fixtures are written from Razorpay's documented shapes, not captured; the
   alternative (captured test-mode traffic) needs keys and a tunnel, an owner task; why: the
   adapters must be tested now; [ADR 0020](adr/0020-payments-razorpay-and-webhooks.md).

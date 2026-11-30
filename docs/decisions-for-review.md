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
5. Revive dead jobs through a `SECURITY DEFINER` function instead of an admin `UPDATE` policy;
   alternative: let admins read queued jobs; why: queued payloads carry tenant ids, and Postgres
   checks updated rows against read policies; [ADR 0020](adr/0020-payments-razorpay-and-webhooks.md).
6. A provider order that does not match the payment (amount or receipt) is left to the retry job,
   which ends dead and visible in the admin view; alternative: fail the checkout with 500 after
   the order committed; why: the order and hold are already committed and the buyer must not see
   a server error for a provider fault; ADR 0020.
7. The test TigerBeetle data file moves from a tmpfs to the container's disk layer; alternative:
   stop other projects' containers (the owner needs them running); why: the tmpfs held 1.1 GB in
   RAM and a full check was killed for low memory;
   [ADR 0014](adr/0014-ledger-intents-and-tigerbeetle-adapter.md).
8. Refund fee split is cumulative (`floor((R + r)·F/G) − floor(R·F/G)`) instead of ADR 0011's
   per-refund floor with the remainder last; alternative: keep ADR 0011 and let TigerBeetle
   refuse the overdrawing refund; why: the property test found a sequence where ADR 0011's split
   takes more from the seller than it holds; [ADR 0011](adr/0011-money-ledger-model.md).
9. Seller refunds may only be partial once an order has shipped; a full refund after shipping
   goes through a return; alternative: allow `shipped/delivered → refund_pending`; why: ADR 0010
   has no such transition; [ADR 0021](adr/0021-money-legs-partial-refunds-and-returns.md).
10. Beta mode: checkout and everything after it sit behind `HAATLY_FEATURE_CHECKOUT` (default
    off), read at start; alternative: a runtime flag table; why: one flag, and a restart is a
    clean boundary for in-flight requests and jobs; [ADR 0024](adr/0024-beta-mode-and-feature-flags.md).
11. Production refuses a missing or `@localhost` `HAATLY_SUPPORT_EMAIL`; alternative: allow it;
    why: the privacy notice must give a real contact for data requests; ADR 0024.
12. An SMTP email adapter (standard library) beside Postmark; alternative: Postmark only; why:
    the owner may pick any provider, and most offer SMTP; [ADR 0023](adr/0023-email-recovery-privacy-and-logging.md).
13. SeaweedFS replaces MinIO for development S3 (MinIO images can no longer be pulled);
    alternative: external S3 only; why: local development and the restore drill need an S3 server
    on the machine; [ADR 0025](adr/0025-product-images-and-object-storage.md).
14. The S3 adapter signs with the standard library instead of an AWS SDK; why: four calls, tested
    against a real server; ADR 0025.
15. Product images are served by the app at a random 192-bit key with a row-level check on every
    request, `private` caching and no CDN; alternative: public CDN URLs; why: members-only images
    must never be readable by non-members; ADR 0025.
16. Seller catalog writes now 404 on another store's product (was a 500 from the foreign key);
    found by the image tests; ADR 0025.

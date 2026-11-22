# Runbook

Operational procedures. Each one says what it does, who may run it, and how to check that it
worked. Design reasons are in [`docs/adr/`](adr).

## Make a user an admin

Admins approve, suspend and reinstate stores. There is no endpoint that grants admin rights; an
operator does it with the break-glass database role, `haatly_ops` (ADR 0002, ADR 0015).

**Before you start**

- The person has registered an account with the email you will use.
- You have the `HAATLY_DB_OPS_PASSWORD` for the target database in your `.env`, and
  `HAATLY_DB_HOST` and `HAATLY_DB_PORT` point at that database.
- Use it sparingly. Every statement `haatly_ops` runs is written to the Postgres log, tagged
  `haatly_ops@haatly`.

**Run it**

```powershell
./tasks.ps1 make-admin person@example.com
```

| Output | Meaning | Exit code |
|---|---|---|
| `granted admin to person@example.com` | The account is now an admin, and one audit row was written | 0 |
| `person@example.com is already an admin; nothing changed` | No change, and no audit row | 0 |
| `no account is registered with person@example.com` | Nothing changed. Check the spelling, or ask the person to register first | 1 |

The email is matched after trimming and lower-casing, like at login.

**Check it**

- The person signs out and in again. `GET /me` returns `"is_admin": true`.
- The grant is in the append-only audit log, written in the same transaction as the change:

  ```sql
  SELECT occurred_at, action, details FROM platform.audit_log
  WHERE action = 'identity.admin_granted' ORDER BY occurred_at DESC;
  ```

  `details` is `{"via": "make-admin", "database_role": "haatly_ops"}`.

**Removing admin rights** has no task yet. Until it does, it is a manual `UPDATE` as `haatly_ops`,
which the Postgres log records.

## Retry a dead job

Jobs that failed `max_attempts` times are `dead` (ADR 0003). An admin can see and revive them.

1. `GET /v1/admin/jobs/dead` lists id, kind, attempts and the last error. Payloads are not shown.
2. Fix the cause first (for example Razorpay credentials, or TigerBeetle unreachable).
3. `POST /v1/admin/jobs/{id}/retry` queues it again with zero attempts. Answer 202. The action is
   written to `platform.audit_log` as `platform.job_retried`.

A second retry of the same job answers 404: it is no longer dead.

## Look at dead-lettered webhooks

`GET /v1/admin/webhooks/dead-lettered` lists Razorpay webhooks whose body was signed correctly
but did not match the expected shape. The payload is not shown (it carries buyer contact data);
read it from `payments.webhook_inbox` as `haatly_ops` if needed. Razorpay retries for 24 hours,
so a schema fix deployed within that time recovers the event.

## Set a store's platform fee

`PUT /v1/admin/stores/{store_id}/platform-fee` with `{"platform_fee_bps": n}`, 0 to 10 000.
It applies to orders placed afterwards; placed orders keep the fee they were placed with.
Audited as `store.platform_fee_changed`.

## Reconciliation exceptions

`reconciliation.daily` runs every day (ADR 0022). Open exceptions:
`GET /v1/admin/reconciliation/exceptions`.

| Kind | Meaning | What to do |
|---|---|---|
| `missing_capture` | Razorpay captured a payment Haatly has no record of | Find the order by `details.provider_order_id`; if it is ours, the poll job or a webhook replay records it; otherwise refund it from the Razorpay dashboard |
| `amount_mismatch` | Razorpay captured a different amount | Compare with the order total; the late-capture rule refunds mismatches automatically, so a lasting one needs investigation |
| `ledger_mismatch` | A store's payable in TigerBeetle differs from Postgres | Run the ledger reconciler, check `ledger.drift` and pending intents; never adjust balances by hand |

Exceptions resolve themselves when a later run no longer sees them. Stuck refunds are settled by
the job from Razorpay's own record; never update `payments.refunds` by hand.

## Payouts

`payouts.sweep` runs weekly and pays each store for orders that completed their 7-day return
window. Development uses `SimulatedPayouts`. Razorpay Route is built but not enabled; enabling it
needs Route activation on the Razorpay account and a linked account per store (owner task).
A failed payout returns the money to the seller's payable, and its orders count as unpaid again,
so the next weekly sweep retries them (migration 0020). To retry sooner, fix the cause and run
the sweep job.

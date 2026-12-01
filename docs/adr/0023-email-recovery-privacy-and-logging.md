# 0023 Email, account recovery, privacy and logging

- Status: Implemented (5ef91d4, e26f439)
- Date: 2026-11-22

## Context

Review findings H2 (no account recovery), M2 (registration reveals existing emails), M8 (DPDP Act
2023) and L5 (logging) were placed in M7 (`docs/roadmap.md`). ADR 0013 promised an `EmailSender`
port. The real email provider is the owner's choice.

## Decision

### Email

- `EmailSender` is a port in the platform kernel; messages are plain text with a tag.
- Adapters: `MemoryEmailSender` (tests), `FileEmailSender` (development; one JSON file per message
  in `build/email-outbox`), `PostmarkEmailSender` (HTTP API, tested against a mock transport with
  the documented request shape). Decided autonomously: Postmark is the first real adapter because
  its API is one authenticated POST; the owner may choose another provider, which is one adapter.
- `SmtpEmailSender` (STARTTLS on port 587 with a username and password, sent from a thread so
  the event loop is not blocked) works with any provider that offers SMTP. Decided autonomously:
  it uses the standard library only and is tested against a fake connection.
- `HAATLY_EMAIL_PROVIDER` selects the adapter. Staging and production refuse `memory` and
  `file`, Postmark without `HAATLY_POSTMARK_SERVER_TOKEN`, and SMTP without host, username and
  password.
- Email is sent after the transaction commits, never inside it (rule 5). A failed send is logged
  with its tag only and does not fail the request; the user can ask again.

### Registration, verification and reset

- `POST /v1/auth/register` always answers 202 `check_your_email` and sets no session (M2). A new
  address gets a verification link; an address that already has an account gets "you already have
  an account" with a reset link. Both paths spend one Argon2 hash, so timing does not tell them
  apart. The register limit (10 an hour per IP) still applies.
- Tokens are 256-bit random secrets; only their SHA-256 is stored in `identity.email_tokens`
  (system-only RLS). Claiming one is a conditional update (`used_at IS NULL AND expires_at >
  now`), so a token works once. Verification lasts 24 hours, reset 30 minutes. Issuing a new token
  retires the user's unused tokens of the same purpose.
- `POST /v1/auth/password-reset` always answers 202, rate-limited 10 an hour per IP and 5 an hour
  per email. Confirming a reset sets the new hash and deletes every session in one transaction.
- Opening a store requires a verified email (403 `email_not_verified`).
- `/account/verify` and `/account/reset` are small pages with a strict CSP that complete the links
  from the emails.

### DPDP Act 2023

- Registration requires `privacy_version` equal to the current notice version
  (`PRIVACY_VERSION`); the version and time are stored on the user.
- `/privacy` publishes the notice: what is kept, why sellers see member emails, retention periods,
  and deletion.
- `DELETE /v1/me` (password required) anonymises the account: email becomes
  `deleted-<id>@deleted.invalid`, the password hash is replaced, sessions and email tokens are
  deleted, and an `identity.account_deleted` audit row is written. The app role still cannot
  update `email`; `identity.anonymise_user` is a `SECURITY DEFINER` function that only the user
  themselves may call. Orders keep their delivery address for the retention period.
- Decided autonomously: a store owner cannot delete the account (409 `close_store_first`) until a
  store-closing flow exists, because the store's orders, payouts and members depend on the owner.
- Decided autonomously, for owner and legal review: orders, payments, refunds and delivery
  addresses are kept 8 years for tax and accounting records, then deleted or anonymised. The
  anonymising job for that horizon is not built yet (nothing is 8 years old).

### Logging

- `configure_logging` installs one JSON handler on the root logger (production API and worker):
  time, level, logger, message, request id, and a short allow-list of extra fields.
- The request id is carried in a context variable set by `RequestIdMiddleware`.
- Every message and extra field is scrubbed: email addresses become `[email]`, and any run of 32 or
  more token characters becomes `[redacted]`. Exceptions are logged by type name only.

## Consequences

- No flow depends on email arriving: a lost verification or reset email is recovered by asking
  again.

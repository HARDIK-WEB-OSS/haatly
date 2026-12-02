# Configuration

Every setting is an environment variable. In development they come from `.env` (created by
`./tasks.ps1 setup` from `.env.example`); in production from the server's `.env` next to
`compose.prod.yaml` (template: `docker/prod.env.example`). Secrets are never committed, printed or
logged. Staging and production refuse to start with unsafe values; the "refused in production"
column says what is checked.

## Application

| Variable | Default | Meaning | Refused in staging/production |
|---|---|---|---|
| `HAATLY_ENVIRONMENT` | `development` | `development`, `test`, `staging` or `production` | — |
| `HAATLY_PUBLIC_ORIGIN` | `https://localhost:8443` | The site's origin; the origin check and email links use it | not `https://` |
| `HAATLY_TRUSTED_PROXIES` | empty | Comma-separated addresses allowed to set `X-Forwarded-For` (Caddy) | empty |
| `HAATLY_FEATURE_CHECKOUT` | `false` | Turns on everything from M4 onwards: stock, orders, payments, payouts (ADR 0024) | — |
| `HAATLY_SUPPORT_EMAIL` | `support@localhost` | Contact address on the privacy notice, terms and "report a problem" | empty or `@localhost` |
| `HAATLY_OPERATOR_NAME` | `the Haatly team` | Who runs the service, named in the policies | — |
| `HAATLY_WORKER_IDLE_SECONDS` | `5` | Worker sleep when there is nothing to do | — |

## Database

| Variable | Default | Meaning | Refused |
|---|---|---|---|
| `HAATLY_DB_HOST` | `127.0.0.1` | Postgres host (`postgres` inside compose) | — |
| `HAATLY_DB_PORT` | `55432` | Postgres port (`5432` inside compose) | — |
| `HAATLY_DB_NAME` | `haatly` | Database name | — |
| `HAATLY_DB_OWNER_PASSWORD` | required | Password of `haatly_owner` (migrations) | shorter than 24 characters |
| `HAATLY_DB_APP_PASSWORD` | required | Password of `haatly_app` (API and worker) | shorter than 24 characters |
| `HAATLY_DB_OPS_PASSWORD` | none | Password of `haatly_ops`, break-glass (runbook) | — |
| `POSTGRES_SUPERUSER_PASSWORD` | required in compose | The `postgres` superuser, used only by the container | — |

## Ledger (TigerBeetle)

| Variable | Default | Meaning |
|---|---|---|
| `HAATLY_TIGERBEETLE_ADDRESSES` | `127.0.0.1:13000` | Replica address (`tigerbeetle:3000` in compose) |
| `HAATLY_TIGERBEETLE_CLUSTER_ID` | `0` | Cluster id |
| `HAATLY_TIGERBEETLE_TIMEOUT_SECONDS` | `5` | Client timeout |
| `HAATLY_LEDGER_BACKSTOP_SECONDS` | `30` | When an unapplied intent is retried by a job |
| `HAATLY_LEDGER_RECONCILE_EVERY_SECONDS` | `60` | Intent reconciler period |
| `HAATLY_TIGERBEETLE_CACHE_GRID` | `512MiB` (prod) | Replica grid cache (compose only); sized for a 4 GB VM |
| `TIGERBEETLE_DEVELOPMENT` | empty in prod | Development mode for the replica (compose only) |

## Payments (Razorpay)

| Variable | Default | Meaning | Refused in production |
|---|---|---|---|
| `HAATLY_PAYMENTS_PROVIDER` | `fake` | `razorpay` or `fake`; `fake` offers a simulated payment button | not `razorpay` |
| `HAATLY_RAZORPAY_KEY_ID` | empty | Key id (test or live) | empty |
| `HAATLY_RAZORPAY_KEY_SECRET` | empty | Key secret | empty |
| `HAATLY_RAZORPAY_WEBHOOK_SECRET` | empty | Webhook signing secret | empty |
| `HAATLY_RAZORPAY_BASE_URL` | `https://api.razorpay.com` | API base | not `https://` |
| `HAATLY_RAZORPAY_TIMEOUT_SECONDS` | `10` | HTTP timeout | — |
| `HAATLY_ORDER_HOLD_SECONDS` | `600` | How long stock is held for an unpaid order | outside 1–3600 |
| `HAATLY_PAYMENTS_POLL_EVERY_SECONDS` | `60` | Poll for payments whose webhook did not arrive | — |
| `HAATLY_ORDERS_EXPIRE_EVERY_SECONDS` | `30` | Sweep for expired holds | — |

The payment settings are read only when `HAATLY_FEATURE_CHECKOUT=true`.

## Email

| Variable | Default | Meaning | Refused |
|---|---|---|---|
| `HAATLY_EMAIL_PROVIDER` | `file` | `memory`, `file`, `postmark` or `smtp` | `memory` or `file` |
| `HAATLY_EMAIL_FROM` | `Haatly <no-reply@localhost>` | Sender | — |
| `HAATLY_EMAIL_OUTBOX_DIR` | `build/email-outbox` | Where the `file` provider writes messages | — |
| `HAATLY_POSTMARK_SERVER_TOKEN` | empty | Postmark token | empty with `postmark` |
| `HAATLY_POSTMARK_BASE_URL` | `https://api.postmarkapp.com` | Postmark API | — |
| `HAATLY_SMTP_HOST` | empty | SMTP server (STARTTLS) | empty with `smtp` |
| `HAATLY_SMTP_PORT` | `587` | SMTP port | — |
| `HAATLY_SMTP_USERNAME` | empty | SMTP user | empty with `smtp` |
| `HAATLY_SMTP_PASSWORD` | empty | SMTP password | empty with `smtp` |

## Product images (S3)

| Variable | Default | Meaning | Refused |
|---|---|---|---|
| `HAATLY_OBJECT_STORE` | `memory` | `memory` or `s3` | not `s3` |
| `HAATLY_S3_ENDPOINT` | `http://127.0.0.1:58333` | S3 endpoint (SeaweedFS in development and the `local-s3` profile) | — |
| `HAATLY_S3_REGION` | `us-east-1` | Signing region | — |
| `HAATLY_S3_BUCKET` | `haatly-media` | Bucket; `haatly-bucket` creates it | — |
| `HAATLY_S3_ACCESS_KEY` | empty | Access key | empty |
| `HAATLY_S3_SECRET_KEY` | empty | Secret key | empty |
| `HAATLY_S3_TIMEOUT_SECONDS` | `10` | HTTP timeout | — |

## Android app (Trusted Web Activity)

| Variable | Default | Meaning |
|---|---|---|
| `HAATLY_ANDROID_PACKAGE` | `in.haatly.app` | Package name served in `/.well-known/assetlinks.json` |
| `HAATLY_ANDROID_CERT_SHA256` | empty | Comma-separated SHA-256 fingerprints of the signing certificates (release key and, with Play App Signing, Google's key); empty serves `[]` |
| `HAATLY_ANDROID_KEYSTORE` | — | Build only: path to the keystore for `./tasks.ps1 android-build` |
| `HAATLY_ANDROID_KEYSTORE_PASSWORD` | — | Build only |
| `HAATLY_ANDROID_KEY_ALIAS` | — | Build only |
| `HAATLY_ANDROID_KEY_PASSWORD` | — | Build only |

## Production compose only

| Variable | Meaning |
|---|---|
| `HAATLY_DOMAIN` | The domain Caddy serves and gets a certificate for |
| `HAATLY_ACME_EMAIL` | Contact for Let's Encrypt |
| `HAATLY_ARCHIVE_MODE` | Postgres WAL archiving: `on` (compose default) needs a WAL-G target in `WALG_S3_PREFIX` or `WALG_FILE_PREFIX`; `off` (the example `.env`) when there is none, or WAL files pile up |
| `WALG_S3_PREFIX`, `WALG_FILE_PREFIX`, `WALG_COMPRESSION_METHOD` | WAL-G target (ADR 0012) |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION`, `AWS_ENDPOINT` | WAL-G object storage credentials |
| `COMPOSE_PROFILES` | `local-s3` runs SeaweedFS on the server; leave empty with external S3 |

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

**On the production server.** Postgres is reachable only inside Docker, so run the command in a
one-off `api` container. The app containers do not carry the ops password; pass it from `.env`
for this one command:

```sh
ssh deploy@<domain>
cd /srv/haatly
docker compose -f compose.prod.yaml --env-file .env run --rm --no-deps -T   -e HAATLY_DB_OPS_PASSWORD="$(sed -n 's/^HAATLY_DB_OPS_PASSWORD=//p' .env)"   api python -m haatly.identity.adapters.make_admin person@example.com
```

`haatly:prod` is the image of the live release; `deploy.ps1` tags it on every deploy and rollback.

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

## Deploy to a server (production compose)

Files: `compose.prod.yaml`, `docker/caddy/prod/Caddyfile`, `docker/postgres/Dockerfile` (PostGIS
plus WAL-G v3.0.10, checksum-verified at build), `docker/seccomp/io-uring.json`, and
`docker/prod.env.example`.

1. On the VM (Linux, Docker Engine, `kernel.io_uring_disabled=0`), clone the repository at the
   release commit.
2. Copy `docker/prod.env.example` to `.env` and fill every value. Generate passwords with
   `openssl rand -hex 24`. `HAATLY_PUBLIC_ORIGIN` is `https://<domain>`.
   `TIGERBEETLE_DEVELOPMENT` stays empty in production (Direct IO, full batch size).
3. Point the domain's A record at the VM; open ports 80 and 443 only.
4. `docker compose -f compose.prod.yaml up -d --build`. Caddy obtains the certificate.
5. Check: `curl https://<domain>/ready` answers `{"status":"ready"}`; `docker compose -f
   compose.prod.yaml ps` shows `api` healthy and `worker` running.
6. Make the first admin (see "Make a user an admin"), connecting to the production database.

The API refuses to start in production without trusted proxies, strong secrets and a real email
provider, and without the three Razorpay keys when `HAATLY_FEATURE_CHECKOUT=true`. With checkout
off the Razorpay values may stay empty. Read `docker compose logs api` if it exits.

## Database migrations and downgrades (review finding L9)

Every `downgrade()` drops the module's schema. Downgrades are for development and the migration
round trip only. Production never runs `alembic downgrade`: a bad migration is fixed with a new
forward migration.

## Postgres backups with WAL-G

- WAL is archived continuously: `archive_command = wal-g wal-push %p`, `archive_timeout = 60`.
- Off-site storage is S3-compatible object storage (`WALG_S3_PREFIX`, `AWS_*`, `AWS_ENDPOINT`
  for non-AWS providers). For a local drill, `WALG_FILE_PREFIX=/walg` writes to the `walg-local`
  volume instead.
- Take a base backup daily (host cron):

  ```sh
  docker compose -f compose.prod.yaml exec -T -u postgres postgres \
    wal-g backup-push /var/lib/postgresql/data
  ```

- Keep 14 days: `wal-g delete retain FULL 14 --confirm` weekly.
- Check: `wal-g backup-list` shows today's backup.

## Point-in-time restore

1. Stop the app: `docker compose -f compose.prod.yaml stop api worker`.
2. Stop Postgres and move its volume aside (never delete it until the restore is verified).
3. Start a Postgres container on an empty data directory, with the same WAL-G environment, and
   run `wal-g backup-fetch /var/lib/postgresql/data LATEST` (or a named backup older than the
   target time).
4. In the data directory, create `recovery.signal` and append to `postgresql.auto.conf`:

   ```
   restore_command = 'wal-g wal-fetch %f %p'
   recovery_target_time = '2026-11-22 10:15:00+00'
   recovery_target_action = 'promote'
   ```

5. Start Postgres; wait for `database system is ready to accept connections` after
   `recovery stopping before commit` in the log.
6. Restored Postgres is now behind TigerBeetle. Run the ledger reconciler (it adopts transfers
   whose intents exist and records the rest as drift, ADR 0009, ADR 0012) and the daily
   reconciliation; investigate every exception before starting the app.
7. Start `api` and `worker`.

Measured locally on 2026-11-22: see `docs/build-log.md` (M7 staging).

## TigerBeetle backup and restore

TigerBeetle runs one replica (ADR 0012); its data file is `/data/0_0.tigerbeetle` in the
`tigerbeetle-data` volume.

- **Cold copy**, nightly: stop `api`, `worker` and `tigerbeetle`, copy the data file to off-site
  storage with its SHA-256, start them again. A running replica's file is not a consistent copy.
- **Rebuild from Postgres** after a lost or corrupt data file: format a new file, start the
  replica, then mark every applied intent unverified (`UPDATE ledger.intents SET verified_at =
  NULL WHERE status = 'applied'` as `haatly_ops`); the reconciler replays them with their
  deterministic ids (ADR 0014). Check that `ledger.drift` stays empty and the daily
  reconciliation reports no `ledger_mismatch`.

## Prepare a new server

Who: the owner, once per VM (Ubuntu 24.04, 2 vCPU and 4 GB RAM or more).

1. As root on the VM: `sh deploy/bootstrap.sh "<your ssh public key>"` (copy the file there with
   `scp`). It installs Docker from Docker's repository, creates the `deploy` user with your key,
   turns off SSH passwords and root login, enables the firewall (22, 80, 443), fail2ban for SSH,
   unattended upgrades, and the nightly backup timer (02:30 IST).
2. As `deploy`: put `.env` in `/srv/haatly` from `docker/prod.env.example` (see
   `docs/configuration.md`). Fill every password, key, domain and email value; the Razorpay keys
   (while checkout is off), the Postmark token (with SMTP), the WAL-G values (with
   `HAATLY_ARCHIVE_MODE=off`) and `HAATLY_ANDROID_CERT_SHA256` may stay empty. Generate secrets
   with `openssl rand -hex 24`.
   `HAATLY_BACKUP_PASSPHRASE` encrypts backups: keep a copy outside the server, or the backups
   cannot be read.
3. Check: `ssh deploy@<vm> docker ps` works; `sudo ufw status` lists only 22, 80 and 443.

## Azure for Students VM

Who: the owner. Target: Ubuntu Server 24.04 LTS x64, size B2s (2 vCPU, 4 GB RAM), region Central
India, domain `<name>.centralindia.cloudapp.azure.com`. Only free features are used: no Azure
DNS zone, no managed database, no Blob storage.

1. **Create the VM** in the Azure portal: image Ubuntu Server 24.04 LTS x64, size B2s, region
   Central India, authentication "SSH public key", username `azureuser`.
2. **Network security group** (VM → Networking → inbound port rules): allow TCP 22 (better: only
   from your own IP), TCP 80 and TCP 443. Deny everything else (the default). The VM's own
   firewall (ufw) allows the same ports after bootstrap.
3. **DNS name label**: VM → Overview → DNS name → Configure → set the label to `<name>`. The site
   is then `<name>.centralindia.cloudapp.azure.com`; that is `HAATLY_DOMAIN`, and
   `HAATLY_PUBLIC_ORIGIN` is `https://<name>.centralindia.cloudapp.azure.com`. Caddy gets the TLS
   certificate itself once ports 80 and 443 are open.
4. **Bootstrap** from your machine (the key is the public key `deploy.ps1` will use):

   ```powershell
   scp deploy/bootstrap.sh azureuser@<domain>:~/
   ssh azureuser@<domain> "sudo sh ~/bootstrap.sh '<contents of your .pub key>'"
   ```

   Besides the steps in "Prepare a new server" it adds a 2 GB swap file. `azureuser` keeps sudo;
   root login and SSH passwords are turned off.
5. **`.env`**: fill a copy of `docker/prod.env.example` on your machine, then
   `scp .env deploy@<domain>:/srv/haatly/.env` and `ssh deploy@<domain> chmod 600 /srv/haatly/.env`.
   For Rs 0: `HAATLY_FEATURE_CHECKOUT=false`, empty Razorpay keys, `HAATLY_ARCHIVE_MODE=off` (no
   WAL-G bucket), `COMPOSE_PROFILES=local-s3` (SeaweedFS on the VM), `HAATLY_EMAIL_PROVIDER=smtp`
   with a free SMTP account (for example Gmail with an app password: host `smtp.gmail.com`, port
   587; `HAATLY_EMAIL_FROM` must be that account's address).
6. **Deploy**: `./deploy.ps1 -Server <domain>` (see "Deploy and roll back").
7. **First admin**: register on the site, then run the server command in "Make a user an admin".

**Memory (4 GB).** Ceilings in `compose.prod.yaml`: Postgres 768 MB (`shared_buffers` 192 MB,
60 connections), TigerBeetle 1280 MB (cache grid 512 MiB), API 512 MB, worker 512 MB, SeaweedFS
384 MB, Caddy 128 MB. After the first deploy run `docker stats --no-stream`. If a container
restarts with exit code 137 (`docker inspect -f '{{.State.OOMKilled}}' <container>` says `true`),
raise that service's `mem_limit`. TigerBeetle is the first candidate.

**Backups on one VM.** Nightly backups go to SeaweedFS on the same disk. They protect against
mistakes, not against losing the VM. Copy the newest ones off the server weekly:

```sh
ssh deploy@<domain> "cd /srv/haatly && docker compose -f compose.prod.yaml --env-file .env run --rm --no-deps -T api haatly-objects latest postgres/"
ssh deploy@<domain> "cd /srv/haatly && docker compose -f compose.prod.yaml --env-file .env run --rm --no-deps -T api haatly-objects get <key from above>" > haatly-backup.dump.enc
```

## Deploy and roll back

From the development machine, with everything committed:

```powershell
./deploy.ps1 -Server <vm address>
```

It checks that the server has `/srv/haatly/.env` and Docker, builds `haatly:<commit>` and the
Postgres image for `linux/amd64`, copies them over SSH (the Postgres image only when it changed),
copies the compose files, runs `docker compose up -d --wait` (migrations first), checks `/ready`
inside the API container, tags the release `haatly:prod` (used by backups and one-off commands)
and removes release images other than the current and previous one. If any step fails it starts
the previous image again. The first SSH connection accepts the server's host key; a changed key
is refused. To roll back on purpose:

```powershell
./deploy.ps1 -Server <vm address> -Rollback
```

Migrations are forward-only (L9): rolling back the code after a migration runs the old code on
the new schema. Every migration so far only adds; keep it that way, or restore from backup.

## Nightly backups

`deploy/backup.sh` (systemd timer `haatly-backup.timer`) writes two encrypted objects to the
`HAATLY_BACKUP_BUCKET` bucket and keeps the newest `HAATLY_BACKUP_KEEP` (30) of each:

- `postgres/<time>.dump.enc`: `pg_dump --format=custom`, AES-256 (OpenSSL, PBKDF2, 600 000
  rounds) with `HAATLY_BACKUP_PASSPHRASE`.
- `tigerbeetle/<time>.tar.enc`: a cold copy of the data volume. The API, worker and TigerBeetle
  stop for the copy (about a minute) and start again even if the copy fails.

WAL-G archiving (above) gives point-in-time recovery on top of these nightly dumps.

Check: `systemctl list-timers haatly-backup.timer` shows the next run;
`journalctl -u haatly-backup` ends with `backup <time> uploaded`.

## Restore drill

Run monthly, and before trusting a new server: `sh deploy/restore-drill.sh` on the server (or
on local staging with the same `.env`). It downloads the newest dumps, restores them into a
separate compose project `haatly-drill` without touching production, checks that TigerBeetle
answers and prints counts of users, orders and products with the time taken, then removes the
drill project. Record the time in the build log.


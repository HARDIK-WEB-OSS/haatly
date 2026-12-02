# Build log

Each entry: date, what was done, commits, exit numbers, what is next. A new session resumes from
`git log` and this file.

## 2026-11-21: state at the start of the autonomous M4–M7 session

1. M0–M3 are pushed (last pushed commit 2eafe51). Nine local commits follow it, up to 1c40cfd.
2. Step 0 of M4 is committed: `/v1` (2ef8b73), TigerBeetle readiness (d471cc8), ledger RLS owner
   model (4237b7b, ADR 0014), ledger kernel (429f2cb), the idempotent HTTP helper (1c40cfd).
3. Pending fix (c), refuse to test while the app profile runs, is committed (b9ca0f3).
4. Pending fix (a), remove leftover testcontainers by label before check/test, is not done.
   Two leftover containers (TigerBeetle, PostGIS) were found and removed by hand this session.
5. Pending fix (b), a small TigerBeetle cache for test and dev, is not done.
6. Step 1 (inventory) is uncommitted: `src/haatly/inventory`, migration 0013, ADR 0018,
   `tests/inventory`, wiring in main, worker, env.py, pyproject contracts, conftest, leak suite.
7. Ordering, payments, refunds, the checkout page and the roadmap M4 items (L1, L3, L8, dead jobs,
   keyset pagination) are not started.
8. Docker Desktop was not running at the start; it was started. Host free memory: 0.87 GB of
   15.2 GB; the Docker VM has 7.4 GiB.
9. CONTRIBUTING rule 6 says stop after each milestone. The owner's instruction for this session
   overrides it: build M4–M7 and report once (docs/decisions-for-review.md, item 1).
10. Next: green gates for inventory and commit it, then fixes (a) and (b), then ordering.

## 2026-11-21: first gate runs for step 1 (inventory)

- Run 1 of `./tasks.ps1 check` was contaminated by me: new migrations (0014–0016) were written
  into `migrations/versions` while pytest ran, and `test_migrations` failed with errors after it.
  The run was stopped; the new work moved to a scratch stage until the inventory commit.
- Run 2: lint, mypy, migration round trip green; `test_discovery_latency` failed its 500 ms p95
  regression guard (broad search p95 874 ms anonymous, 1579 ms member; earlier runs 93–141 ms).
  Inventory does not touch discovery. Other projects' containers (vapas-*, durable-agent-*) had
  auto-started with Docker Desktop, which was off before this session; host free memory 1.3 GB.
- `test_discovery_latency` rerun alone right after: passed, p95 in ms: stores 28.1; every
  product 101.7 anonymous, 120.7 member; a tenth 44.7 / 71.3; under 1% 37.0 / 72.2; mixed
  48.7 / 84.4. The in-suite miss was machine load, not a regression. Stopping the other
  projects' containers was refused by the permission system; they were left running.
- Fix (a) verified: a planted container labelled `org.testcontainers=true` was removed by
  `tasks.ps1 test` before pytest started. Committed beb7f6b.
- Step 1 (inventory) committed 6371e30. Run 2 numbers: 485 tests, 484 passed, 1 failed (the
  latency guard above); total coverage 98.24%; lint, mypy, migration round trip green.
- Fix (b): not achievable with TigerBeetle 0.17.9 flags, evidence in ADR 0014.
- Next: ordering and payments (ADR 0019, ADR 0020), staged and being moved into the repo.

## 2026-11-21: M4 step 2–3 (ordering and payments): red run

Money-path tests were copied in before any implementation and run:
`pytest tests/ordering tests/payments tests/platform/domain/test_pagination.py` →
`ModuleNotFoundError: No module named 'haatly.payments'` (payments conftest);
`pytest tests/ordering tests/platform/domain/test_pagination.py` → 2 collection errors,
`cannot import name 'Cursor' from 'haatly.platform.public'` and no `haatly.ordering`.

## 2026-11-22: ordering and payments built, gate interrupted (uncommitted)

State in the working tree, not committed (rule 10: the full gate has not passed yet):

- Ordering (ADR 0019), payments with Razorpay port, httpx adapter, fake, webhook inbox, worker,
  refunds, poll job, checkout page (ADR 0020), admin dead jobs and dead letters (migration 0017,
  revive through a SECURITY DEFINER function), migrations 0014–0017, `haatly.services` shared
  wiring, keyset `Cursor`/`Page` in platform, leak suite extended to orders, payments and the
  signed webhook.
- Targeted runs that passed in this session:
  - `tests/payments/integration/test_checkout.py`: 12 passed, including the exit tests:
    50 parallel buyers on stock 1 → exactly 1 x 201 and 49 x 409 `out_of_stock`, 1 order live
    or paid, 49 cancelled `out_of_stock`; 20 webhook replays → 1 `paid` transition, 1 capture
    movement; 5 bad-signature variants → 401 with 0 inbox rows and 0 jobs.
  - `tests/payments/integration/test_lifecycle.py`: 13 passed (late capture after expiry →
    automatic full refund → `refunded`; wrong amount → refunded; limits 3 live orders and
    10 units per variant → 409 `limit_reached`, 11 units → 422; hidden price → 404; a job
    carrying another tenant's context changes nothing).
  - `tests/payments/integration/test_edges.py` + `tests/platform/integration/test_jobs.py`:
    30 passed. Domain and adapter tests: 247 passed.
  - lint (comments, ruff, format, 29 import contracts) and `mypy --strict` clean.
- Full `./tasks.ps1 check` run 3: lint, mypy and migration round trip passed; pytest collected
  682 tests and had passed everything up to `tests/payments/integration/test_edges.py` (62%)
  when Claude Code stopped it because the machine was critically low on memory (1.1 GB free).
  The leak suite, price scan and coverage gates have NOT run on this code yet.
- Next: rerun `./tasks.ps1 check` with more free memory, fix whatever the leak suite and the
  100% payments coverage gate report, then commit ordering+payments, then L1, L3, L8, keyset
  pagination of the four M2/M3 lists, and the admin platform-fee route (scripts prepared in the
  session scratchpad are not in the repo; redo from ADR 0015's "Corrections in M4" section).

## 2026-11-22: ordering and payments committed (8f32497)

- The owner asked to keep their other projects' containers running. Fix instead: the test
  TigerBeetle data file left the tmpfs (1.1 GB of RAM); the replica now uses 1.45 GiB instead of
  2.5 GiB. The start script creates `/data` itself, which the tmpfs used to provide. Cost: the
  suite is slower (full check 75 min, payments tests 25 min, against about 25 and 3 before).
- Full check run 5 (before the last fixes): lint, mypy, migration round trip green; 682 tests,
  681 passed, including the RLS leak suite and price scan with the new routes (0 leaks), total
  coverage 97.51%. The one failure was `test_worker_runs_until_stopped`, which counted one
  periodic task; there are three now, and the test names it.
- Strict coverage then showed payments at 951/957 lines, 106/114 branches. Unreachable branches
  were removed (inbox insert now `ON CONFLICT DO NOTHING`, capture outcome mapped by a table,
  one refund-completion condition) and five tests added. Rerun of `tests/payments` and the
  entrypoint tests: 109 passed; `check_package_coverage` reports payments complete.
- M4 exit numbers (from run 5 and the targeted runs): 50 parallel buyers on stock 1 → 1 x 201,
  49 x 409; 20 replays → 1 state change; 5 bad signatures → 401, 0 rows; late capture →
  automatic refund; hold limits enforced; leak suite and price scan 0 leaks.
- Next: L1, L3, L8, keyset pages of the four older lists, the admin platform-fee route, then the
  M4-closing full check.

## 2026-11-22: M4 closed

Commits: 0604f80 (L1, L3, L8), 4b6b4bb (keyset pages, admin platform-fee route).
M4-closing `./tasks.ps1 check`: exit 0. Lint, mypy, migration round trip green; 693 tests
passed in 2 h 19 min (TigerBeetle on disk, other projects' containers running); total coverage
97.80%; strict per-package coverage (inventory, ordering/domain, payments, ledger) complete;
pip-audit: no known vulnerabilities; gitleaks not installed locally (CI runs it).

M4 exit, all met:
- 50 parallel buyers on stock 1 through real checkout → exactly 1 order (1 x 201, 49 x 409).
- 20 webhook replays → 1 state change. Bad signature → 401 and 0 rows.
- Late capture → automatic full refund, order `refunded`.
- Hold limits enforced (3 live orders, 10 units per variant).
- Leak suite and price scan: 0 leaks, with the new order, payment, admin and webhook routes.
- Full check green.

Known flake: `test_forwarded_for_from_an_untrusted_peer_is_ignored` failed once and passed on
rerun; the login limits use fixed 15-minute windows and a slow run can straddle a boundary.

Next: M5 (ADR 0021). Staged in the session scratchpad: money leg builders, the property test
and migration 0018.

## 2026-11-22: M5 red run

`pytest tests/payments/domain/test_money_properties.py` before any implementation:
`ModuleNotFoundError: No module named 'haatly.payments.domain.money'`.

## 2026-11-22: M5 built (awaiting the closing check)

- Money legs on TigerBeetle ledger 1 (capture, refund, settlement), partial seller refunds,
  returns with restock, completion after the 7-day window, settlements job (ADR 0021,
  migration 0018).
- The property test found a real defect in ADR 0011's refund fee split: per-refund floors could
  overdraw `seller_payable` (G = 425, 1906 bps, refunds 372, 46, 5). Fixed with a cumulative
  split; the case is pinned as an `@example`; ADR 0011 carries the correction.
- Targeted runs: payments, ordering and inventory suites 281 passed before the fix (1 failure:
  the property test above), then domain 36 passed and `test_money_flow.py` 8 passed after it.
  M5 exit evidence: the property test (300 random sequences per run plus the pinned case) and
  `test_partial_refunds_end_to_end_reverse_in_proportion` (seller refund 30 001 paise, webhook
  fixture `refund_processed.json`, TigerBeetle balances checked to the paisa, then the rest
  refunded to exactly 0 on `seller_payable` and 0 net platform revenue).
- Next: closing `./tasks.ps1 check`, commit, then M6.

## 2026-11-22: M5 closed (6d7f8eb)

Closing check run 7: lint, mypy, migration round trip green; 754 tests, 753 passed in 49 min;
total coverage 97.89%; strict per-package coverage complete (re-run of the gate on the run's
coverage.json); pip-audit no known vulnerabilities. The one failure was
`test_concurrent_claimers_never_share_a_job` (55 of 60 claimed in one parallel round under
SKIP LOCKED); the test now claims until the queue is empty and still requires 60 distinct
jobs; rerun 7/7 passed. The claim code is unchanged since M1.

M5 exit, met:
- Hypothesis property test over random sequences of capture, partial refund, full refund,
  return and settlement keeps every account consistent and every order state legal (300 cases
  per run plus the pinned overdraft case that found the ADR 0011 defect).
- Partial refund end to end with the `refund_processed.json` fixture, checked against real
  TigerBeetle balances to the paisa.
- Full check green except the corrected flake above.

Next: M6 (payouts, reconciliation, pruning).

## 2026-11-22: M6 red run

`pytest tests/payouts` before any implementation:
`ModuleNotFoundError: No module named 'haatly.payouts'`.

## 2026-11-22: M6 built (awaiting the closing check)

- Payouts (SimulatedPayouts on the bank path; RazorpayRoute contract-tested, not enabled), daily
  reconciliation with exceptions and an admin view, stuck-refund settlement, retention job
  (ADR 0022, migration 0019).
- M6 exit tests passed on their first run (`tests/reconciliation`): 20 orders across 4 stores
  with partial refunds, completion and payouts reconcile to 0 paise unexplained, every store's
  `seller_payable` returns to exactly 0 after payout; a stuck refund is settled from Razorpay's
  record; one planted mismatch of each kind (missing capture, amount mismatch, ledger mismatch)
  is detected, listed to admins, and resolved on the next clean run.
- Hypothesis also found that the earnings test generator produced refund fee parts the real
  split never produces; the generator now uses `refund_split`, and `earning_of` refuses inputs
  that would give a negative earning.

## 2026-11-22: M6 closed (5d3077a and the payout-retry fix)

Closing check run 8: exit 0. Lint, mypy, migration round trip green; 781 tests passed in
38 min; total coverage 98.04%; strict per-package coverage complete, including payouts and
reconciliation; pip-audit no known vulnerabilities.

M6 exit, met: N = 20 simulated orders across 4 stores with partial refunds, completion and
payouts reconcile to 0 paise unexplained; a stuck refund is settled by reconciliation; one
planted mismatch of each kind (missing capture, amount mismatch, ledger mismatch) is detected.

After the check, writing the runbook exposed a gap: a failed payout kept its orders marked as
paid out. Fixed in its own commit (migration 0020, items keyed by order and payout); migration
round trip green; payouts and reconciliation tests 25 passed.

Next: M7.

## 2026-11-30: state at the start of the autonomous completion session

1. P1 (M4) and P2 (M5–M6) are closed with their exit numbers above (8f32497 … cf0bd5a).
2. M7 was committed in 5ef91d4 (recovery, privacy, JSON logs, seccomp, prod compose) and
   ff20d24 (WAL-G glibc), with no build-log entry and no recorded closing check.
3. Half-done work sat on `wip-beta-mode`: checkout behind `HAATLY_FEATURE_CHECKOUT`, `/terms`,
   operator and support contact, SMTP email. Two beta-mode tests failed (identity pages used the
   checkout stylesheet; the privacy notice said "checkout"; the webhook route is not in the schema).
4. Fixed, targeted suites green (beta mode 5, recovery, security leak suites, lint, mypy), committed
   as e26f439 with ADR 0024, and fast-forwarded onto `main`; the branch is deleted.
5. Docker: no Haatly or test containers running; other projects' containers are all exited.
6. Memory: 16 GB machine with about 0.7 GB free at start; one heavy job at a time (rule 12).
7. P3 left: the image upload pipeline with MinIO; ADR 0023 still says Accepted; the closing
   `./tasks.ps1 check` for P3.
8. P4 (website), P5 (Android TWA) and P6 (production proof) are not started.
9. New dependencies this session follow the prompt's pre-approved list; anything else gets an ADR.
10. Next: images (ADR 0025), then the P3 closing check, then P4.

## 2026-11-30: P3 images, P4 backend and the website (in progress)

- e26f439 beta mode; b7b43f9 product images (ADR 0025). Image tests 20 passed; S3 adapter 4
  passed against a real SeaweedFS (MinIO images can no longer be pulled). Security suites 11
  passed with the image routes. The image tests found a pre-existing defect: a seller adding a
  variant to another store's public product got a 500 (foreign key) instead of 404; fixed.
- Shopping catalog (ADR 0026): categories, fabric, size, colour, browse with filters, three
  sorts and keyset cursors, coarse stock state through `inventory.stock_states`. Browse tests 5
  passed on the first run, including "a non-member cannot find a hidden price by filtering".
  A first try opened `stock_levels` to buyers; the existing inventory isolation test failed, and
  the design changed to a function instead of weakening the test.
- Shopping module (ADR 0027): wishlist, cart, addresses, delivery radius, deletion trigger.
  Shopping tests 8 passed.
- Seller payout statement, admin audit log and user lookup (audited), read endpoints for the
  website (product by id, covers, store by slug, order events, returns, stock states, delivery).
- Website (ADR 0028): Jinja2 + Tailwind v4 standalone + vendored HTMX 2.0.4; buyer, seller and
  admin pages; PWA manifest, service worker and offline page; web tests 7 passed plus a
  stylesheet coverage test (found an undefined `prose` class).
- Next: suites green, commit, Playwright journeys at 1280 and 360 px with screenshots,
  Lighthouse, then the closing check for P3/P4.

## 2026-11-30: session stopped (usage limit), work saved on wip-p4

- Uncommitted P4/P5/P6 work is committed as WIP on branch `wip-p4` (not on main): shopping
  catalog, shopping module, admin desk, payout statement, website, PWA, E2E and Lighthouse
  tests, Android build tool, deploy scripts (bootstrap, backup, restore drill), configuration.md.
- Last known gate state: lint, mypy, import contracts and the comment checker green; tests/web 7
  passed; earlier security run failed only on the `{product_id}` placeholder (fixed); a rerun of
  tests/security and test_entrypoints was still running when the session ended.
- Next: rerun tests/security; fix any leaks or 500s from web routes; commit to main; run
  `./tasks.ps1 e2e` (journeys, screenshots, Lighthouse); `./tasks.ps1 android-build`; deploy.ps1
  with rollback; runbook; staging proof with compose.prod.yaml; full `./tasks.ps1 check`.

## 2026-12-01: security rerun, web page-size fix

- Rerun of tests/security: price-field scan 184 routes x 4 foreign actors x 3 states = 2208
  cases, 15 failures; the first is `GET /account/memberships` -> 500, not a price leak. Cause:
  the website asked the API for `limit=200`, above `MAX_PAGE_SIZE` (100); the API answered
  422 and the page 500. The same request on the seller dashboard and store page failed silently
  (0 join requests, no membership badge).
- Fix: `Internal.every()` follows the API cursor 100 at a time (cap 1000); the memberships,
  seller members, seller dashboard and store pages use it. Red first: new
  `test_membership_pages_show_memberships` failed with 500, then passed; tests/web 11 passed;
  ruff, mypy, comment checker green.
- Two reruns of the price scan were stopped by the host for low memory (about 1.7 GB free;
  Docker VM limit 7.9 GB). Whether the other 14 failures share this cause is not yet shown.
- Next: rerun the price scan alone with more memory free, then the leak and RLS suites and
  test_entrypoints, then commit to main and continue with `./tasks.ps1 e2e`.

## 2026-12-01: security suites green (ad4309f … 18cb796)

- Price-field scan: 184 routes x 4 foreign actors x 3 store states = 2208 cases, 0 leaks,
  2 passed (19 min). RLS leak suite: 2208 cases, 0 leaks; with test_entrypoints 17 passed (18 min).
- What it took: the 15 failures were 500s from the `limit=200` bug (6e8bc10). The suites then
  listed 39 website form routes as uncovered: they had no form bodies, and forms answer 303.
  `WEB_FORMS` now declares every form route and a missing one fails the suite (it found
  `POST /admin/jobs/{job_id}/retry`). The RLS suite then reported 114 leaks; the causes were:
  - `/v1/stock-states` reported `out_of_stock` for every requested id, including hidden ones.
    Red test `tests/inventory/integration/test_stock_states.py` (2 failed), fixed in
    `Availability.states`, inventory 34 passed. The SQL function was already correct.
  - Echoes of the requester's own URL (Report-a-problem mail body, sign-in `next`). Sign-in
    after a POST now returns to the form's page, not the POST URL; `safe_next` refused `//` but
    not `/\` (open redirect) — fixed; red test `tests/web/test_return_paths.py`, 13 passed.
  - Register/forgot became uncovered in the full run because of the 10/hour per-IP limits; the
    suite clears counters per route.
- Memory: background runs were killed twice by the host; foreground waits avoid that.
- Next (wrap-up prompt of 2026-12-01): scope freeze and flags, full `./tasks.ps1 check`, E2E on
  desktop and mobile, Android build, prod-compose staging, restore drill, deploy dry run.

## 2026-12-02: full check, E2E and Lighthouse (2f46179 … 045bc4d)

- Full `./tasks.ps1 check` (3 h 02 min under memory pressure): lint, mypy, 37 import contracts,
  comment check and migration round trip green; tests 879 passed, 3 failed; coverage 96%.
  The 3 failures, each fixed or explained and rerun on its own:
  - `test_browse` expected hidden variants as `out_of_stock`; after a3583c5 they are absent,
    which still hides their real state. Assertion updated (00a7529); browse tests pass.
  - `test_object_store` backup command: the test SeaweedFS had `-volume.max=4`, too few for a
    second bucket (production uses `-volume.max=0`). Matched production (4f5b1fb); 5 passed.
  - Discovery latency p95 855 ms > 500 ms budget three hours into the loaded run; alone it
    passed (p95 of every scenario under the budget). Budget not changed; re-measure on staging.
- E2E (Playwright): the harness had never run. Fixed: event-loop conflicts, a worker beside the
  live site (stock and refunds are projected by jobs), waits after saves, selectors that matched
  another test's data. Run of 2026-12-02 12:30: 9 passed (7 journeys at 1280 and 360 px,
  Lighthouse, PWA installable) in 5 min 30 s.
- Lighthouse mobile: home 82/100/100, listing 82/98/100, product 97/100/100 (perf/a11y/BP).
- UI: listing filters collapsed on phones so results come first (b45f769).
- Screenshots: docs/screenshots/ (home, listing, product, pay, order, seller, admin at 360/1280).
- Last E2E rerun took 2 h 57 min with the machine paging (33.9 of 39.2 GB committed): 6 passed,
  1 timed out (mobile buy journey, which passed twice before). Not counted as a pass or a fail.
- Android: tooling ready (Microsoft JDK 17, resumable downloads); the SDK download and build
  are left to the owner by request.
- PayPal: requested, then deferred by the owner; nothing built.
- Next: free memory, rerun the full check and E2E, then prod-compose staging, restore drill and
  deploy dry run.

## 2026-12-02: Azure for Students deploy preparation (files only, nothing run)

- On the owner's instruction no tests, containers, builds or checks were run for this step
  (commit hooks ran as usual).
- Production compose: SMTP settings passed to the app; memory ceilings for a 4 GB B2s VM;
  Postgres sized (60 connections, 192 MB shared buffers); TigerBeetle cache grid 512 MiB.
- `docker/prod.env.example`: SMTP email, `HAATLY_ARCHIVE_MODE=off`, 512 MiB grid cache.
- Startup with checkout off and empty Razorpay keys needed no change: payment settings are read
  only when checkout is on (`test_production_starts_without_any_razorpay_setting`).
- `deploy.ps1` for a fresh server: host key on first connect, `.env` and Docker check, linux/amd64
  builds, `haatly:prod` tag, unchanged Postgres image not re-sent, old images removed.
- `deploy/bootstrap.sh`: 2 GB swap file. Runbook: Azure steps and the server make-admin command.
- Not verified: the prod compose on a 4 GB machine (memory ceilings, TigerBeetle with 512 MiB),
  first-time TLS on the cloudapp.azure.com name, the new deploy.ps1 steps. Watch these on the
  first deploy.

## 2026-12-02: CI run 46873999854 failed the strict package coverage gate

- Tests passed in CI (total 96.58%); `tools/check_package_coverage.py` failed. The local report
  of the full check showed the same gaps:
  - `inventory/domain/availability.py` `state_of`: unused since stock states are graded in SQL;
    removed with `LOW_STOCK`.
  - `inventory/app/availability.py:18`: covered by `test_browse` once its assertion was fixed.
  - `payouts/app/payouts.py:85`: the statement's non-seller guard is unreachable through the
    API (the route answers 404 first); new service-level test.
- Verified: browse, inventory and payouts tests 60 passed with both inventory files at 100%;
  payouts 22 passed (35 min, machine paging) with line 85 covered.

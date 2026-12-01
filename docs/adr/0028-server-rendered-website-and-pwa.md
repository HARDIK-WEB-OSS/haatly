# 0028 Server-rendered website, design system and PWA

- Status: Accepted
- Date: 2026-11-30

## Context

Haatly needs a shopping website of the quality buyers know from large marketplaces, a seller
dashboard and an admin console, all mobile-first, fast on mid-range phones, accessible, and
installable as an Android app (ADR 0029). The API (`/v1`) already enforces every rule: tenancy,
hidden prices, idempotency, limits. A second front end with its own data access would duplicate
those rules and could drift from them.

## Decision

### Architecture

- A `web` module renders HTML on the server with Jinja2. It sits between `main` and `services`
  in the module order and owns only adapters: routes, templates, static files.
- Decided autonomously: **every page reads and writes through the `/v1` API in the same process**
  (an `httpx` ASGI transport to the same app), forwarding the shopper's session cookie, their
  client address (so per-IP limits still apply to the real visitor) and the request id. The web
  layer never opens a database transaction or builds a `TenantContext`. It is a thin
  backend-for-frontend: the leak suite, the price scan and every API test therefore also protect
  the website. The cost is about a millisecond per internal call; pages make one to four.
- Forms post `application/x-www-form-urlencoded`, parsed with the standard library (no
  `python-multipart`), then redirect (post/redirect/get). The origin check that protects the API
  protects form posts too. Writes send an `Idempotency-Key` built from the form's hidden one-time
  key, so a double-submitted form is one action.
- HTMX (vendored, version pinned, served from `/static`) adds partial updates: filters and
  "load more" on listing pages (with the URL kept in sync), wishlist toggles, cart quantities,
  the delivery PIN check. Every interaction also works without JavaScript.
- Image uploads in the seller dashboard post the raw file to the image API from a small script.

### Design system

- Tailwind CSS v4 through its standalone CLI (no Node in the app). The generated stylesheet is
  committed (`web/static/app.css`) so the Docker build and CI do not need the binary;
  `./tasks.ps1 css` rebuilds it, and a test fails if a template uses a class the committed CSS
  lacks the source for (the CLI scans templates).
- Components are Jinja macros (`web/templates/ui.html`): buttons, fields, cards, product card,
  price (or "Members only"), badges, status timeline, pagination, empty states, alerts.
- Accessibility basics: every input has a label, focus is visible, colour contrast meets WCAG
  AA for text, images have alt text, a skip link, landmark elements, and touch targets of at least
  44 px.

### Security headers

- Pages send a strict CSP: scripts and styles from `self` only (Razorpay's checkout script and
  frames are added only on the payment page), `img-src 'self' data:`, `frame-ancestors 'none'`,
  `form-action 'self'`, no inline script. Pages that show personal data or prices are
  `Cache-Control: no-store`.

### PWA

- `/manifest.webmanifest`, icons at 192 and 512 px (and maskable), and `/sw.js` at the root
  scope. The service worker caches only the static assets (CSS, JS, icons) and an offline page,
  and answers navigations network-first with the offline page as the fallback. It never caches
  HTML, API responses, images under `/media`, or anything with personal or price data.

## Consequences

- A page is never more permissive than the API, by construction.
- Tailwind classes must appear literally in templates so the CLI can find them.

## Decided autonomously (2026-12-01)

- List pages page through the API with `Internal.every()` (100 per request, at most 1000)
  instead of asking for more than `MAX_PAGE_SIZE`.
- Return paths: `here(request)` is the page for a GET, and for a POST the same-site Referer or
  `/`; sign-in links and `require()` use it, so signing in never lands on a POST-only URL.
  `safe_next` refuses `//` and `/\` targets.
- API 400 and 422 failures render a "Check what you entered" page, not a 500.
- Security suites: every website form route declares example fields in `WEB_FORMS`; a missing
  entry fails the suite. Successful form controls answer 2xx, or 303 with a flash or to `/pay`.

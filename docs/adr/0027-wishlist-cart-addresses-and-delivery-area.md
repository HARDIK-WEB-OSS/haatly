# 0027 Wishlist, cart, address book and delivery area

- Status: Accepted
- Date: 2026-11-30

## Context

The website needs a wishlist, a cart grouped by store that checks out as one order per store
(ADR 0019), a delivery address book, and a delivery check on the product page ("does this store
deliver to my PIN?"). Orders already snapshot a free-text address and a PIN (owner's ruling 7).

## Decision

### Shopping module

- A new `shopping` module and schema, placed beside discovery and inventory in the dependency
  order. Tables: `wishlist_items` (user, product), `cart_lines` (user, variant, quantity 1–10) and
  `addresses`. Every table is `FORCE ROW LEVEL SECURITY` with one policy: the row's `user_id` is the
  caller (`platform.actor_user_id()`), plus the usual system policy.
- Adding to the wishlist or the cart is one `INSERT … SELECT` from the catalog's storefront
  views under the caller's row-level security, so only a product or variant the caller may read
  can be added, and a cart line also needs a price the caller may read. Anything else answers 404.
- Reading the cart or the wishlist joins the storefront views with `LEFT JOIN`; a line whose
  product became unreadable (archived, made members-only, store suspended) is shown as no longer
  available and is never sent to checkout.
- Limits: 50 cart lines, 200 wishlist items, 10 addresses per user.
- Checkout from the cart is done by the website: it places one order per store through the
  existing checkout service, with an idempotency key derived from the cart contents, and removes
  the lines of each order that was placed.

### Addresses

- An address is a label, a name, a 10-digit Indian mobile number, a free-text address, a city and
  a 6-digit PIN that does not start with 0. At checkout it is formatted into the order's free-text
  address and PIN snapshot. Addresses are personal data (DPDP).

### Account deletion

- Decided autonomously: an `AFTER UPDATE OF deleted_at` trigger on `identity.users` deletes the
  user's wishlist, cart and addresses in the same transaction as the anonymisation (ADR 0023).
  The trigger function runs as the owner and sets the system role for that transaction only.
  Orders keep their snapshot, as ADR 0023 says.

### Delivery area

- `discovery.store_locations.delivery_radius_km` (1–100, default 10) is the store's service area.
  The seller sets it with the store location. A delivery check measures the distance from the
  store's location to the PIN code's centroid; a store without a location answers "unknown".

## Consequences

- A product that leaves the shop stays in carts and wishlists as an unavailable line until the
  buyer removes it.
- The delivery check is a straight-line distance; it is a guide for buyers, not a guarantee.

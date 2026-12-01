# 0026 Shopping catalog: categories, attributes, browse and availability

- Status: Accepted
- Date: 2026-11-30

## Context

The website needs category pages and search results with filters (category, price range, size,
colour, fabric, store), three sorts (relevance, price, newest), keyset pagination and a product
page that shows each variant's size, colour and whether it is in stock. The catalog had a title,
a description, a visibility, and variants with a free-text label and a price. Prices stay hidden
end to end (ADR 0016), and stock counts are the seller's business.

## Decision

### Attributes

- `products.category` is one of a fixed, textile-first taxonomy kept in code and in a `CHECK`
  constraint: sarees, kurtas, suits, lehengas, dupattas, fabrics, men, kids, home, other.
  Existing products become `other`. Changing the taxonomy is a migration.
- `products.fabric` is optional, from a fixed list (cotton, silk, linen, georgette, chiffon,
  crepe, rayon, wool, khadi, polyester, blend, other).
- `variants.size` is optional free text (at most 20 characters, for example `M`, `Free size`,
  `2.5 m`). `variants.colour` is optional, from a fixed palette with a swatch colour for each name.
- Decided autonomously: fixed lists, not seller-defined tags, so filters stay small and
  consistent across stores; free text only for size, where textiles really vary.

### Browse

- `Catalog.browse` reads only the row-level-secured storefront views. It filters by category,
  fabrics, stores, text, and by one variant that matches every variant condition at once (sizes,
  colours, price range), so "red in M under ₹2 000" means one variant that is all three.
- The price range only matches prices the viewer may read: hidden prices are `NULL` in the view,
  so a non-member can never probe a members-only price by filtering (test in the price scan).
- Sorts and their keyset cursors: newest `(created_at, id)` descending; price
  `(no visible price, lowest visible price, id)` ascending, so products without a visible price
  come last; relevance (only with text) `(rank, id)` descending, where rank is
  `ts_rank + word_similarity`, the same formula as product discovery (ADR 0017). Cursors use the
  platform's opaque encoding and are tied to the sort.
- At most 48 products per page; the website shows 24.
- Store-local browsing (stores near the buyer's PIN) is composed by the website from discovery's
  store list and passed as the store filter.

### Availability

- Buyers see `in_stock`, `low` (at most 3 available) or `out_of_stock` per variant, never a
  number. Raw stock rows stay readable only by their store (the existing inventory test proves
  it). `inventory.stock_states(uuid[])` is a `SECURITY DEFINER` function: it first keeps only the
  variants the caller can read under their own row-level security, then switches to the system
  role for that one read of `stock_levels`, returns only the coarse state, and restores the
  caller's role before returning. Variants with no stock level are `out_of_stock`; variants the
  caller cannot read are left out and reported as `out_of_stock`.
- Decided autonomously: a function rather than a broader read policy on `stock_levels`, so no
  caller can ever select an exact count of another store's stock.

## Consequences

- Sellers must re-file old products from `other` into a category.
- The price sort is stable for each viewer, but two viewers may see different orders (a member
  sees members-only prices in order; a non-member sees those products last).

## Decided autonomously (2026-12-01)

`/v1/stock-states` answers only for variants the caller can see; ids that are hidden or do not
exist are left out instead of being reported `out_of_stock`. The product page already treats a
missing state as out of stock. Test: `tests/inventory/integration/test_stock_states.py`.

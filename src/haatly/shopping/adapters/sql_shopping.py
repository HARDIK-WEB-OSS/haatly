from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Row, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from haatly.shopping.adapters.tables import addresses, cart_lines, wishlist_items
from haatly.shopping.domain.model import Address, CartLine, WishItem

type AnyRow = Row[tuple[Any, ...]]

ADD_WISH = text("""
INSERT INTO shopping.wishlist_items (user_id, product_id, store_id, created_at)
SELECT :user_id, shown.product_id, shown.store_id, :now
FROM catalog.storefront_products AS shown
WHERE shown.product_id = :product_id
ON CONFLICT (user_id, product_id) DO NOTHING
RETURNING product_id
""")

WISH_ITEMS = text("""
SELECT w.product_id, w.store_id, w.created_at, p.title, p.visibility, d.name AS store_name,
    (SELECT min(v.price_paise) FROM catalog.storefront_variants AS v
     WHERE v.product_id = w.product_id) AS price_from
FROM shopping.wishlist_items AS w
LEFT JOIN catalog.storefront_products AS p ON p.product_id = w.product_id
LEFT JOIN stores.directory AS d ON d.id = w.store_id
WHERE w.user_id = :user_id
ORDER BY w.created_at DESC, w.product_id
""")

PUT_LINE = text("""
INSERT INTO shopping.cart_lines
    (user_id, variant_id, store_id, product_id, quantity, created_at, updated_at)
SELECT :user_id, shown.variant_id, shown.store_id, shown.product_id, :quantity, :now, :now
FROM catalog.storefront_variants AS shown
JOIN catalog.storefront_products AS product ON product.product_id = shown.product_id
WHERE shown.variant_id = :variant_id AND shown.price_paise IS NOT NULL
ON CONFLICT (user_id, variant_id)
DO UPDATE SET quantity = EXCLUDED.quantity, updated_at = EXCLUDED.updated_at
RETURNING variant_id
""")

CART_LINES = text("""
SELECT c.variant_id, c.product_id, c.store_id, c.quantity, d.name AS store_name, p.title,
    v.label, v.size, v.colour, v.price_paise
FROM shopping.cart_lines AS c
LEFT JOIN catalog.storefront_variants AS v ON v.variant_id = c.variant_id
LEFT JOIN catalog.storefront_products AS p ON p.product_id = c.product_id
LEFT JOIN stores.directory AS d ON d.id = c.store_id
WHERE c.user_id = :user_id
ORDER BY c.store_id, c.created_at, c.variant_id
""")


class SqlWishlistRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def add(self, user_id: UUID, product_id: UUID, now: datetime) -> bool:
        params = {"user_id": user_id, "product_id": product_id, "now": now}
        if (await self.connection.execute(ADD_WISH, params)).first() is not None:
            return True
        return bool(await self.has(user_id, [product_id]))

    async def remove(self, user_id: UUID, product_id: UUID) -> None:
        await self.connection.execute(
            delete(wishlist_items).where(
                wishlist_items.c.user_id == user_id, wishlist_items.c.product_id == product_id
            )
        )

    async def count(self, user_id: UUID) -> int:
        statement = select(func.count()).where(wishlist_items.c.user_id == user_id)
        return int((await self.connection.execute(statement)).scalar_one())

    async def items(self, user_id: UUID) -> Sequence[WishItem]:
        rows = await self.connection.execute(WISH_ITEMS, {"user_id": user_id})
        return [
            WishItem(
                row.product_id,
                row.store_id,
                row.title,
                row.store_name,
                row.price_from,
                row.visibility == "members",
                row.created_at,
            )
            for row in rows
        ]

    async def has(self, user_id: UUID, product_ids: Sequence[UUID]) -> set[UUID]:
        statement = select(wishlist_items.c.product_id).where(
            wishlist_items.c.user_id == user_id,
            wishlist_items.c.product_id.in_(list(product_ids)),
        )
        return {row.product_id for row in await self.connection.execute(statement)}


class SqlCartRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def put(self, user_id: UUID, variant_id: UUID, quantity: int, now: datetime) -> bool:
        params = {"user_id": user_id, "variant_id": variant_id, "quantity": quantity, "now": now}
        return (await self.connection.execute(PUT_LINE, params)).first() is not None

    async def remove(self, user_id: UUID, variant_ids: Sequence[UUID]) -> None:
        await self.connection.execute(
            delete(cart_lines).where(
                cart_lines.c.user_id == user_id, cart_lines.c.variant_id.in_(list(variant_ids))
            )
        )

    async def count(self, user_id: UUID) -> int:
        statement = select(func.coalesce(func.sum(cart_lines.c.quantity), 0)).where(
            cart_lines.c.user_id == user_id
        )
        return int((await self.connection.execute(statement)).scalar_one())

    async def lines(self, user_id: UUID) -> Sequence[CartLine]:
        rows = await self.connection.execute(CART_LINES, {"user_id": user_id})
        return [
            CartLine(
                row.variant_id,
                row.product_id,
                row.store_id,
                row.quantity,
                row.store_name,
                row.title,
                row.label,
                row.size,
                row.colour,
                row.price_paise,
            )
            for row in rows
        ]


ADDRESS_COLUMNS = (
    addresses.c.id,
    addresses.c.user_id,
    addresses.c.label,
    addresses.c.name,
    addresses.c.phone,
    addresses.c.line,
    addresses.c.city,
    addresses.c.pin_code,
    addresses.c.created_at,
)


def address_values(address: Address) -> dict[str, object]:
    return {
        "label": address.label,
        "name": address.name,
        "phone": address.phone,
        "line": address.line,
        "city": address.city,
        "pin_code": address.pin_code,
    }


class SqlAddressRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def add(self, address: Address, now: datetime) -> None:
        await self.connection.execute(
            insert(addresses).values(
                id=address.id,
                user_id=address.user_id,
                created_at=now,
                updated_at=now,
                **address_values(address),
            )
        )

    async def update(self, address: Address, now: datetime) -> bool:
        result = await self.connection.execute(
            update(addresses)
            .where(addresses.c.id == address.id, addresses.c.user_id == address.user_id)
            .values(updated_at=now, **address_values(address))
        )
        return result.rowcount == 1

    async def remove(self, user_id: UUID, address_id: UUID) -> bool:
        result = await self.connection.execute(
            delete(addresses).where(addresses.c.id == address_id, addresses.c.user_id == user_id)
        )
        return result.rowcount == 1

    async def count(self, user_id: UUID) -> int:
        statement = select(func.count()).where(addresses.c.user_id == user_id)
        return int((await self.connection.execute(statement)).scalar_one())

    async def of_user(self, user_id: UUID) -> Sequence[Address]:
        statement = (
            select(*ADDRESS_COLUMNS)
            .where(addresses.c.user_id == user_id)
            .order_by(addresses.c.created_at, addresses.c.id)
        )
        return [Address(*row) for row in await self.connection.execute(statement)]

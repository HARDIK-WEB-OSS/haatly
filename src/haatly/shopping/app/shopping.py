from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, Self
from uuid import UUID

from haatly.platform.kernel import Clock, IdSource, TenantContext, UnitOfWork
from haatly.shopping.domain.model import (
    MAX_ADDRESSES,
    MAX_CART_LINES,
    MAX_LINE_QUANTITY,
    MAX_WISHLIST,
    Address,
    AddressDraft,
    CartLine,
    ShoppingLimitError,
    ShoppingNotFoundError,
    StoreCart,
    WishItem,
    by_store,
)


class WishlistRepository(Protocol):
    async def add(self, user_id: UUID, product_id: UUID, now: datetime) -> bool: ...

    async def remove(self, user_id: UUID, product_id: UUID) -> None: ...

    async def count(self, user_id: UUID) -> int: ...

    async def items(self, user_id: UUID) -> Sequence[WishItem]: ...

    async def has(self, user_id: UUID, product_ids: Sequence[UUID]) -> set[UUID]: ...


class CartRepository(Protocol):
    async def put(self, user_id: UUID, variant_id: UUID, quantity: int, now: datetime) -> bool: ...

    async def remove(self, user_id: UUID, variant_ids: Sequence[UUID]) -> None: ...

    async def count(self, user_id: UUID) -> int: ...

    async def lines(self, user_id: UUID) -> Sequence[CartLine]: ...


class AddressRepository(Protocol):
    async def add(self, address: Address, now: datetime) -> None: ...

    async def update(self, address: Address, now: datetime) -> bool: ...

    async def remove(self, user_id: UUID, address_id: UUID) -> bool: ...

    async def count(self, user_id: UUID) -> int: ...

    async def of_user(self, user_id: UUID) -> Sequence[Address]: ...


class ShoppingUnitOfWork(UnitOfWork, Protocol):
    @property
    def wishlist(self) -> WishlistRepository: ...

    @property
    def cart(self) -> CartRepository: ...

    @property
    def addresses(self) -> AddressRepository: ...

    async def __aenter__(self) -> Self: ...


class ShoppingUnitOfWorkFactory(Protocol):
    def __call__(self, context: TenantContext) -> ShoppingUnitOfWork: ...


def shopper(context: TenantContext) -> UUID:
    if context.user_id is None:
        raise ShoppingNotFoundError
    return context.user_id


@dataclass
class Shopping:
    uow_factory: ShoppingUnitOfWorkFactory
    ids: IdSource
    clock: Clock

    async def wish(self, context: TenantContext, product_id: UUID) -> None:
        user_id = shopper(context)
        async with self.uow_factory(context) as uow:
            if await uow.wishlist.count(user_id) >= MAX_WISHLIST:
                raise ShoppingLimitError("wishlist")
            if not await uow.wishlist.add(user_id, product_id, self.clock.now()):
                raise ShoppingNotFoundError

    async def unwish(self, context: TenantContext, product_id: UUID) -> None:
        user_id = shopper(context)
        async with self.uow_factory(context) as uow:
            await uow.wishlist.remove(user_id, product_id)

    async def wishlist(self, context: TenantContext) -> list[WishItem]:
        user_id = shopper(context)
        async with self.uow_factory(context) as uow:
            return list(await uow.wishlist.items(user_id))

    async def wished(self, context: TenantContext, product_ids: Sequence[UUID]) -> set[UUID]:
        if context.user_id is None or not product_ids:
            return set()
        async with self.uow_factory(context) as uow:
            return await uow.wishlist.has(context.user_id, product_ids)

    async def put_in_cart(self, context: TenantContext, variant_id: UUID, quantity: int) -> None:
        user_id = shopper(context)
        if not 1 <= quantity <= MAX_LINE_QUANTITY:
            raise ShoppingLimitError("quantity")
        async with self.uow_factory(context) as uow:
            existing = {line.variant_id for line in await uow.cart.lines(user_id)}
            if variant_id not in existing and len(existing) >= MAX_CART_LINES:
                raise ShoppingLimitError("cart")
            if not await uow.cart.put(user_id, variant_id, quantity, self.clock.now()):
                raise ShoppingNotFoundError

    async def take_out(self, context: TenantContext, variant_ids: Sequence[UUID]) -> None:
        user_id = shopper(context)
        async with self.uow_factory(context) as uow:
            await uow.cart.remove(user_id, variant_ids)

    async def cart(self, context: TenantContext) -> list[StoreCart]:
        user_id = shopper(context)
        async with self.uow_factory(context) as uow:
            return by_store(list(await uow.cart.lines(user_id)))

    async def cart_size(self, context: TenantContext) -> int:
        if context.user_id is None:
            return 0
        async with self.uow_factory(context) as uow:
            return await uow.cart.count(context.user_id)

    async def add_address(self, context: TenantContext, draft: AddressDraft) -> Address:
        user_id = shopper(context)
        clean = draft.checked()
        address = Address(self.ids.new_id(), user_id, **vars(clean), created_at=self.clock.now())
        async with self.uow_factory(context) as uow:
            if await uow.addresses.count(user_id) >= MAX_ADDRESSES:
                raise ShoppingLimitError("addresses")
            await uow.addresses.add(address, self.clock.now())
        return address

    async def change_address(
        self, context: TenantContext, address_id: UUID, draft: AddressDraft
    ) -> Address:
        user_id = shopper(context)
        clean = draft.checked()
        address = Address(address_id, user_id, **vars(clean), created_at=self.clock.now())
        async with self.uow_factory(context) as uow:
            if not await uow.addresses.update(address, self.clock.now()):
                raise ShoppingNotFoundError
        return address

    async def remove_address(self, context: TenantContext, address_id: UUID) -> None:
        user_id = shopper(context)
        async with self.uow_factory(context) as uow:
            if not await uow.addresses.remove(user_id, address_id):
                raise ShoppingNotFoundError

    async def addresses(self, context: TenantContext) -> list[Address]:
        user_id = shopper(context)
        async with self.uow_factory(context) as uow:
            return list(await uow.addresses.of_user(user_id))

    async def address(self, context: TenantContext, address_id: UUID) -> Address:
        for address in await self.addresses(context):
            if address.id == address_id:
                return address
        raise ShoppingNotFoundError

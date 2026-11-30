from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field

from haatly.platform.public import ApiError, examples
from haatly.shopping.app.shopping import Shopping
from haatly.shopping.domain.model import (
    MAX_LINE_QUANTITY,
    Address,
    AddressDraft,
    InvalidAddressError,
    ShoppingLimitError,
    ShoppingNotFoundError,
    StoreCart,
    WishItem,
)
from haatly.stores.public import UserContextDep

NOT_FOUND = ApiError(status.HTTP_404_NOT_FOUND, "not_found", "not found")


def shopping_of(request: Request) -> Shopping:
    shopping: Shopping = request.app.state.shopping
    return shopping


ShoppingDep = Annotated[Shopping, Depends(shopping_of)]


async def done[T](work: Any) -> T:
    try:
        result: T = await work
    except ShoppingNotFoundError as error:
        raise NOT_FOUND from error
    except ShoppingLimitError as error:
        raise ApiError(
            status.HTTP_409_CONFLICT, "limit_reached", f"{error.what} limit reached"
        ) from error
    except InvalidAddressError as error:
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_address", f"check the {error.field}"
        ) from error
    return result


class WishIn(BaseModel):
    model_config = examples({"product_id": "{product_id}"})
    product_id: UUID


class CartIn(BaseModel):
    model_config = examples({"variant_id": "{variant_id}", "quantity": 1})
    variant_id: UUID
    quantity: int = Field(ge=1, le=MAX_LINE_QUANTITY, strict=True)


class AddressIn(BaseModel):
    model_config = examples(
        {
            "label": "Home",
            "name": "{new_name}",
            "phone": "9876543210",
            "line": "12 MG Road",
            "city": "Bengaluru",
            "pin_code": "{pin_code}",
        }
    )
    label: str = Field(max_length=30)
    name: str = Field(max_length=80)
    phone: str = Field(max_length=20)
    line: str = Field(max_length=300)
    city: str = Field(max_length=80)
    pin_code: str = Field(max_length=6)

    def draft(self) -> AddressDraft:
        return AddressDraft(self.label, self.name, self.phone, self.line, self.city, self.pin_code)


class AddressOut(BaseModel):
    id: UUID
    label: str
    name: str
    phone: str
    line: str
    city: str
    pin_code: str

    @classmethod
    def of(cls, address: Address) -> "AddressOut":
        return cls(
            id=address.id,
            label=address.label,
            name=address.name,
            phone=address.phone,
            line=address.line,
            city=address.city,
            pin_code=address.pin_code,
        )


class WishOut(BaseModel):
    product_id: UUID
    store_id: UUID
    title: str | None
    store_name: str | None
    price_from_paise: int | None
    available: bool

    @classmethod
    def of(cls, item: WishItem) -> "WishOut":
        return cls(
            product_id=item.product_id,
            store_id=item.store_id,
            title=item.title,
            store_name=item.store_name,
            price_from_paise=item.price_from_paise,
            available=item.available,
        )


class CartLineOut(BaseModel):
    variant_id: UUID
    product_id: UUID
    quantity: int
    title: str | None
    label: str | None
    price_paise: int | None
    available: bool


class StoreCartOut(BaseModel):
    store_id: UUID
    store_name: str | None
    total_paise: int
    lines: list[CartLineOut]

    @classmethod
    def of(cls, cart: StoreCart) -> "StoreCartOut":
        lines = [
            CartLineOut(
                variant_id=line.variant_id,
                product_id=line.product_id,
                quantity=line.quantity,
                title=line.title,
                label=line.label,
                price_paise=line.price_paise,
                available=line.available,
            )
            for line in cart.lines
        ]
        return cls(
            store_id=cart.store_id,
            store_name=cart.store_name,
            total_paise=cart.total_paise,
            lines=lines,
        )


router = APIRouter()


@router.get("/me/wishlist")
async def wishlist(context: UserContextDep, shopping: ShoppingDep) -> list[WishOut]:
    items: list[WishItem] = await done(shopping.wishlist(context))
    return [WishOut.of(item) for item in items]


@router.post("/me/wishlist", status_code=status.HTTP_204_NO_CONTENT)
async def wish(body: WishIn, context: UserContextDep, shopping: ShoppingDep) -> None:
    await done(shopping.wish(context, body.product_id))


@router.delete("/me/wishlist/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unwish(product_id: UUID, context: UserContextDep, shopping: ShoppingDep) -> None:
    await done(shopping.unwish(context, product_id))


@router.get("/me/cart")
async def cart(context: UserContextDep, shopping: ShoppingDep) -> list[StoreCartOut]:
    groups: list[StoreCart] = await done(shopping.cart(context))
    return [StoreCartOut.of(group) for group in groups]


@router.put("/me/cart", status_code=status.HTTP_204_NO_CONTENT)
async def put_line(body: CartIn, context: UserContextDep, shopping: ShoppingDep) -> None:
    await done(shopping.put_in_cart(context, body.variant_id, body.quantity))


@router.delete("/me/cart/{variant_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_line(variant_id: UUID, context: UserContextDep, shopping: ShoppingDep) -> None:
    await done(shopping.take_out(context, [variant_id]))


@router.get("/me/addresses")
async def list_addresses(context: UserContextDep, shopping: ShoppingDep) -> list[AddressOut]:
    found: list[Address] = await done(shopping.addresses(context))
    return [AddressOut.of(address) for address in found]


@router.post("/me/addresses", status_code=status.HTTP_201_CREATED)
async def add_address(
    body: AddressIn, context: UserContextDep, shopping: ShoppingDep
) -> AddressOut:
    address: Address = await done(shopping.add_address(context, body.draft()))
    return AddressOut.of(address)


@router.put("/me/addresses/{address_id}")
async def change_address(
    address_id: UUID, body: AddressIn, context: UserContextDep, shopping: ShoppingDep
) -> AddressOut:
    address: Address = await done(shopping.change_address(context, address_id, body.draft()))
    return AddressOut.of(address)


@router.delete("/me/addresses/{address_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_address(address_id: UUID, context: UserContextDep, shopping: ShoppingDep) -> None:
    await done(shopping.remove_address(context, address_id))

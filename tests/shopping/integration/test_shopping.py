from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.catalog.public import ProductStatus, ProductVisibility
from haatly.discovery.public import Point
from haatly.membership.public import MembershipLevel, MembershipStatus
from haatly.platform.public import ActorRole, TenantContext
from haatly.shopping.public import AddressDraft, InvalidAddressError
from haatly.stores.public import PriceVisibility, Store, StoreStatus
from tests.world import Actor, Api, Seeder

pytestmark = pytest.mark.anyio
HOME = {
    "label": "Home",
    "name": "Asha Rao",
    "phone": "+91 98765 43210",
    "line": "12 MG Road",
    "city": "Bengaluru",
    "pin_code": "560001",
}


async def shop(seeder: Seeder, prices: PriceVisibility = PriceVisibility.PUBLIC) -> Store:
    owner = await seeder.user("owner")
    return await seeder.store(owner, StoreStatus.ACTIVE, published=True, prices=prices)


async def put(api: Api, actor: Actor, variant_id: UUID, quantity: int) -> Any:
    body = {"variant_id": str(variant_id), "quantity": quantity}
    return await api.call("PUT", "/v1/me/cart", token=actor.token, json=body)


async def call(api: Api, actor: Actor, method: str, path: str, body: Any = None) -> Any:
    return await api.call(method, path, token=actor.token, json=body)


async def test_a_buyer_keeps_a_wishlist_of_readable_products(api: Api, seeder: Seeder) -> None:
    store = await shop(seeder)
    buyer = await seeder.user("buyer")
    kept = await seeder.product(store, title="Ikat dupatta")
    await seeder.variant(kept, 50_000)
    secret = await seeder.product(store, visibility=ProductVisibility.MEMBERS)
    draft = await seeder.product(store, status=ProductStatus.DRAFT)
    added = await call(api, buyer, "POST", "/v1/me/wishlist", {"product_id": str(kept.id)})
    assert added.status_code == 204
    again = await call(api, buyer, "POST", "/v1/me/wishlist", {"product_id": str(kept.id)})
    assert again.status_code == 204
    for hidden in (secret, draft):
        refused = await call(api, buyer, "POST", "/v1/me/wishlist", {"product_id": str(hidden.id)})
        assert refused.status_code == 404
    listed = (await call(api, buyer, "GET", "/v1/me/wishlist")).json()
    assert [(item["title"], item["price_from_paise"]) for item in listed] == [
        ("Ikat dupatta", 50_000)
    ]
    other = await seeder.user("other")
    assert (await call(api, other, "GET", "/v1/me/wishlist")).json() == []
    removed = await call(api, buyer, "DELETE", f"/v1/me/wishlist/{kept.id}")
    assert removed.status_code == 204
    assert (await call(api, buyer, "GET", "/v1/me/wishlist")).json() == []
    assert (await api.call("GET", "/v1/me/wishlist")).status_code == 401


async def test_the_cart_groups_by_store_and_needs_a_visible_price(api: Api, seeder: Seeder) -> None:
    first, second = await shop(seeder), await shop(seeder, PriceVisibility.MEMBERS)
    buyer = await seeder.user("buyer")
    saree = await seeder.product(first, title="Saree")
    red = await seeder.variant(saree, 120_000)
    blue = await seeder.variant(saree, 130_000)
    hidden_price = await seeder.product(second, title="Shawl")
    shawl = await seeder.variant(hidden_price, 90_000)
    for variant, quantity in ((red, 2), (blue, 1)):
        put = await call(
            api, buyer, "PUT", "/v1/me/cart", {"variant_id": str(variant.id), "quantity": quantity}
        )
        assert put.status_code == 204
    refused = await call(
        api, buyer, "PUT", "/v1/me/cart", {"variant_id": str(shawl.id), "quantity": 1}
    )
    assert refused.status_code == 404
    await seeder.membership(second, buyer, MembershipLevel.CONNECTED, MembershipStatus.ACTIVE)
    joined = await call(
        api, buyer, "PUT", "/v1/me/cart", {"variant_id": str(shawl.id), "quantity": 1}
    )
    assert joined.status_code == 204
    too_many = await call(
        api, buyer, "PUT", "/v1/me/cart", {"variant_id": str(red.id), "quantity": 11}
    )
    assert too_many.status_code == 422
    groups = (await call(api, buyer, "GET", "/v1/me/cart")).json()
    totals = {group["store_name"]: group["total_paise"] for group in groups}
    assert totals == {first.name: 370_000, second.name: 90_000}
    await call(api, buyer, "DELETE", f"/v1/me/cart/{blue.id}")
    groups = (await call(api, buyer, "GET", "/v1/me/cart")).json()
    assert sum(len(group["lines"]) for group in groups) == 2


async def test_unreadable_lines_stay_but_are_unavailable(
    api: Api, seeder: Seeder, app_engine: AsyncEngine
) -> None:
    store = await shop(seeder)
    buyer = await seeder.user("buyer")
    product = await seeder.product(store, title="Dhurrie")
    variant = await seeder.variant(product, 70_000)
    await put(api, buyer, variant.id, 1)
    await call(api, buyer, "POST", "/v1/me/wishlist", {"product_id": str(product.id)})
    async with app_engine.begin() as connection:
        await connection.execute(text("SELECT set_config('app.role', 'system', true)"))
        await connection.execute(
            text("UPDATE catalog.products SET status = 'archived' WHERE id = :id"),
            {"id": product.id},
        )
    line = (await call(api, buyer, "GET", "/v1/me/cart")).json()[0]
    assert (line["total_paise"], line["lines"][0]["available"]) == (0, False)
    assert line["lines"][0]["title"] is None
    wish = (await call(api, buyer, "GET", "/v1/me/wishlist")).json()[0]
    assert (wish["available"], wish["title"]) == (False, None)


async def test_the_address_book_is_private_and_validated(api: Api, seeder: Seeder) -> None:
    buyer, other = await seeder.user("buyer"), await seeder.user("other")
    created = await call(api, buyer, "POST", "/v1/me/addresses", HOME)
    assert created.status_code == 201
    assert created.json()["phone"] == "9876543210"
    address_id = created.json()["id"]
    changed = await call(
        api, buyer, "PUT", f"/v1/me/addresses/{address_id}", HOME | {"label": "Work"}
    )
    assert changed.json()["label"] == "Work"
    assert (await call(api, other, "GET", "/v1/me/addresses")).json() == []
    stolen = await call(api, other, "PUT", f"/v1/me/addresses/{address_id}", HOME)
    assert stolen.status_code == 404
    assert (await call(api, other, "DELETE", f"/v1/me/addresses/{address_id}")).status_code == 404
    for field, bad in (("pin_code", "060001"), ("phone", "12345"), ("name", " ")):
        refused = await call(api, buyer, "POST", "/v1/me/addresses", HOME | {field: bad})
        assert (refused.status_code, refused.json()["error"]["code"]) == (422, "invalid_address")
    for _ in range(9):
        await call(api, buyer, "POST", "/v1/me/addresses", HOME)
    full = await call(api, buyer, "POST", "/v1/me/addresses", HOME)
    assert (full.status_code, full.json()["error"]["code"]) == (409, "limit_reached")
    assert (await call(api, buyer, "DELETE", f"/v1/me/addresses/{address_id}")).status_code == 204


def test_address_snapshot_and_phone_forms() -> None:
    clean = AddressDraft("Home", "Asha", "098765 43210", "1 Road", "Pune", "411001").checked()
    assert clean.phone == "9876543210"
    with pytest.raises(InvalidAddressError):
        AddressDraft("Home", "Asha", "98765", "1 Road", "Pune", "411001").checked()


async def test_deleting_the_account_forgets_shopping_data(
    api: Api, seeder: Seeder, app_engine: AsyncEngine
) -> None:
    store = await shop(seeder)
    buyer = await seeder.user("buyer")
    product = await seeder.product(store)
    variant = await seeder.variant(product, 10_000)
    await put(api, buyer, variant.id, 1)
    await call(api, buyer, "POST", "/v1/me/wishlist", {"product_id": str(product.id)})
    await call(api, buyer, "POST", "/v1/me/addresses", HOME)
    deleted = await api.call(
        "DELETE", "/v1/me", token=buyer.token, json={"password": "correct-horse-battery-staple"}
    )
    assert deleted.status_code == 204, deleted.text
    async with app_engine.begin() as connection:
        await connection.execute(text("SELECT set_config('app.role', 'system', true)"))
        for table in ("cart_lines", "wishlist_items", "addresses"):
            left = await connection.execute(
                text(f"SELECT count(*) FROM shopping.{table} WHERE user_id = :u"),  # noqa: S608
                {"u": buyer.user_id},
            )
            assert left.scalar_one() == 0


async def test_the_delivery_check_uses_the_store_radius(api: Api, seeder: Seeder) -> None:
    store = await shop(seeder)
    near = await seeder.pin("560001", 12.9716, 77.5946)
    far = await seeder.pin("110001", 28.6139, 77.2090)
    await seeder.locate(store, near, Point(12.9716, 77.5946))
    discovery = api.app.state.discovery
    public = TenantContext(ActorRole.PUBLIC)
    assert await discovery.delivers_to(public, store.id, near.pin_code) is True
    assert await discovery.delivers_to(public, store.id, far.pin_code) is False
    assert await discovery.delivers_to(public, store.id, "999999") is None
    owner_store = await shop(seeder)
    assert await discovery.delivers_to(public, owner_store.id, near.pin_code) is None

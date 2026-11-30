from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.catalog.public import ProductVisibility
from haatly.inventory.public import Availability, SqlInventoryUnitOfWorkFactory, StockState
from haatly.membership.public import MembershipLevel, MembershipStatus
from haatly.platform.public import ActorRole, SystemClock, TenantContext
from haatly.stores.public import PriceVisibility, Store, StoreStatus
from tests.world import ANONYMOUS, Actor, Api, Seeder

pytestmark = pytest.mark.anyio


async def open_store(seeder: Seeder, prices: PriceVisibility = PriceVisibility.PUBLIC) -> Store:
    owner = await seeder.user("owner")
    return await seeder.store(owner, StoreStatus.ACTIVE, published=True, prices=prices)


async def browse(api: Api, actor: Actor = ANONYMOUS, **params: Any) -> dict[str, Any]:
    query = "&".join(
        f"{key}={item}"
        for key, value in params.items()
        for item in (value if isinstance(value, list) else [value])
    )
    response = await api.call("GET", f"/v1/browse?{query}", token=actor.token)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def titles(page: dict[str, Any]) -> list[str]:
    return [item["title"] for item in page["items"]]


async def test_a_seller_files_products_with_attributes(api: Api, seeder: Seeder) -> None:
    owner = await seeder.user("owner")
    await seeder.store(owner, StoreStatus.ACTIVE, published=True)
    created = await api.call(
        "POST",
        "/v1/seller/products",
        token=owner.token,
        json={"title": "Chanderi", "description": "Soft", "category": "sarees", "fabric": "silk"},
    )
    assert (created.json()["category"], created.json()["fabric"]) == ("sarees", "silk")
    product_id = created.json()["id"]
    variant = await api.call(
        "POST",
        f"/v1/seller/products/{product_id}/variants",
        token=owner.token,
        json={
            "label": "Free size red",
            "price_paise": 250_000,
            "size": "Free size",
            "colour": "red",
        },
    )
    assert (variant.json()["size"], variant.json()["colour"]) == ("Free size", "red")
    patched = await api.call(
        "PATCH",
        f"/v1/seller/variants/{variant.json()['id']}",
        token=owner.token,
        json={"colour": "maroon"},
    )
    assert patched.json()["colour"] == "maroon"
    moved = await api.call(
        "PATCH",
        f"/v1/seller/products/{product_id}",
        token=owner.token,
        json={"category": "dupattas", "status": "active"},
    )
    assert moved.json()["category"] == "dupattas"
    for body in ({"category": "shoes"}, {"fabric": "denim"}):
        refused = await api.call(
            "PATCH", f"/v1/seller/products/{product_id}", token=owner.token, json=body
        )
        assert refused.status_code == 422
    bad_colour = await api.call(
        "POST",
        f"/v1/seller/products/{product_id}/variants",
        token=owner.token,
        json={"label": "x", "price_paise": 1, "colour": "rainbow"},
    )
    assert bad_colour.status_code == 422


async def test_filters_match_one_variant_with_every_condition(api: Api, seeder: Seeder) -> None:
    store = await open_store(seeder)
    saree = await seeder.product(store, title="Kota saree", category="sarees", fabric="cotton")
    await seeder.variant(saree, 150_000, size="Free size", colour="red")
    kurta = await seeder.product(store, title="Block kurta", category="kurtas", fabric="cotton")
    await seeder.variant(kurta, 90_000, size="M", colour="blue")
    await seeder.variant(kurta, 120_000, size="L", colour="red")
    silk = await seeder.product(store, title="Silk kurta", category="kurtas", fabric="silk")
    await seeder.variant(silk, 300_000, size="M", colour="red")
    only = [str(store.id)]
    assert titles(await browse(api, store=only, category="kurtas")) == ["Silk kurta", "Block kurta"]
    assert titles(await browse(api, store=only, fabric="cotton", sort="price")) == [
        "Block kurta",
        "Kota saree",
    ]
    assert titles(await browse(api, store=only, size="M", colour="red")) == ["Silk kurta"]
    assert titles(await browse(api, store=only, size=["M", "L"], colour="red")) == [
        "Silk kurta",
        "Block kurta",
    ]
    priced = await browse(api, store=only, min_paise=100_000, max_paise=200_000, sort="price")
    assert titles(priced) == ["Block kurta", "Kota saree"]
    assert [item["price_from_paise"] for item in priced["items"]] == [90_000, 150_000]
    found = await browse(api, store=only, q="kurta", sort="relevance")
    assert set(titles(found)) == {"Silk kurta", "Block kurta"}


async def test_pages_follow_the_sort_without_gaps_or_repeats(api: Api, seeder: Seeder) -> None:
    store = await open_store(seeder)
    prices = [500, 100, 300, 300, 200, 400, 100]
    for position, price in enumerate(prices):
        product = await seeder.product(store, title=f"item {position}")
        await seeder.variant(product, price)
    await seeder.product(store, title="no variants")
    for sort in ("newest", "price"):
        seen: list[dict[str, Any]] = []
        after = None
        while True:
            extra: dict[str, Any] = {} if after is None else {"after": after}
            page = await browse(api, store=str(store.id), sort=sort, limit=3, **extra)
            seen += page["items"]
            after = page["next_after"]
            if after is None:
                break
        assert len(seen) == len({item["id"] for item in seen}) == len(prices) + 1
        if sort == "price":
            shown = [item["price_from_paise"] for item in seen]
            assert shown == [*sorted(prices), None]
        else:
            stamps = [item["created_at"] for item in seen]
            assert stamps == sorted(stamps, reverse=True)
    bad = await api.call("GET", f"/v1/browse?store={store.id}&sort=price&after=nonsense")
    assert bad.status_code == 422
    newest = await browse(api, store=str(store.id), limit=1)
    crossed = await api.call(
        "GET", f"/v1/browse?store={store.id}&sort=price&after={newest['next_after']}"
    )
    assert crossed.status_code == 422


async def test_hidden_prices_cannot_be_found_by_filtering(api: Api, seeder: Seeder) -> None:
    store = await open_store(seeder, PriceVisibility.MEMBERS)
    member = await seeder.user("member")
    stranger = await seeder.user("stranger")
    await seeder.membership(store, member, MembershipLevel.CONNECTED, MembershipStatus.ACTIVE)
    shawl = await seeder.product(store, title="Pashmina")
    await seeder.variant(shawl, 777_700)
    secret = await seeder.product(store, title="Secret", visibility=ProductVisibility.MEMBERS)
    await seeder.variant(secret, 888_800)
    only = str(store.id)
    for actor in (ANONYMOUS, stranger):
        everything = await browse(api, actor, store=only, sort="price")
        assert titles(everything) == ["Pashmina"]
        assert everything["items"][0]["price_from_paise"] is None
        for low, high in ((777_700, 777_700), (0, 10_000_000)):
            ranged = await browse(api, actor, store=only, min_paise=low, max_paise=high)
            assert ranged["items"] == []
    ranged = await browse(api, member, store=only, min_paise=777_700, max_paise=777_700)
    assert titles(ranged) == ["Pashmina"]
    assert set(titles(await browse(api, member, store=only))) == {"Pashmina", "Secret"}


async def put_level(engine: AsyncEngine, store_id: UUID, variant_id: UUID, on_hand: int) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("SELECT set_config('app.role', 'system', true)"))
        await connection.execute(
            text(
                "INSERT INTO inventory.stock_levels (variant_id, store_id, on_hand, held, "
                "updated_at) VALUES (:v, :s, :n, 1, :t)"
            ),
            {"v": variant_id, "s": store_id, "n": on_hand, "t": SystemClock().now()},
        )


async def test_buyers_see_a_coarse_stock_state_for_variants_they_can_read(
    seeder: Seeder, app_engine: AsyncEngine
) -> None:
    store = await open_store(seeder)
    member = await seeder.user("member")
    await seeder.membership(store, member, MembershipLevel.CONNECTED, MembershipStatus.ACTIVE)
    open_product = await seeder.product(store)
    plenty = await seeder.variant(open_product, 100)
    few = await seeder.variant(open_product, 100)
    none = await seeder.variant(open_product, 100)
    unknown = await seeder.variant(open_product, 100)
    secret_product = await seeder.product(store, visibility=ProductVisibility.MEMBERS)
    secret = await seeder.variant(secret_product, 100)
    for variant, on_hand in ((plenty, 20), (few, 4), (none, 1), (secret, 20)):
        await put_level(app_engine, store.id, variant.id, on_hand)
    availability = Availability(SqlInventoryUnitOfWorkFactory(app_engine))
    wanted = [plenty.id, few.id, none.id, unknown.id, secret.id]
    assert member.user_id is not None
    buyer = TenantContext(ActorRole.BUYER, member.user_id)
    seen = await availability.states(buyer, wanted)
    assert seen == {
        plenty.id: StockState.IN_STOCK,
        few.id: StockState.LOW,
        none.id: StockState.OUT_OF_STOCK,
        unknown.id: StockState.OUT_OF_STOCK,
        secret.id: StockState.IN_STOCK,
    }
    public = await availability.states(TenantContext(ActorRole.PUBLIC), wanted)
    assert public[secret.id] is StockState.OUT_OF_STOCK
    assert public[plenty.id] is StockState.IN_STOCK
    assert await availability.states(buyer, []) == {}

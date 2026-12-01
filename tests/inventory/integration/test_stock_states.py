from typing import Any

import pytest

from haatly.catalog.public import ProductVisibility
from haatly.membership.public import MembershipLevel, MembershipStatus
from haatly.stores.public import PriceVisibility, StoreStatus
from tests.world import ANONYMOUS, Actor, Api, Seeder

pytestmark = pytest.mark.anyio


async def states(api: Api, actor: Actor, *variant_ids: Any) -> dict[str, str]:
    query = "&".join(f"variant={variant_id}" for variant_id in variant_ids)
    response = await api.call("GET", f"/v1/stock-states?{query}", token=actor.token)
    assert response.status_code == 200, response.text
    found: dict[str, str] = response.json()
    return found


async def test_stock_states_follow_what_the_caller_may_see(api: Api, seeder: Seeder) -> None:
    owner = await seeder.user("owner")
    store = await seeder.store(
        owner, StoreStatus.ACTIVE, published=True, prices=PriceVisibility.MEMBERS
    )
    public = await seeder.product(store, title="Open kurta")
    public_variant = await seeder.variant(public, 120_000)
    hidden = await seeder.product(
        store, title="Members saree", visibility=ProductVisibility.MEMBERS
    )
    hidden_variant = await seeder.variant(hidden, 450_000)
    member = await seeder.user("member")
    await seeder.membership(store, member, MembershipLevel.CONNECTED, MembershipStatus.ACTIVE)
    stranger = await seeder.user("stranger")
    both = (public_variant.id, hidden_variant.id)
    for outsider in (ANONYMOUS, stranger):
        assert set(await states(api, outsider, *both)) == {str(public_variant.id)}
    for insider in (member, owner):
        assert set(await states(api, insider, *both)) == {str(v) for v in both}


async def test_stock_states_hide_a_store_that_is_not_open(api: Api, seeder: Seeder) -> None:
    owner = await seeder.user("owner")
    store = await seeder.store(owner, StoreStatus.PENDING, published=False)
    product = await seeder.product(store, title="Unreleased dupatta")
    variant = await seeder.variant(product, 90_000)
    stranger = await seeder.user("stranger")
    for outsider in (ANONYMOUS, stranger):
        assert await states(api, outsider, variant.id) == {}
    assert set(await states(api, owner, variant.id)) == {str(variant.id)}

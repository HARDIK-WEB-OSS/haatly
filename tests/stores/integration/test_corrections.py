import hashlib
from uuid import uuid4

import pytest

from haatly.platform.public import hash_token
from haatly.stores.public import StoreStatus
from tests.world import Api, Seeder

pytestmark = pytest.mark.anyio


async def test_an_admin_cannot_open_a_store(api: Api, seeder: Seeder) -> None:
    admin = await seeder.user("admin", admin=True)
    response = await api.call(
        "POST", "/v1/stores", token=admin.token, json={"name": "Mine", "slug": "admins-shop"}
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "admins_cannot_open_stores"


async def test_a_seller_with_a_store_still_gets_already_has_store(api: Api, seeder: Seeder) -> None:
    owner = await seeder.user("owner")
    await seeder.store(owner, StoreStatus.ACTIVE, published=True)
    response = await api.call(
        "POST", "/v1/stores", token=owner.token, json={"name": "Second", "slug": "second-shop"}
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "already_has_store"


async def test_approving_twice_is_409_and_a_stranger_membership_is_404(
    api: Api, seeder: Seeder
) -> None:
    owner = await seeder.user("owner")
    store = await seeder.store(owner, StoreStatus.ACTIVE, published=True)
    requester = await seeder.user("requester")
    joined = await api.call("POST", f"/v1/stores/{store.id}/join", token=requester.token)
    assert joined.status_code == 201
    membership_id = joined.json()["id"]
    path = f"/v1/seller/members/{membership_id}/approve"
    assert (await api.call("POST", path, token=owner.token)).status_code == 200
    again = await api.call("POST", path, token=owner.token)
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "already_decided"
    unknown = await api.call("POST", f"/v1/seller/members/{uuid4()}/approve", token=owner.token)
    assert unknown.status_code == 404
    other = await seeder.user("other")
    await seeder.store(other, StoreStatus.ACTIVE, published=True)
    foreign = await api.call("POST", path, token=other.token)
    assert foreign.status_code == 404


async def test_tokens_hash_to_their_sha256_hex() -> None:
    assert hash_token("abc") == hashlib.sha256(b"abc").hexdigest()


async def test_admin_store_list_pages_by_keyset(api: Api, seeder: Seeder) -> None:
    admin = await seeder.user("admin", admin=True)
    created = [
        (await seeder.store(await seeder.user(f"o{i}"), StoreStatus.PENDING, published=False)).id
        for i in range(5)
    ]
    seen: list[str] = []
    url = "/v1/admin/stores?limit=2"
    pages = 0
    while True:
        body = (await api.call("GET", url, token=admin.token)).json()
        seen += [item["id"] for item in body["items"]]
        pages += 1
        if body["next"] is None:
            break
        url = f"/v1/admin/stores?limit=2&after={body['next']}"
    assert seen == [str(store_id) for store_id in created]
    assert pages == 3
    bad = await api.call("GET", "/v1/admin/stores?after=not-a-cursor", token=admin.token)
    assert bad.status_code == 400
    too_big = await api.call("GET", "/v1/admin/stores?limit=101", token=admin.token)
    assert too_big.status_code == 422

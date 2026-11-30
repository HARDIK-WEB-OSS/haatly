from dataclasses import replace
from datetime import datetime, timedelta
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.catalog.public import (
    DELETE_IMAGE_JOB,
    IMAGE_WIDTHS,
    SWEEP_UPLOADS_JOB,
    ProductImages,
    ProductStatus,
    ProductVisibility,
)
from haatly.membership.public import MembershipLevel, MembershipStatus
from haatly.platform.public import Job, MemoryObjectStore, SystemClock
from haatly.stores.public import Store, StoreStatus
from tests.catalog.domain.test_imaging import picture
from tests.world import Actor, Api, Seeder

pytestmark = pytest.mark.anyio
SYSTEM_SQL = "SELECT set_config('app.role', 'system', true)"


class Later:
    def now(self) -> datetime:
        return SystemClock().now() + timedelta(hours=2)


async def shop(seeder: Seeder) -> tuple[Actor, Store]:
    owner = await seeder.user("owner")
    return owner, await seeder.store(owner, StoreStatus.ACTIVE, published=True)


def objects_of(api: Api) -> MemoryObjectStore:
    images: ProductImages = api.app.state.images
    store = images.store
    assert isinstance(store, MemoryObjectStore)
    return store


async def upload(
    api: Api, owner: Actor, product_id: UUID, data: bytes, kind: str = "image/jpeg"
) -> httpx.Response:
    return await api.call(
        "POST",
        f"/v1/seller/products/{product_id}/images",
        token=owner.token,
        headers={"Content-Type": kind},
        content=data,
    )


async def queued(engine: AsyncEngine, kind: str) -> list[Job]:
    async with engine.begin() as connection:
        await connection.execute(text(SYSTEM_SQL))
        rows = await connection.execute(
            text(
                "SELECT id, kind, payload FROM platform.jobs WHERE kind = :k AND status = 'queued'"
            ),
            {"k": kind},
        )
        return [Job(row.id, row.kind, row.payload, 1, 10) for row in rows]


async def test_a_seller_uploads_reorders_and_deletes_images(
    api: Api, seeder: Seeder, app_engine: AsyncEngine
) -> None:
    owner, store = await shop(seeder)
    product = await seeder.product(store)
    first = await upload(api, owner, product.id, picture(1600, 1200, exif=True))
    assert first.status_code == 201, first.text
    second = await upload(api, owner, product.id, picture(800, 800, "PNG"), "image/png")
    body = first.json()
    assert (body["width"], body["height"], body["position"]) == (1200, 1600, 0)
    assert set(body["urls"]) == {str(width) for width in IMAGE_WIDTHS}
    key = body["urls"]["640"].split("/")[2]
    assert len(key) == 32
    assert len(objects_of(api).objects) == 6
    served = await api.call("GET", body["urls"]["640"])
    assert served.status_code == 200
    assert served.headers["content-type"] == "image/webp"
    assert served.headers["cache-control"] == "private, max-age=86400"
    assert served.content.startswith(b"RIFF")
    ids = [second.json()["id"], body["id"]]
    reordered = await api.call(
        "PUT",
        f"/v1/seller/products/{product.id}/images/order",
        token=owner.token,
        json={"image_ids": ids},
    )
    assert [image["id"] for image in reordered.json()] == ids
    bad_order = await api.call(
        "PUT",
        f"/v1/seller/products/{product.id}/images/order",
        token=owner.token,
        json={"image_ids": ids[:1]},
    )
    assert bad_order.status_code == 422
    gone = await api.call("DELETE", f"/v1/seller/images/{body['id']}", token=owner.token)
    assert gone.status_code == 204
    assert (await api.call("GET", body["urls"]["640"])).status_code == 404
    again = await api.call("DELETE", f"/v1/seller/images/{body['id']}", token=owner.token)
    assert again.status_code == 404
    images: ProductImages = api.app.state.images
    for job in await queued(app_engine, DELETE_IMAGE_JOB):
        await images.remove_objects(job)
        await images.remove_objects(job)
    assert len(objects_of(api).objects) == 3
    listed = await api.call("GET", f"/v1/seller/products/{product.id}/images", token=owner.token)
    assert [image["id"] for image in listed.json()] == [second.json()["id"]]


async def test_members_only_and_draft_images_are_hidden(api: Api, seeder: Seeder) -> None:
    owner, store = await shop(seeder)
    secret = await seeder.product(store, visibility=ProductVisibility.MEMBERS)
    draft = await seeder.product(store, status=ProductStatus.DRAFT)
    member = await seeder.user("member")
    stranger = await seeder.user("stranger")
    await seeder.membership(store, member, MembershipLevel.CONNECTED, MembershipStatus.ACTIVE)
    secret_url = (await upload(api, owner, secret.id, picture())).json()["urls"]["320"]
    draft_url = (await upload(api, owner, draft.id, picture())).json()["urls"]["320"]
    assert (await api.call("GET", secret_url)).status_code == 404
    assert (await api.call("GET", secret_url, token=stranger.token)).status_code == 404
    assert (await api.call("GET", secret_url, token=member.token)).status_code == 200
    assert (await api.call("GET", draft_url, token=member.token)).status_code == 404
    assert (await api.call("GET", draft_url, token=owner.token)).status_code == 200
    other_owner, _ = await shop(seeder)
    assert (await api.call("GET", draft_url, token=other_owner.token)).status_code == 404
    for path in (secret_url.replace("/320.", "/321."), "/media/short/320.webp"):
        assert (await api.call("GET", path, token=owner.token)).status_code in {404, 422}


async def test_other_sellers_cannot_touch_images(api: Api, seeder: Seeder) -> None:
    owner, store = await shop(seeder)
    product = await seeder.product(store)
    image = (await upload(api, owner, product.id, picture())).json()
    intruder, _ = await shop(seeder)
    assert (await upload(api, intruder, product.id, picture())).status_code == 404
    variant = await api.call(
        "POST",
        f"/v1/seller/products/{product.id}/variants",
        token=intruder.token,
        json={"label": "Free size", "price_paise": 100},
    )
    assert variant.status_code == 404
    for path in (f"/v1/seller/products/{product.id}", f"/v1/seller/products/{product.id}/images"):
        assert (await api.call("GET", path, token=intruder.token)).status_code == 404
    deleted = await api.call("DELETE", f"/v1/seller/images/{image['id']}", token=intruder.token)
    assert deleted.status_code == 404
    order = await api.call(
        "PUT",
        f"/v1/seller/products/{product.id}/images/order",
        token=intruder.token,
        json={"image_ids": [image["id"]]},
    )
    assert order.status_code == 404
    buyer = await seeder.user("buyer")
    assert (await upload(api, buyer, product.id, picture())).status_code in {403, 404}


@pytest.mark.parametrize(
    ("data", "kind", "code", "status"),
    [
        (b"hello", "image/png", "image_unsupported_type", 422),
        (picture(), "image/gif", "image_unsupported_type", 422),
        (picture(50, 50), "image/jpeg", "image_too_small", 422),
        (b"\xff\xd8\xff" + b"\x00" * (5 * 1024 * 1024), "image/jpeg", "image_too_large", 413),
    ],
)
async def test_bad_uploads_answer_with_a_reason(
    api: Api, seeder: Seeder, data: bytes, kind: str, code: str, status: int
) -> None:
    owner, store = await shop(seeder)
    product = await seeder.product(store)
    answer = await upload(api, owner, product.id, data, kind)
    assert (answer.status_code, answer.json()["error"]["code"]) == (status, code)
    assert objects_of(api).objects == {}


async def test_a_product_holds_at_most_eight_images(api: Api, seeder: Seeder) -> None:
    owner, store = await shop(seeder)
    product = await seeder.product(store)
    small = picture(300, 300)
    for _ in range(8):
        assert (await upload(api, owner, product.id, small)).status_code == 201
    refused = await upload(api, owner, product.id, small)
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "too_many_images")


async def test_a_failed_upload_is_swept_later(
    api: Api, seeder: Seeder, app_engine: AsyncEngine
) -> None:
    owner, store = await shop(seeder)
    product = await seeder.product(store)
    objects_of(api).failing = True
    answer = await upload(api, owner, product.id, picture())
    assert (answer.status_code, answer.json()["error"]["code"]) == (503, "storage_unavailable")
    objects_of(api).failing = False
    images: ProductImages = api.app.state.images
    sweep = Job(UUID(int=7), SWEEP_UPLOADS_JOB, {}, 1, 1)
    await images.sweep_uploads(sweep)
    assert await queued(app_engine, DELETE_IMAGE_JOB) == []
    await replace(images, clock=Later()).sweep_uploads(sweep)
    jobs = await queued(app_engine, DELETE_IMAGE_JOB)
    assert len(jobs) == 1
    await images.remove_objects(jobs[0])
    async with app_engine.begin() as connection:
        await connection.execute(text(SYSTEM_SQL))
        left = await connection.execute(text("SELECT count(*) FROM catalog.product_images"))
        assert left.scalar_one() == 0

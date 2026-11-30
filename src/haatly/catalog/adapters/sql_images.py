from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Row, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from haatly.catalog.adapters.tables import product_images
from haatly.catalog.domain.images import ImageStatus, ProductImage

type AnyRow = Row[tuple[Any, ...]]

IMAGE_COLUMNS = (
    product_images.c.id,
    product_images.c.store_id,
    product_images.c.product_id,
    product_images.c.key,
    product_images.c.status,
    product_images.c.position,
    product_images.c.width,
    product_images.c.height,
    product_images.c.uploaded_by,
    product_images.c.created_at,
)


def image_from_row(row: AnyRow) -> ProductImage:
    return ProductImage(
        row.id,
        row.store_id,
        row.product_id,
        row.key,
        ImageStatus(row.status),
        row.position,
        row.width,
        row.height,
        row.uploaded_by,
        row.created_at,
    )


class SqlImageRepository:
    def __init__(self, connection: AsyncConnection) -> None:
        self.connection = connection

    async def add(self, image: ProductImage) -> None:
        await self.connection.execute(
            insert(product_images).values(
                id=image.id,
                store_id=image.store_id,
                product_id=image.product_id,
                key=image.key,
                status=image.status.value,
                position=image.position,
                width=image.width,
                height=image.height,
                uploaded_by=image.uploaded_by,
                created_at=image.created_at,
                updated_at=image.created_at,
            )
        )

    async def one(self, condition: ColumnElement[bool]) -> ProductImage | None:
        row = (await self.connection.execute(select(*IMAGE_COLUMNS).where(condition))).first()
        return None if row is None else image_from_row(row)

    async def get(self, image_id: UUID) -> ProductImage | None:
        return await self.one(product_images.c.id == image_id)

    async def by_key(self, key: str) -> ProductImage | None:
        return await self.one(product_images.c.key == key)

    async def live_count(self, product_id: UUID) -> int:
        statement = select(func.count()).where(
            product_images.c.product_id == product_id,
            product_images.c.status != ImageStatus.DELETING.value,
        )
        return int((await self.connection.execute(statement)).scalar_one())

    async def for_products(self, product_ids: Sequence[UUID]) -> Sequence[ProductImage]:
        statement = (
            select(*IMAGE_COLUMNS)
            .where(product_images.c.product_id.in_(list(product_ids)))
            .order_by(product_images.c.product_id, product_images.c.position, product_images.c.id)
        )
        return [image_from_row(row) for row in await self.connection.execute(statement)]

    async def set_status(self, image_id: UUID, status: ImageStatus, now: datetime) -> bool:
        statement = (
            update(product_images)
            .where(product_images.c.id == image_id)
            .values(status=status.value, updated_at=now)
        )
        return (await self.connection.execute(statement)).rowcount == 1

    async def set_position(self, image_id: UUID, position: int, now: datetime) -> None:
        await self.connection.execute(
            update(product_images)
            .where(product_images.c.id == image_id)
            .values(position=position, updated_at=now)
        )

    async def remove(self, image_id: UUID) -> None:
        await self.connection.execute(delete(product_images).where(product_images.c.id == image_id))

    async def stale_uploads(self, before: datetime, limit: int) -> Sequence[ProductImage]:
        statement = (
            select(*IMAGE_COLUMNS)
            .where(
                product_images.c.status == ImageStatus.UPLOADING.value,
                product_images.c.created_at < before,
            )
            .order_by(product_images.c.created_at)
            .limit(limit)
        )
        return [image_from_row(row) for row in await self.connection.execute(statement)]

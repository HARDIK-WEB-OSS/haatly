from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from uuid import UUID

from haatly.catalog.app.catalog import CatalogNotFoundError, own_product, require_store
from haatly.catalog.app.ports import CatalogUnitOfWorkFactory, ImageKeys, ImageProcessor
from haatly.catalog.domain.images import (
    IMAGE_MEDIA_TYPE,
    IMAGE_WIDTHS,
    MAX_IMAGES_PER_PRODUCT,
    ImageStatus,
    InvalidImageOrderError,
    PreparedImage,
    ProductImage,
    TooManyImagesError,
    object_key,
    object_keys,
)
from haatly.platform.kernel import (
    SYSTEM,
    ActorRole,
    Clock,
    IdSource,
    Job,
    JobHandler,
    NewJob,
    ObjectNotFoundError,
    ObjectStore,
    PeriodicTask,
    TenantContext,
    enqueue_job,
)

DELETE_IMAGE_JOB = "catalog.delete_image"
SWEEP_UPLOADS_JOB = "catalog.sweep_uploads"
STALE_UPLOAD = timedelta(hours=1)
SWEEP_BATCH = 100


def delete_job(image: ProductImage) -> NewJob:
    payload: dict[str, str | None] = {
        "image_id": str(image.id),
        "store_id": str(image.store_id),
        "user_id": str(image.uploaded_by),
    }
    return NewJob(
        kind=DELETE_IMAGE_JOB, payload=payload, dedupe_key=f"{DELETE_IMAGE_JOB}:{image.id}"
    )


def sweep_task(every: timedelta) -> PeriodicTask:
    return PeriodicTask(name=SWEEP_UPLOADS_JOB, every=every, kind=SWEEP_UPLOADS_JOB)


def seller_of(job: Job) -> TenantContext:
    return TenantContext(
        ActorRole.SELLER, UUID(str(job.payload["user_id"])), UUID(str(job.payload["store_id"]))
    )


def uploader(context: TenantContext) -> UUID:
    if context.user_id is None:
        raise CatalogNotFoundError
    return context.user_id


@dataclass
class ProductImages:
    uow_factory: CatalogUnitOfWorkFactory
    store: ObjectStore
    processor: ImageProcessor
    keys: ImageKeys
    ids: IdSource
    clock: Clock

    async def upload(self, context: TenantContext, product_id: UUID, data: bytes) -> ProductImage:
        require_store(context)
        prepared = await self.processor.prepare(data)
        image = await self.reserve(context, product_id, prepared)
        for width, rendition in prepared.renditions.items():
            await self.store.put(object_key(image.key, width), rendition, IMAGE_MEDIA_TYPE)
        async with self.uow_factory(context) as uow:
            await uow.images.set_status(image.id, ImageStatus.READY, self.clock.now())
        return replace(image, status=ImageStatus.READY)

    async def reserve(
        self, context: TenantContext, product_id: UUID, prepared: PreparedImage
    ) -> ProductImage:
        store_id = require_store(context)
        async with self.uow_factory(context) as uow:
            await own_product(uow, store_id, product_id)
            count = await uow.images.live_count(product_id)
            if count >= MAX_IMAGES_PER_PRODUCT:
                raise TooManyImagesError
            image = ProductImage(
                self.ids.new_id(),
                store_id,
                product_id,
                self.keys.new_key(),
                ImageStatus.UPLOADING,
                count,
                prepared.width,
                prepared.height,
                uploader(context),
                self.clock.now(),
            )
            await uow.images.add(image)
        return image

    async def delete(self, context: TenantContext, image_id: UUID) -> None:
        store_id = require_store(context)
        async with self.uow_factory(context) as uow:
            image = await uow.images.get(image_id)
            if image is None or image.store_id != store_id:
                raise CatalogNotFoundError
            if image.status is ImageStatus.DELETING:
                raise CatalogNotFoundError
            await uow.images.set_status(image_id, ImageStatus.DELETING, self.clock.now())
            await enqueue_job(uow, self.ids, self.clock, delete_job(image))

    async def reorder(
        self, context: TenantContext, product_id: UUID, order: Sequence[UUID]
    ) -> list[ProductImage]:
        store_id = require_store(context)
        async with self.uow_factory(context) as uow:
            await own_product(uow, store_id, product_id)
            ready = [
                image
                for image in await uow.images.for_products([product_id])
                if image.status is ImageStatus.READY
            ]
            if len(order) != len(set(order)) or set(order) != {image.id for image in ready}:
                raise InvalidImageOrderError
            now = self.clock.now()
            for position, image_id in enumerate(order):
                await uow.images.set_position(image_id, position, now)
        return await self.of_products(context, [product_id])

    async def seller_images(self, context: TenantContext, product_id: UUID) -> list[ProductImage]:
        store_id = require_store(context)
        async with self.uow_factory(context) as uow:
            await own_product(uow, store_id, product_id)
            found = await uow.images.for_products([product_id])
        return [image for image in found if image.status is ImageStatus.READY]

    async def of_products(
        self, context: TenantContext, product_ids: Sequence[UUID]
    ) -> list[ProductImage]:
        if not product_ids:
            return []
        async with self.uow_factory(context) as uow:
            found = await uow.images.for_products(product_ids)
        return [image for image in found if image.status is ImageStatus.READY]

    async def open(self, context: TenantContext, key: str, width: int) -> bytes:
        if width not in IMAGE_WIDTHS:
            raise CatalogNotFoundError
        async with self.uow_factory(context) as uow:
            image = await uow.images.by_key(key)
        if image is None or image.status is not ImageStatus.READY:
            raise CatalogNotFoundError
        try:
            return await self.store.get(object_key(key, width))
        except ObjectNotFoundError as error:
            raise CatalogNotFoundError from error

    async def remove_objects(self, job: Job) -> None:
        context = seller_of(job)
        image_id = UUID(str(job.payload["image_id"]))
        async with self.uow_factory(context) as uow:
            image = await uow.images.get(image_id)
        if image is None or image.status is not ImageStatus.DELETING:
            return
        for name in object_keys(image.key):
            await self.store.delete(name)
        async with self.uow_factory(context) as uow:
            await uow.images.remove(image_id)

    async def sweep_uploads(self, job: Job) -> None:
        now = self.clock.now()
        async with self.uow_factory(SYSTEM) as uow:
            for image in await uow.images.stale_uploads(now - STALE_UPLOAD, SWEEP_BATCH):
                await uow.images.set_status(image.id, ImageStatus.DELETING, now)
                await enqueue_job(uow, self.ids, self.clock, delete_job(image))

    def handlers(self) -> dict[str, JobHandler]:
        return {DELETE_IMAGE_JOB: self.remove_objects, SWEEP_UPLOADS_JOB: self.sweep_uploads}

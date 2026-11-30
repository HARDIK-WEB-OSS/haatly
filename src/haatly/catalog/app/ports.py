from collections.abc import Sequence
from datetime import datetime
from typing import Protocol, Self
from uuid import UUID

from haatly.catalog.domain.browse import BrowseItem, BrowseQuery
from haatly.catalog.domain.images import ImageStatus, PreparedImage, ProductImage
from haatly.catalog.domain.model import (
    Product,
    ProductChanges,
    ShopProduct,
    ShopVariant,
    Variant,
    VariantChanges,
)
from haatly.platform.kernel import TenantContext, UnitOfWork


class ProductRepository(Protocol):
    async def add(self, product: Product) -> None: ...

    async def get(self, product_id: UUID) -> Product | None: ...

    async def for_store(self, store_id: UUID) -> Sequence[Product]: ...

    async def update(
        self, product_id: UUID, changes: ProductChanges, now: datetime
    ) -> Product | None: ...


class VariantRepository(Protocol):
    async def add(self, variant: Variant) -> None: ...

    async def get(self, variant_id: UUID) -> Variant | None: ...

    async def for_products(self, product_ids: Sequence[UUID]) -> Sequence[Variant]: ...

    async def update(
        self, variant_id: UUID, changes: VariantChanges, now: datetime
    ) -> Variant | None: ...


class StorefrontReader(Protocol):
    async def products(
        self, store_id: UUID, text: str | None, limit: int
    ) -> Sequence[ShopProduct]: ...

    async def product(self, store_id: UUID, product_id: UUID) -> ShopProduct | None: ...

    async def variants(self, product_id: UUID) -> Sequence[ShopVariant]: ...

    async def browse(self, query: BrowseQuery, limit: int) -> Sequence[BrowseItem]: ...


class ImageRepository(Protocol):
    async def add(self, image: ProductImage) -> None: ...

    async def get(self, image_id: UUID) -> ProductImage | None: ...

    async def by_key(self, key: str) -> ProductImage | None: ...

    async def live_count(self, product_id: UUID) -> int: ...

    async def for_products(self, product_ids: Sequence[UUID]) -> Sequence[ProductImage]: ...

    async def set_status(self, image_id: UUID, status: ImageStatus, now: datetime) -> bool: ...

    async def set_position(self, image_id: UUID, position: int, now: datetime) -> None: ...

    async def remove(self, image_id: UUID) -> None: ...

    async def stale_uploads(self, before: datetime, limit: int) -> Sequence[ProductImage]: ...


class ImageProcessor(Protocol):
    async def prepare(self, data: bytes) -> PreparedImage: ...


class ImageKeys(Protocol):
    def new_key(self) -> str: ...


class CatalogUnitOfWork(UnitOfWork, Protocol):
    @property
    def images(self) -> ImageRepository: ...

    @property
    def products(self) -> ProductRepository: ...

    @property
    def variants(self) -> VariantRepository: ...

    @property
    def storefront(self) -> StorefrontReader: ...

    async def __aenter__(self) -> Self: ...


class CatalogUnitOfWorkFactory(Protocol):
    def __call__(self, context: TenantContext) -> CatalogUnitOfWork: ...

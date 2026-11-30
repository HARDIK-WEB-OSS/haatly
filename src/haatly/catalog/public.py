from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.catalog.adapters.image_routes import media_router
from haatly.catalog.adapters.image_routes import router as images_router
from haatly.catalog.adapters.imaging import (
    PillowImageProcessor,
    SecretImageKeys,
    prepare_image,
)
from haatly.catalog.adapters.routes import catalog_of
from haatly.catalog.adapters.routes import router as catalog_router
from haatly.catalog.adapters.tables import metadata as catalog_metadata
from haatly.catalog.adapters.unit_of_work import SqlCatalogUnitOfWork, SqlCatalogUnitOfWorkFactory
from haatly.catalog.app.catalog import Catalog, CatalogNotFoundError
from haatly.catalog.app.images import (
    DELETE_IMAGE_JOB,
    SWEEP_UPLOADS_JOB,
    ProductImages,
    sweep_task,
)
from haatly.catalog.domain.images import (
    IMAGE_WIDTHS,
    MAX_IMAGE_BYTES,
    ImageStatus,
    InvalidImageError,
    ProductImage,
    image_path,
    object_key,
)
from haatly.catalog.domain.model import (
    CATEGORIES,
    CATEGORY_NAMES,
    COLOUR_SWATCHES,
    COLOURS,
    FABRICS,
    Product,
    ProductStatus,
    ProductVisibility,
    Variant,
    VariantStatus,
)
from haatly.platform.kernel import Clock, IdSource, ObjectStore


def product_images(
    engine: AsyncEngine, store: ObjectStore, ids: IdSource, clock: Clock
) -> ProductImages:
    return ProductImages(
        SqlCatalogUnitOfWorkFactory(engine),
        store,
        PillowImageProcessor(),
        SecretImageKeys(),
        ids,
        clock,
    )


__all__ = [
    "CATEGORIES",
    "CATEGORY_NAMES",
    "COLOURS",
    "COLOUR_SWATCHES",
    "DELETE_IMAGE_JOB",
    "FABRICS",
    "IMAGE_WIDTHS",
    "MAX_IMAGE_BYTES",
    "SWEEP_UPLOADS_JOB",
    "Catalog",
    "CatalogNotFoundError",
    "ImageStatus",
    "InvalidImageError",
    "PillowImageProcessor",
    "Product",
    "ProductImage",
    "ProductImages",
    "ProductStatus",
    "ProductVisibility",
    "SecretImageKeys",
    "SqlCatalogUnitOfWork",
    "SqlCatalogUnitOfWorkFactory",
    "Variant",
    "VariantStatus",
    "catalog_metadata",
    "catalog_of",
    "catalog_router",
    "image_path",
    "images_router",
    "media_router",
    "object_key",
    "prepare_image",
    "product_images",
    "sweep_task",
]

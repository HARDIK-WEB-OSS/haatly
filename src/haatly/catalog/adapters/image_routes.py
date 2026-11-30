from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import text

from haatly.catalog.app.catalog import CatalogNotFoundError
from haatly.catalog.app.images import ProductImages
from haatly.catalog.domain.images import (
    IMAGE_MEDIA_TYPE,
    IMAGE_WIDTHS,
    MAX_IMAGE_BYTES,
    MAX_IMAGES_PER_PRODUCT,
    InvalidImageError,
    InvalidImageOrderError,
    ProductImage,
    TooManyImagesError,
    image_path,
)
from haatly.platform.public import (
    ApiError,
    ObjectStoreError,
    TenantContext,
    examples,
    read_for,
)
from haatly.stores.public import ContextDep, SellerContextDep

UPLOAD_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
NOT_FOUND = ApiError(status.HTTP_404_NOT_FOUND, "not_found", "not found")
STORAGE_DOWN = ApiError(
    status.HTTP_503_SERVICE_UNAVAILABLE, "storage_unavailable", "try the upload again"
)
MEDIA_HEADERS = {
    "Cache-Control": "private, max-age=86400",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
}
KeyPath = Annotated[str, Path(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]


class ImageOut(BaseModel):
    id: UUID
    position: int
    width: int
    height: int
    urls: dict[str, str]

    @classmethod
    def of(cls, image: ProductImage) -> "ImageOut":
        return cls(
            id=image.id,
            position=image.position,
            width=image.width,
            height=image.height,
            urls={str(width): image_path(image.key, width) for width in IMAGE_WIDTHS},
        )


class ImageOrder(BaseModel):
    model_config = examples({"image_ids": ["{image_id}"]})
    image_ids: list[UUID] = Field(max_length=MAX_IMAGES_PER_PRODUCT)


def images_of(request: Request) -> ProductImages:
    images: ProductImages = request.app.state.images
    return images


ImagesDep = Annotated[ProductImages, Depends(images_of)]


async def capped_body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_IMAGE_BYTES:
        raise too_large()
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_IMAGE_BYTES:
            raise too_large()
    return bytes(body)


def too_large() -> ApiError:
    return ApiError(
        status.HTTP_413_CONTENT_TOO_LARGE, "image_too_large", "images may be at most 5 MB"
    )


def invalid(reason: str) -> ApiError:
    return ApiError(status.HTTP_422_UNPROCESSABLE_CONTENT, f"image_{reason}", "not a usable image")


router = APIRouter()
media_router = APIRouter(include_in_schema=False)


@router.post(
    "/seller/products/{product_id}/images",
    status_code=status.HTTP_201_CREATED,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                kind: {"schema": {"type": "string", "format": "binary"}} for kind in UPLOAD_TYPES
            },
        }
    },
)
async def upload_image(
    product_id: UUID, request: Request, context: SellerContextDep, images: ImagesDep
) -> ImageOut:
    kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if kind not in UPLOAD_TYPES:
        raise invalid("unsupported_type")
    data = await capped_body(request)
    try:
        return ImageOut.of(await images.upload(context, product_id, data))
    except InvalidImageError as error:
        raise invalid(error.reason) from error
    except TooManyImagesError as error:
        raise ApiError(
            status.HTTP_409_CONFLICT, "too_many_images", "a product has at most 8 images"
        ) from error
    except CatalogNotFoundError as error:
        raise NOT_FOUND from error
    except ObjectStoreError as error:
        raise STORAGE_DOWN from error


@router.get("/seller/products/{product_id}/images")
async def list_images(
    product_id: UUID, context: SellerContextDep, images: ImagesDep
) -> list[ImageOut]:
    try:
        found = await images.seller_images(context, product_id)
    except CatalogNotFoundError as error:
        raise NOT_FOUND from error
    return [ImageOut.of(image) for image in found]


@router.put("/seller/products/{product_id}/images/order")
async def reorder_images(
    product_id: UUID, body: ImageOrder, context: SellerContextDep, images: ImagesDep
) -> list[ImageOut]:
    try:
        ordered = await images.reorder(context, product_id, body.image_ids)
    except CatalogNotFoundError as error:
        raise NOT_FOUND from error
    except InvalidImageOrderError as error:
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "invalid_order",
            "list every image of the product exactly once",
        ) from error
    return [ImageOut.of(image) for image in ordered]


@router.delete("/seller/images/{image_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_image(image_id: UUID, context: SellerContextDep, images: ImagesDep) -> None:
    try:
        await images.delete(context, image_id)
    except CatalogNotFoundError as error:
        raise NOT_FOUND from error


@media_router.get("/media/{key}/{width}.webp")
async def media(key: KeyPath, width: int, context: ContextDep, images: ImagesDep) -> Response:
    try:
        data = await images.open(context, key, width)
    except CatalogNotFoundError as error:
        raise NOT_FOUND from error
    except ObjectStoreError as error:
        raise STORAGE_DOWN from error
    return Response(data, media_type=IMAGE_MEDIA_TYPE, headers=MEDIA_HEADERS)


COVERS = text("""
SELECT DISTINCT ON (product_id) product_id, key
FROM catalog.product_images
WHERE product_id = ANY(:ids) AND status = 'ready'
ORDER BY product_id, position, id
""")


async def covers_for(
    request: Request, context: TenantContext, product_ids: list[UUID], width: int = 640
) -> dict[UUID, str]:
    if not product_ids:
        return {}
    rows = await read_for(request, context, COVERS, {"ids": product_ids})
    return {row.product_id: image_path(row.key, width) for row in rows}


@router.get("/products/covers")
async def covers(
    request: Request,
    context: ContextDep,
    product: Annotated[list[UUID], Query(max_length=60)],
) -> dict[str, str]:
    found = await covers_for(request, context, product)
    return {str(key): value for key, value in found.items()}


@router.get("/products/{product_id}/images")
async def product_images(
    product_id: UUID, context: ContextDep, images: ImagesDep
) -> list[ImageOut]:
    return [ImageOut.of(image) for image in await images.of_products(context, [product_id])]

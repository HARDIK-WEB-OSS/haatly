from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import text

from haatly.catalog.adapters.image_routes import covers_for
from haatly.catalog.app.catalog import Catalog, CatalogNotFoundError
from haatly.catalog.domain.browse import (
    BrowseCursor,
    BrowseItem,
    BrowsePage,
    BrowseQuery,
    BrowseSort,
    InvalidBrowseCursorError,
)
from haatly.catalog.domain.model import (
    CATEGORIES,
    COLOURS,
    FABRICS,
    MAX_PRICE_PAISE,
    MAX_SIZE_LENGTH,
    InvalidAttributeError,
    InvalidPriceError,
    Product,
    ProductChanges,
    ProductDraft,
    ProductStatus,
    ProductVisibility,
    SellerProduct,
    ShopProduct,
    ShopProductDetail,
    Variant,
    VariantChanges,
    VariantDraft,
    VariantStatus,
)
from haatly.platform.public import ApiError, NonBlank, NulStripped, bounded, examples, read_for
from haatly.stores.public import ContextDep, SellerContextDep

TitleText = Annotated[str, NulStripped, bounded(150), NonBlank]
DescriptionText = Annotated[str, NulStripped, bounded(4000), NonBlank]
LabelText = Annotated[str, NulStripped, bounded(80), NonBlank]
SearchText = Annotated[str, NulStripped, bounded(100), NonBlank]
PricePaise = Annotated[int, Field(gt=0, le=MAX_PRICE_PAISE, strict=True)]
SizeText = Annotated[str, NulStripped, bounded(MAX_SIZE_LENGTH), NonBlank]


def one_of(allowed: tuple[str, ...]) -> Any:
    def check(value: str) -> str:
        if value not in allowed:
            raise ValueError("unknown value")
        return value

    return AfterValidator(check)


Category = Annotated[str, one_of(CATEGORIES), Field(json_schema_extra={"enum": list(CATEGORIES)})]
Fabric = Annotated[str, one_of(FABRICS), Field(json_schema_extra={"enum": list(FABRICS)})]
Colour = Annotated[str, one_of(COLOURS), Field(json_schema_extra={"enum": list(COLOURS)})]
FilterList = Annotated[list[str], Query(max_length=20)]


class NewProduct(BaseModel):
    model_config = examples({"title": "{new_name}", "description": "{new_name}"})
    title: TitleText
    description: DescriptionText
    visibility: ProductVisibility = ProductVisibility.PUBLIC
    category: Category = "other"
    fabric: Fabric | None = None


class ProductPatch(BaseModel):
    model_config = examples({"title": "{new_name}", "status": "active"})
    title: TitleText | None = None
    description: DescriptionText | None = None
    visibility: ProductVisibility | None = None
    status: ProductStatus | None = None
    category: Category | None = None
    fabric: Fabric | None = None


class NewVariant(BaseModel):
    model_config = examples({"label": "{new_name}", "price_paise": 1})
    label: LabelText
    price_paise: PricePaise
    size: SizeText | None = None
    colour: Colour | None = None


class VariantPatch(BaseModel):
    model_config = examples({"price_paise": 1})
    label: LabelText | None = None
    status: VariantStatus | None = None
    price_paise: PricePaise | None = None
    size: SizeText | None = None
    colour: Colour | None = None


class VariantOut(BaseModel):
    id: UUID
    label: str
    status: VariantStatus
    price_paise: int
    size: str | None
    colour: str | None

    @classmethod
    def of(cls, variant: Variant) -> "VariantOut":
        return cls(
            id=variant.id,
            label=variant.label,
            status=variant.status,
            price_paise=variant.price_paise,
            size=variant.size,
            colour=variant.colour,
        )


class SellerProductOut(BaseModel):
    id: UUID
    title: str
    description: str
    visibility: ProductVisibility
    status: ProductStatus
    category: str
    fabric: str | None
    variants: list[VariantOut]

    @classmethod
    def of(cls, item: SellerProduct) -> "SellerProductOut":
        product = item.product
        return cls(
            id=product.id,
            title=product.title,
            description=product.description,
            visibility=product.visibility,
            status=product.status,
            category=product.category,
            fabric=product.fabric,
            variants=[VariantOut.of(variant) for variant in item.variants],
        )


class ShopProductOut(BaseModel):
    id: UUID
    store_id: UUID
    title: str
    description: str
    members_only: bool
    price_from_paise: int | None
    category: str
    fabric: str | None

    @classmethod
    def of(cls, product: ShopProduct) -> "ShopProductOut":
        return cls(
            id=product.id,
            store_id=product.store_id,
            title=product.title,
            description=product.description,
            members_only=product.visibility is ProductVisibility.MEMBERS,
            price_from_paise=product.price_from_paise,
            category=product.category,
            fabric=product.fabric,
        )


class ShopVariantOut(BaseModel):
    id: UUID
    label: str
    price_paise: int | None
    size: str | None
    colour: str | None


class ShopProductDetailOut(ShopProductOut):
    variants: list[ShopVariantOut]

    @classmethod
    def detail(cls, detail: ShopProductDetail) -> "ShopProductDetailOut":
        summary = ShopProductOut.of(detail.product)
        variants = [
            ShopVariantOut(
                id=v.id, label=v.label, price_paise=v.price_paise, size=v.size, colour=v.colour
            )
            for v in detail.variants
        ]
        return cls(**summary.model_dump(), variants=variants)


def catalog_of(request: Request) -> Catalog:
    catalog: Catalog = request.app.state.catalog
    return catalog


CatalogDep = Annotated[Catalog, Depends(catalog_of)]
NOT_FOUND = ApiError(status.HTTP_404_NOT_FOUND, "not_found", "not found")
INVALID_PRICE = ApiError(422, "validation_error", "price is out of range")

router = APIRouter()


@router.post("/seller/products", status_code=status.HTTP_201_CREATED)
async def create_product(
    body: NewProduct, context: SellerContextDep, catalog: CatalogDep
) -> SellerProductOut:
    draft = ProductDraft(body.title, body.description, body.visibility, body.category, body.fabric)
    product: Product = await found(catalog.create_product(context, draft))
    return SellerProductOut.of(SellerProduct(product, ()))


@router.get("/seller/products")
async def seller_products(context: SellerContextDep, catalog: CatalogDep) -> list[SellerProductOut]:
    return [SellerProductOut.of(item) for item in await catalog.seller_products(context)]


async def found[T](work: Any) -> T:
    try:
        result: T = await work
    except CatalogNotFoundError as error:
        raise NOT_FOUND from error
    except InvalidPriceError as error:
        raise INVALID_PRICE from error
    except InvalidAttributeError as error:
        raise ApiError(422, "validation_error", f"unknown {error}") from error
    return result


@router.get("/seller/products/{product_id}")
async def seller_product(
    product_id: UUID, context: SellerContextDep, catalog: CatalogDep
) -> SellerProductOut:
    return SellerProductOut.of(await found(catalog.seller_product(context, product_id)))


@router.patch("/seller/products/{product_id}")
async def update_product(
    product_id: UUID, body: ProductPatch, context: SellerContextDep, catalog: CatalogDep
) -> SellerProductOut:
    changes = ProductChanges(
        body.title, body.description, body.visibility, body.status, body.category, body.fabric
    )
    await found(catalog.update_product(context, product_id, changes))
    return SellerProductOut.of(await found(catalog.seller_product(context, product_id)))


@router.post("/seller/products/{product_id}/variants", status_code=status.HTTP_201_CREATED)
async def add_variant(
    product_id: UUID, body: NewVariant, context: SellerContextDep, catalog: CatalogDep
) -> VariantOut:
    variant: Variant = await found(
        catalog.add_variant(
            context,
            product_id,
            VariantDraft(body.label, body.price_paise, body.size, body.colour),
        )
    )
    return VariantOut.of(variant)


@router.patch("/seller/variants/{variant_id}")
async def update_variant(
    variant_id: UUID, body: VariantPatch, context: SellerContextDep, catalog: CatalogDep
) -> VariantOut:
    changes = VariantChanges(body.label, body.status, body.price_paise, body.size, body.colour)
    variant: Variant = await found(catalog.update_variant(context, variant_id, changes))
    return VariantOut.of(variant)


@router.get("/stores/{store_id}/products")
async def storefront(
    store_id: UUID,
    context: ContextDep,
    catalog: CatalogDep,
    q: Annotated[SearchText | None, Query()] = None,
) -> list[ShopProductOut]:
    return [ShopProductOut.of(item) for item in await catalog.storefront(context, store_id, q)]


@router.get("/stores/{store_id}/products/{product_id}")
async def storefront_product(
    store_id: UUID, product_id: UUID, context: ContextDep, catalog: CatalogDep
) -> ShopProductDetailOut:
    detail: ShopProductDetail = await found(
        catalog.storefront_product(context, store_id, product_id)
    )
    return ShopProductDetailOut.detail(detail)


class BrowseItemOut(BaseModel):
    cover: str | None = None
    id: UUID
    store_id: UUID
    store_name: str
    title: str
    members_only: bool
    category: str
    price_from_paise: int | None
    created_at: datetime

    @classmethod
    def of(cls, item: BrowseItem) -> "BrowseItemOut":
        return cls(
            id=item.product_id,
            store_id=item.store_id,
            store_name=item.store_name,
            title=item.title,
            members_only=item.visibility is ProductVisibility.MEMBERS,
            category=item.category,
            price_from_paise=item.price_from_paise,
            created_at=item.created_at,
        )


class BrowsePageOut(BaseModel):
    items: list[BrowseItemOut]
    next_after: str | None

    @classmethod
    def of(cls, page: BrowsePage) -> "BrowsePageOut":
        return cls(
            items=[BrowseItemOut.of(item) for item in page.items], next_after=page.next_after
        )


class BrowseParams(BaseModel):
    model_config = {"extra": "forbid"}
    q: SearchText | None = None
    category: Category | None = None
    fabric: list[Fabric] = Field(default_factory=list, max_length=20)
    size: list[SizeText] = Field(default_factory=list, max_length=20)
    colour: list[Colour] = Field(default_factory=list, max_length=20)
    store: list[UUID] = Field(default_factory=list, max_length=50)
    min_paise: Annotated[int, Field(ge=0, le=MAX_PRICE_PAISE)] | None = None
    max_paise: Annotated[int, Field(ge=0, le=MAX_PRICE_PAISE)] | None = None
    sort: BrowseSort = BrowseSort.NEWEST
    after: Annotated[str, Field(max_length=300)] | None = None
    limit: Annotated[int, Field(ge=1, le=48)] = 24

    def query(self) -> BrowseQuery:
        try:
            after = None if self.after is None else BrowseCursor.decode(self.after, self.effective)
        except InvalidBrowseCursorError as error:
            raise ApiError(422, "invalid_cursor", "the page cursor is not valid") from error
        return BrowseQuery(
            text=self.q,
            category=self.category,
            fabrics=tuple(self.fabric),
            sizes=tuple(self.size),
            colours=tuple(self.colour),
            min_paise=self.min_paise,
            max_paise=self.max_paise,
            store_ids=tuple(self.store) or None,
            sort=self.sort,
            after=after,
            limit=self.limit,
        )

    @property
    def effective(self) -> BrowseSort:
        return BrowseQuery(text=self.q, sort=self.sort).effective_sort


async def browse_page(catalog: Catalog, context: Any, params: BrowseParams) -> BrowsePage:
    try:
        return await catalog.browse(context, params.query())
    except InvalidBrowseCursorError as error:
        raise ApiError(422, "invalid_cursor", "the page cursor is not valid") from error


@router.get("/browse")
async def browse(
    params: Annotated[BrowseParams, Query()],
    request: Request,
    context: ContextDep,
    catalog: CatalogDep,
) -> BrowsePageOut:
    page = BrowsePageOut.of(await browse_page(catalog, context, params))
    found = await covers_for(request, context, [item.id for item in page.items])
    for item in page.items:
        item.cover = found.get(item.id)
    return page


PRODUCT_STORE = text("SELECT store_id FROM catalog.storefront_products WHERE product_id = :id")


@router.get("/products/{product_id}")
async def product_page(
    product_id: UUID, request: Request, context: ContextDep, catalog: CatalogDep
) -> ShopProductDetailOut:
    rows = await read_for(request, context, PRODUCT_STORE, {"id": product_id})
    if not rows:
        raise NOT_FOUND
    detail: ShopProductDetail = await found(
        catalog.storefront_product(context, rows[0].store_id, product_id)
    )
    return ShopProductDetailOut.detail(detail)

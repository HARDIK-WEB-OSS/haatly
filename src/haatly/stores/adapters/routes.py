from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from haatly.identity.public import (
    Principal,
    accounts_of,
    presented_token,
    set_session_cookie,
)
from haatly.platform.public import (
    ActorRole,
    ApiError,
    NonBlank,
    NulStripped,
    PageAfter,
    PageSize,
    TenantContext,
    bounded,
    page_body,
    read_for,
)
from haatly.stores.app.callers import Callers
from haatly.stores.app.ports import AlreadyOwnsStoreError, SlugTakenError
from haatly.stores.app.stores import (
    AdminCannotOpenStoreError,
    NotAllowedError,
    StoreNotFoundError,
    Stores,
)
from haatly.stores.domain.model import (
    InvalidSlugError,
    PriceVisibility,
    Store,
    StoreChanges,
    StoreStatus,
)

NameText = Annotated[str, NulStripped, bounded(120), NonBlank]
SlugText = Annotated[str, NulStripped, bounded(50), NonBlank]
DescriptionText = Annotated[str, NulStripped, bounded(2000), NonBlank]


class NewStore(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"examples": [{"name": "{new_name}", "slug": "{new_slug}"}]},
    )
    name: NameText
    slug: SlugText


class FeeIn(BaseModel):
    model_config = ConfigDict(
        extra="forbid", json_schema_extra={"examples": [{"platform_fee_bps": 250}]}
    )
    platform_fee_bps: Annotated[int, Field(ge=0, le=10_000, strict=True)]


class FeeOut(BaseModel):
    store_id: UUID
    platform_fee_bps: int


class StorePatch(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"examples": [{"description": "{new_name}", "is_published": True}]},
    )
    name: NameText | None = None
    description: DescriptionText | None = None
    is_published: bool | None = None
    price_visibility: PriceVisibility | None = None


class PublicStoreOut(BaseModel):
    id: UUID
    name: str
    slug: str
    description: str

    @classmethod
    def of(cls, store: Store) -> "PublicStoreOut":
        return cls(id=store.id, name=store.name, slug=store.slug, description=store.description)


class StoreOut(PublicStoreOut):
    owner_user_id: UUID
    status: StoreStatus
    is_published: bool
    price_visibility: PriceVisibility
    platform_fee_bps: int

    @classmethod
    def of(cls, store: Store) -> "StoreOut":
        return cls(
            id=store.id,
            name=store.name,
            slug=store.slug,
            description=store.description,
            owner_user_id=store.owner_user_id,
            status=store.status,
            is_published=store.is_published,
            price_visibility=store.price_visibility,
            platform_fee_bps=store.platform_fee_bps,
        )


def stores_of(request: Request) -> Stores:
    stores: Stores = request.app.state.stores
    return stores


StoresDep = Annotated[Stores, Depends(stores_of)]


def callers_of(request: Request) -> Callers:
    callers: Callers = request.app.state.callers
    return callers


async def current_context(request: Request) -> TenantContext:
    return await callers_of(request).context_for(presented_token(request))


ContextDep = Annotated[TenantContext, Depends(current_context)]


def require_user(context: ContextDep) -> TenantContext:
    if context.user_id is None:
        raise ApiError(status.HTTP_401_UNAUTHORIZED, "not_authenticated", "sign in first")
    return context


def require_seller(context: Annotated[TenantContext, Depends(require_user)]) -> TenantContext:
    if context.role is not ActorRole.SELLER:
        raise ApiError(status.HTTP_404_NOT_FOUND, "not_found", "you have no store")
    return context


def require_admin(context: Annotated[TenantContext, Depends(require_user)]) -> TenantContext:
    if context.role is not ActorRole.ADMIN:
        raise ApiError(status.HTTP_403_FORBIDDEN, "forbidden", "admins only")
    return context


UserContextDep = Annotated[TenantContext, Depends(require_user)]
SellerContextDep = Annotated[TenantContext, Depends(require_seller)]
AdminContextDep = Annotated[TenantContext, Depends(require_admin)]
NOT_FOUND = ApiError(status.HTTP_404_NOT_FOUND, "not_found", "store not found")

router = APIRouter()
fee_router = APIRouter()
SESSION_COOKIE_NAME = "haatly_session"


@router.post("/stores", status_code=status.HTTP_201_CREATED)
async def create_store(
    body: NewStore,
    context: UserContextDep,
    request: Request,
    response: Response,
    stores: StoresDep,
) -> StoreOut:
    if not await request.app.state.recovery.is_verified(context.user_id):
        raise ApiError(403, "email_not_verified", "confirm your email before opening a store")
    try:
        store = await stores.create(context, body.name, body.slug, owner_verified=True)
    except InvalidSlugError as error:
        raise ApiError(422, "validation_error", "slug is not acceptable") from error
    except SlugTakenError as error:
        raise ApiError(409, "slug_taken", "that slug is taken") from error
    except AdminCannotOpenStoreError as error:
        raise ApiError(403, "admins_cannot_open_stores", "admins cannot open stores") from error
    except (AlreadyOwnsStoreError, NotAllowedError) as error:
        raise ApiError(409, "already_has_store", "you already have a store") from error
    principal = Principal(store.owner_user_id, is_admin=False)
    token = await accounts_of(request).rotate(principal, presented_token(request) or "")
    set_session_cookie(response, token)
    return StoreOut.of(store)


@router.get("/stores/{store_id}")
async def public_store(store_id: UUID, context: ContextDep, stores: StoresDep) -> PublicStoreOut:
    try:
        return PublicStoreOut.of(await stores.visible(context, store_id))
    except StoreNotFoundError as error:
        raise NOT_FOUND from error


@router.get("/seller/store")
async def own_store(context: SellerContextDep, stores: StoresDep) -> StoreOut:
    return StoreOut.of(await stores.own(context))


@router.patch("/seller/store")
async def update_own_store(
    body: StorePatch, context: SellerContextDep, stores: StoresDep
) -> StoreOut:
    changes = StoreChanges(body.name, body.description, body.is_published, body.price_visibility)
    try:
        return StoreOut.of(await stores.update_own(context, changes))
    except StoreNotFoundError as error:
        raise NOT_FOUND from error


@router.get("/admin/stores")
async def stores_by_status(
    context: AdminContextDep,
    stores: StoresDep,
    after: PageAfter,
    status: StoreStatus = StoreStatus.PENDING,
    limit: PageSize = 50,
) -> dict[str, Any]:
    return page_body(await stores.by_status(context, status, limit, after), StoreOut.of)


async def moderate(context: TenantContext, stores: Stores, store_id: UUID, action: str) -> StoreOut:
    try:
        return StoreOut.of(await stores.moderate(context, store_id, action))
    except StoreNotFoundError as error:
        raise NOT_FOUND from error


@router.post("/admin/stores/{store_id}/approve")
async def approve_store(store_id: UUID, context: AdminContextDep, stores: StoresDep) -> StoreOut:
    return await moderate(context, stores, store_id, "approve")


@router.post("/admin/stores/{store_id}/suspend")
async def suspend_store(store_id: UUID, context: AdminContextDep, stores: StoresDep) -> StoreOut:
    return await moderate(context, stores, store_id, "suspend")


@router.post("/admin/stores/{store_id}/reinstate")
async def reinstate_store(store_id: UUID, context: AdminContextDep, stores: StoresDep) -> StoreOut:
    return await moderate(context, stores, store_id, "reinstate")


@fee_router.put("/admin/stores/{store_id}/platform-fee")
async def set_platform_fee(
    store_id: UUID, body: FeeIn, context: AdminContextDep, stores: StoresDep
) -> FeeOut:
    try:
        bps = await stores.set_platform_fee(context, store_id, body.platform_fee_bps)
    except StoreNotFoundError as error:
        raise NOT_FOUND from error
    return FeeOut(store_id=store_id, platform_fee_bps=bps)


class DeletionIn(BaseModel):
    model_config = ConfigDict(
        extra="forbid", json_schema_extra={"examples": [{"password": "{password}"}]}
    )
    password: str


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(
    body: DeletionIn, context: UserContextDep, request: Request, response: Response
) -> None:
    if context.role is ActorRole.SELLER:
        raise ApiError(409, "close_store_first", "a store owner cannot delete the account yet")
    try:
        await request.app.state.recovery.delete_account(context.user_id, body.password)
    except PermissionError as error:
        raise ApiError(403, "wrong_password", "the password is not right") from error
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")


STORE_BY_SLUG = text("""
SELECT id, name, slug, description FROM stores.directory WHERE slug = :slug
""")


@router.get("/store-by-slug/{slug}")
async def store_by_slug(
    slug: Annotated[str, Path(max_length=60)], request: Request, context: ContextDep
) -> PublicStoreOut:
    rows = await read_for(request, context, STORE_BY_SLUG, {"slug": slug})
    if not rows:
        raise NOT_FOUND
    row = rows[0]
    return PublicStoreOut(id=row.id, name=row.name, slug=row.slug, description=row.description)

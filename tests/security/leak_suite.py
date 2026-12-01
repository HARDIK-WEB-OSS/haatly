import re
import secrets
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any
from urllib.parse import quote, urlencode
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, iter_route_contexts
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.routing import BaseRoute

from haatly.catalog.public import (
    IMAGE_WIDTHS,
    Product,
    ProductImage,
    ProductStatus,
    ProductVisibility,
    Variant,
    object_key,
)
from haatly.discovery.public import PinCode
from haatly.identity.domain.model import TokenPurpose
from haatly.membership.public import Membership, MembershipLevel, MembershipStatus
from haatly.payments.public import WEBHOOK_PATH, hex_hmac
from haatly.platform.public import IDEMPOTENCY_HEADER, SYSTEM, SystemClock
from haatly.shopping.public import Address
from haatly.stores.public import PriceVisibility, Store, StoreStatus
from tests.catalog.domain.test_imaging import picture
from tests.world import ANONYMOUS, PASSWORD, Actor, Api, IssuedInvite, Seeder, unique

FOREIGN_ACTORS = ("other_seller", "other_member", "plain_buyer", "anonymous")
CONTROL_ACTORS = (
    "victim_owner",
    "victim_member",
    "admin",
    "plain_buyer",
    "other_member",
    "other_seller",
    "anonymous",
)
PRICE_SCAN_ACTORS = ("victim_member", *CONTROL_ACTORS)


@dataclass(frozen=True)
class VictimSetup:
    status: StoreStatus
    published: bool
    prices: PriceVisibility = PriceVisibility.PUBLIC


VICTIM_STATES = {
    "live": VictimSetup(StoreStatus.ACTIVE, True),
    "pending": VictimSetup(StoreStatus.PENDING, False),
    "suspended": VictimSetup(StoreStatus.SUSPENDED, True),
}
PRICE_SCAN_STATES = {
    "live, members-only prices": VictimSetup(StoreStatus.ACTIVE, True, PriceVisibility.MEMBERS),
    "pending, members-only prices": VictimSetup(
        StoreStatus.PENDING, False, PriceVisibility.MEMBERS
    ),
    "suspended, members-only prices": VictimSetup(
        StoreStatus.SUSPENDED, True, PriceVisibility.MEMBERS
    ),
}
VICTIM_PIN = ("560001", 12.9716, 77.5946)
OTHER_PIN = ("560002", 12.9750, 77.6000)
PLACEHOLDER = re.compile(r"^\{(\w+)\}$")
STOCKED_UNITS = 10
WEBHOOK_SECRET = "whsec_test_0123456789"
WEBHOOK_ROUTE = f"POST /v1{WEBHOOK_PATH}"
UPLOAD_BYTES = picture(400, 400, "PNG")
ORDER_ROUTE_MARKERS = ("{order_id}", "/orders", "/checkout", "{return_id}")
STATIC_FILE = "app.js"
UPLOAD_ROUTE = "POST /v1/seller/products/{product_id}/images"
TOKEN_ROUTES = {
    "POST /v1/auth/verify": TokenPurpose.VERIFY,
    "POST /v1/auth/password-reset/confirm": TokenPurpose.RESET,
    "POST /account/verify": TokenPurpose.VERIFY,
    "POST /account/reset": TokenPurpose.RESET,
}
FLASH_COOKIE = "haatly_flash="
WEB_CHECKOUT = "POST /checkout"
IMAGE_MOVE = "POST /seller/products/{product_id}/images/{image_id}/move"
PRODUCT_FORM = {
    "title": "{new_name}",
    "description": "Handwoven cotton",
    "visibility": "public",
    "category": "other",
}
VARIANT_FORM = {"label": "Medium", "price": "499.00", "size": "M", "colour": "red"}
ADDRESS_FORM = {
    "label": "Home",
    "name": "{new_name}",
    "phone": "9876543210",
    "line": "12 MG Road",
    "city": "Bengaluru",
    "pin_code": "{pin_code}",
}
WEB_FORMS: dict[str, dict[str, str]] = {
    "POST /login": {"email": "{email}", "password": "{password}"},
    "POST /logout": {},
    "POST /register": {"email": "{new_email}", "password": "{new_password}", "consent": "on"},
    "POST /forgot": {"email": "{email}"},
    "POST /account/reset": {"new_password": "{new_password}"},
    "POST /account/verify": {},
    "POST /account/verification": {},
    "POST /account/password": {"current_password": "{password}", "new_password": "{new_password}"},
    "POST /account/addresses": ADDRESS_FORM,
    "POST /account/addresses/{address_id}/delete": {},
    "POST /join": {"token": "{invitation_token}"},
    "POST /account/delete": {"password": "{password}"},
    "POST /admin/stores/{store_id}/{action}": {"platform_fee_bps": "150"},
    "POST /pay/simulate/{order_id}": {},
    "POST /admin/jobs/{job_id}/retry": {},
    "POST /sell": {"name": "{new_name}", "slug": "{new_slug}", "form_key": "{form_key}"},
    "POST /seller/store": {
        "name": "{new_name}",
        "description": "Weaves from Chanderi",
        "is_published": "on",
        "price_visibility": "members",
    },
    "POST /seller/store/location": {"pin_code": "{pin_code}", "delivery_radius_km": "10"},
    "POST /seller/products/new": PRODUCT_FORM,
    "POST /seller/products/{product_id}": PRODUCT_FORM,
    "POST /seller/products/{product_id}/variants": VARIANT_FORM,
    "POST /seller/variants/{variant_id}": VARIANT_FORM | {"product_id": "{product_id}"},
    "POST /seller/variants/{variant_id}/stock": {
        "kind": "receipt",
        "quantity": "1",
        "form_key": "{form_key}",
    },
    IMAGE_MOVE: {"direction": "right"},
    "POST /seller/products/{product_id}/images/{image_id}/delete": {},
    "POST /seller/orders/{order_id}/{action}": {"form_key": "{form_key}"},
    "POST /seller/returns/{return_id}/{action}": {"form_key": "{form_key}"},
    "POST /seller/members/{membership_id}/{action}": {},
    "POST /seller/invitations": {"label": "{new_name}", "days": "7"},
    "POST /seller/invitations/{invitation_id}/revoke": {},
    "POST /pin": {"pin_code": "{pin_code}"},
    "POST /s/{slug}/join": {"form_key": "{form_key}"},
    "POST /wishlist/toggle": {"product_id": "{product_id}"},
    "POST /bag/add": {"variant_id": "{variant_id}", "product_id": "{product_id}", "quantity": "1"},
    "POST /bag/update": {"variant_id": "{variant_id}", "quantity": "1"},
    WEB_CHECKOUT: ADDRESS_FORM | {"address_id": "new", "form_key": "{form_key}"},
    "POST /orders/{order_id}/cancel": {"form_key": "{form_key}"},
    "POST /orders/{order_id}/return": {"reason": "Colour differs", "form_key": "{form_key}"},
}
ROUTE_PATH_VALUES: dict[str, dict[str, str]] = {
    "POST /admin/stores/{store_id}/{action}": {"action": "fee"},
    "POST /seller/orders/{order_id}/{action}": {"action": "ship", "order_id": "paid"},
    "POST /seller/returns/{return_id}/{action}": {"action": "approve"},
    "POST /seller/members/{membership_id}/{action}": {"action": "approve"},
    "POST /orders/{order_id}/return": {"order_id": "delivered"},
    "GET /v1/orders/{order_id}/return": {"order_id": "returned"},
}


class Mode(StrEnum):
    PROBE = "probe"
    CONTROL = "control"


class SuiteSetupError(AssertionError):
    pass


PATH_PARAM = re.compile(r"\{(\w+)(?::[^}]*)?\}")


@dataclass(frozen=True)
class RouteCase:
    method: str
    path: str
    route: BaseRoute

    @property
    def name(self) -> str:
        return f"{self.method} {self.path}"

    @property
    def path_params(self) -> list[str]:
        return PATH_PARAM.findall(self.path)


def route_cases(app: FastAPI) -> list[RouteCase]:
    return [
        RouteCase(method, context.path or "", context.original_route)
        for context in iter_route_contexts(app.routes)
        for method in sorted(context.methods or ())
    ]


@dataclass(frozen=True)
class Listing:
    product: Product
    variant: Variant
    image: ProductImage

    @property
    def secrets(self) -> set[str]:
        product, variant = self.product, self.variant
        return {
            str(product.id),
            product.title,
            product.description,
            str(variant.id),
            variant.label,
            str(variant.price_paise),
            str(self.image.id),
            self.image.key,
        }


@dataclass(frozen=True)
class Shop:
    public: Listing
    members_only: Listing
    draft: Listing
    pin: PinCode

    @property
    def prices(self) -> set[str]:
        listings = (self.public, self.members_only, self.draft)
        return {str(item.variant.price_paise) for item in listings}


@dataclass
class Tenant:
    store: Store
    owner: Actor
    member: Actor
    requester: Actor
    member_membership: Membership
    pending_membership: Membership
    invite: IssuedInvite
    shop: Shop
    address: Address


def without_echoes(response: Any) -> str:
    sent = response.request.url
    page = sent.path
    here = f"{page}?{sent.query.decode()}" if sent.query else page
    shown: str = response.text
    for echo in (f"Page%3A%20{quote(page)}", f"next={quote(here, safe='')}"):
        shown = shown.replace(echo, "")
    return shown


def succeeded(response: Any) -> bool:
    if response.is_success:
        return True
    if response.status_code != 303:
        return False
    location = response.headers.get("location", "")
    flashed = any(FLASH_COOKIE in cookie for cookie in response.headers.get_list("set-cookie"))
    return flashed or location.startswith("/pay?order=")


@dataclass
class VictimOrders:
    pending: str
    paid: str
    shipped: str
    delivered: str
    returned: str
    requested_return: str
    approved_return: str
    address: str
    payment_ids: tuple[str, ...]

    def for_path(self, path: str) -> str:
        endings = {
            "/ship": self.paid,
            "/refunds": self.paid,
            "/deliver": self.shipped,
            "/returns": self.delivered,
        }
        return next((value for end, value in endings.items() if path.endswith(end)), self.pending)

    def return_for(self, path: str) -> str:
        return self.approved_return if path.endswith("/receive") else self.requested_return

    @property
    def secrets(self) -> set[str]:
        ids = {self.pending, self.paid, self.shipped, self.delivered, self.returned}
        return ids | {self.requested_return, self.approved_return, self.address, *self.payment_ids}


@dataclass
class World:
    state: str
    victim: Tenant
    foreign: Tenant
    plain_buyer: Actor
    admin: Actor
    orders: VictimOrders | None = None
    dead_job_id: str = field(default_factory=lambda: str(uuid4()))

    @property
    def actors(self) -> dict[str, Actor]:
        return {
            "victim_owner": self.victim.owner,
            "victim_member": self.victim.member,
            "admin": self.admin,
            "plain_buyer": self.plain_buyer,
            "other_member": self.foreign.member,
            "other_seller": self.foreign.owner,
            "anonymous": ANONYMOUS,
        }

    @property
    def path_values(self) -> dict[str, str]:
        shop = self.victim.shop
        return {
            "store_id": str(self.victim.store.id),
            "membership_id": str(self.victim.pending_membership.id),
            "invitation_id": str(self.victim.invite.id),
            "product_id": str(shop.members_only.product.id),
            "variant_id": str(shop.members_only.variant.id),
            "image_id": str(shop.members_only.image.id),
            "address_id": str(self.victim.address.id),
            "slug": self.victim.store.slug,
            "category": "other",
            "key": shop.members_only.image.key,
            "width": "320",
            "pin_code": shop.pin.pin_code,
            "order_id": str(uuid4()) if self.orders is None else self.orders.pending,
            "return_id": str(uuid4()),
            "job_id": self.dead_job_id,
            "name": STATIC_FILE,
            "relative": STATIC_FILE,
            "action": "verify",
        }

    @property
    def query_values(self) -> dict[str, str]:
        return {
            "q": self.victim.shop.members_only.product.title,
            "pin_code": self.victim.shop.pin.pin_code,
            "radius_km": "50",
            "variant": str(self.victim.shop.members_only.variant.id),
            "product": str(self.victim.shop.members_only.product.id),
            "email": str(self.victim.member.email),
        }

    @property
    def price_sentinels(self) -> set[str]:
        return self.victim.shop.prices

    @property
    def secrets(self) -> set[str]:
        victim = self.victim
        people = (victim.owner, victim.member, victim.requester)
        found = {
            str(value)
            for person in people
            for value in (person.user_id, person.email, person.token)
        }
        found |= {
            str(victim.member_membership.id),
            str(victim.pending_membership.id),
            str(victim.invite.id),
            victim.invite.token,
            victim.invite.label,
            str(victim.address.id),
            victim.address.name,
            victim.address.line,
        }
        found |= victim.shop.members_only.secrets | victim.shop.draft.secrets
        if self.orders is not None:
            found |= self.orders.secrets
        if self.state != "live":
            store = victim.store
            found |= {str(store.id), store.name, store.slug, store.description}
            found |= victim.shop.public.secrets
        return found


def sentinel_price() -> int:
    return secrets.randbelow(8_999_999_999) + 1_000_000_000


async def listing(
    seeder: Seeder,
    store: Store,
    owner: Actor,
    visibility: ProductVisibility,
    status: ProductStatus,
) -> Listing:
    product = await seeder.product(
        store, title=unique("secret"), visibility=visibility, status=status
    )
    variant = await seeder.variant(product, sentinel_price())
    return Listing(product, variant, await seeder.image(product, owner))


async def build_shop(
    seeder: Seeder, store: Store, owner: Actor, pin: tuple[str, float, float]
) -> Shop:
    located = await seeder.pin(*pin)
    await seeder.locate(store, located)
    public, members = ProductVisibility.PUBLIC, ProductVisibility.MEMBERS
    active, draft = ProductStatus.ACTIVE, ProductStatus.DRAFT
    return Shop(
        await listing(seeder, store, owner, public, active),
        await listing(seeder, store, owner, members, active),
        await listing(seeder, store, owner, public, draft),
        located,
    )


async def build_tenant(
    seeder: Seeder, setup: VictimSetup, prefix: str, pin: tuple[str, float, float]
) -> Tenant:
    owner = await seeder.user(f"{prefix}-owner")
    member = await seeder.user(f"{prefix}-member")
    requester = await seeder.user(f"{prefix}-requester")
    store = await seeder.store(owner, setup.status, published=setup.published, prices=setup.prices)
    full = await seeder.membership(
        store, member, MembershipLevel.SELLER_ADDED, MembershipStatus.ACTIVE
    )
    pending = await seeder.membership(
        store, requester, MembershipLevel.CONNECTED, MembershipStatus.PENDING
    )
    invite = await seeder.invitation(store, owner)
    shop = await build_shop(seeder, store, owner, pin)
    address = await seeder.address(member)
    await seeder.basket(member, shop.members_only.product, shop.members_only.variant)
    return Tenant(store, owner, member, requester, full, pending, invite, shop, address)


async def build_world(seeder: Seeder, state: str, setup: VictimSetup) -> World:
    victim = await build_tenant(seeder, setup, "victim", VICTIM_PIN)
    other = VictimSetup(StoreStatus.ACTIVE, True)
    foreign = await build_tenant(seeder, other, "other", OTHER_PIN)
    return World(
        state, victim, foreign, await seeder.user("buyer"), await seeder.user("admin", admin=True)
    )


def placeholder_value(name: str, actor: Actor, world: World, mode: Mode) -> Any:
    invite = world.victim.invite if mode is Mode.CONTROL else world.foreign.invite
    values = {
        "email": actor.email or f"{unique('stranger')}@example.test",
        "password": PASSWORD,
        "new_email": f"{unique('newcomer')}@example.test",
        "new_password": unique("fresh-password"),
        "new_name": unique("name"),
        "new_slug": unique("slug"),
        "invitation_token": invite.token,
        "pin_code": world.victim.shop.pin.pin_code,
        "store_id": str(world.victim.store.id),
        "variant_id": str(world.victim.shop.members_only.variant.id),
        "image_id": str(world.victim.shop.members_only.image.id),
        "product_id": str(world.victim.shop.members_only.product.id),
        "form_key": secrets.token_hex(8),
    }
    if name not in values:
        raise SuiteSetupError(f"unknown example placeholder {{{name}}}")
    return values[name]


def resolve(value: Any, actor: Actor, world: World, mode: Mode) -> Any:
    if isinstance(value, dict):
        return {key: resolve(item, actor, world, mode) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve(item, actor, world, mode) for item in value]
    match = PLACEHOLDER.match(value) if isinstance(value, str) else None
    return placeholder_value(match.group(1), actor, world, mode) if match else value


def is_web_form(case: RouteCase) -> bool:
    return case.method == "POST" and not case.path.startswith("/v1")


def form_for(case: RouteCase, actor: Actor, world: World, mode: Mode) -> dict[str, str]:
    if case.name not in WEB_FORMS:
        raise SuiteSetupError(f"{case.name}: add the route's form fields to WEB_FORMS")
    form: dict[str, str] = resolve(WEB_FORMS[case.name], actor, world, mode)
    return form


def body_for(case: RouteCase, actor: Actor, world: World, mode: Mode) -> Any:
    if is_web_form(case):
        return form_for(case, actor, world, mode)
    body_field = case.route.body_field if isinstance(case.route, APIRoute) else None
    if body_field is None:
        return None
    model = body_field.field_info.annotation
    if not (isinstance(model, type) and issubclass(model, BaseModel)):
        raise SuiteSetupError(f"{case.name}: request body is not a pydantic model")
    extra = model.model_config.get("json_schema_extra")
    examples = extra.get("examples") if isinstance(extra, dict) else None
    if not isinstance(examples, list) or not examples:
        raise SuiteSetupError(f"{case.name}: {model.__name__} declares no example body")
    body = resolve(examples[0], actor, world, mode)
    model.model_validate(body)
    return body


def path_for(case: RouteCase, world: World) -> str:
    values = dict(world.path_values)
    if world.orders is not None:
        values["order_id"] = world.orders.for_path(case.path)
        values["return_id"] = world.orders.return_for(case.path)
    for param, wanted in ROUTE_PATH_VALUES.get(case.name, {}).items():
        if param != "order_id":
            values[param] = wanted
        elif world.orders is not None:
            values[param] = getattr(world.orders, wanted)
    path = case.path
    for param in case.path_params:
        if param not in values:
            raise SuiteSetupError(f"{case.name}: no victim value for path parameter {param}")
        path = PATH_PARAM.sub(lambda found: values[found.group(1)], path, count=1)
    return path


def query_params_of(case: RouteCase) -> list[tuple[str, bool]]:
    if not isinstance(case.route, APIRoute):
        return []
    found: dict[str, bool] = {}
    pending = [case.route.dependant]
    while pending:
        current: Dependant = pending.pop()
        for param in current.query_params:
            model = param.field_info.annotation
            if isinstance(model, type) and issubclass(model, BaseModel):
                for name, info in model.model_fields.items():
                    found[name] = found.get(name, False) or info.is_required()
                continue
            found[param.name] = found.get(param.name, False) or param.field_info.is_required()
        pending.extend(current.dependencies)
    return sorted(found.items())


def query_for(case: RouteCase, world: World) -> dict[str, str]:
    values = world.query_values
    query = {}
    for name, required in query_params_of(case):
        if name in values:
            query[name] = values[name]
        elif required:
            raise SuiteSetupError(f"{case.name}: no victim value for query parameter {name}")
    return query


TENANT_QUERIES = {
    "store": "SELECT * FROM stores.stores WHERE id = :store",
    "memberships": "SELECT * FROM membership.memberships WHERE store_id = :store",
    "invitations": "SELECT * FROM membership.invitations WHERE store_id = :store",
    "products": "SELECT * FROM catalog.products WHERE store_id = :store",
    "variants": "SELECT * FROM catalog.variants WHERE store_id = :store",
    "variant_prices": "SELECT * FROM catalog.variant_prices WHERE store_id = :store",
    "product_images": "SELECT * FROM catalog.product_images WHERE store_id = :store",
    "store_locations": "SELECT * FROM discovery.store_locations WHERE store_id = :store",
    "orders": "SELECT * FROM ordering.orders WHERE store_id = :store",
    "order_lines": "SELECT * FROM ordering.order_lines WHERE store_id = :store",
    "order_events": "SELECT * FROM ordering.order_events WHERE store_id = :store",
    "payments": "SELECT * FROM payments.payments WHERE store_id = :store",
    "refunds": "SELECT * FROM payments.refunds WHERE store_id = :store",
    "returns": "SELECT * FROM payments.returns WHERE store_id = :store",
    "stock_movements": "SELECT * FROM inventory.movements WHERE store_id = :store",
    "stock_levels": "SELECT * FROM inventory.stock_levels WHERE store_id = :store",
    "users": "SELECT * FROM identity.users WHERE id = ANY(:people)",
    "addresses": "SELECT * FROM shopping.addresses WHERE user_id = ANY(:people)",
    "cart_lines": "SELECT * FROM shopping.cart_lines WHERE user_id = ANY(:people)",
    "wishlist": "SELECT * FROM shopping.wishlist_items WHERE user_id = ANY(:people)",
    "sessions": "SELECT * FROM identity.sessions WHERE user_id = ANY(:people)",
}


@dataclass(frozen=True)
class Snapshot:
    rows: Mapping[str, Mapping[object, tuple[Any, ...]]]


async def snapshot(engine: AsyncEngine, world: World) -> Snapshot:
    victim = world.victim
    params = {
        "store": victim.store.id,
        "people": [victim.owner.user_id, victim.member.user_id, victim.requester.user_id],
    }
    rows: dict[str, dict[object, tuple[Any, ...]]] = {}
    async with engine.begin() as connection:
        await connection.execute(text("SELECT set_config('app.role', 'system', true)"))
        for name, sql in TENANT_QUERIES.items():
            result = await connection.execute(text(sql), params)
            rows[name] = {row[0]: tuple(row) for row in result}
    return Snapshot(rows)


def own_new_rows_only(actor: Actor, before: Snapshot, after: Snapshot) -> list[str]:
    problems = []
    for table, rows in after.rows.items():
        for key, row in rows.items():
            if key in before.rows[table]:
                continue
            owned = table == "memberships" and actor.user_id is not None and actor.user_id in row
            if not owned:
                problems.append(f"new {table} row {key}")
    return problems


def changes(actor: Actor, before: Snapshot, after: Snapshot) -> list[str]:
    problems = own_new_rows_only(actor, before, after)
    for table, rows in before.rows.items():
        for key, row in rows.items():
            if after.rows[table].get(key) != row:
                problems.append(f"changed {table} row {key}")
    return problems


@dataclass
class SuiteResult:
    cases: list[RouteCase]
    states: int
    probes: int = 0
    leaks: list[str] = field(default_factory=list)
    uncovered: list[str] = field(default_factory=list)
    insider_saw_secret: bool = False

    def summary(self) -> str:
        return (
            f"{len(self.cases)} routes x {len(FOREIGN_ACTORS)} foreign actors x "
            f"{self.states} victim store states = {self.probes} cases, "
            f"{len(self.leaks)} leaks"
        )


def all_secrets(world: World) -> set[str]:
    return world.secrets


def price_sentinels(world: World) -> set[str]:
    return world.price_sentinels


@dataclass
class LeakSuite:
    api: Api
    seeder: Seeder
    engine: AsyncEngine
    states: Mapping[str, VictimSetup] = field(default_factory=lambda: VICTIM_STATES)
    secrets_of: Callable[[World], set[str]] = all_secrets
    control_actors: tuple[str, ...] = CONTROL_ACTORS

    async def email_token(self, actor: Actor, purpose: TokenPurpose) -> str:
        recovery = self.api.app.state.recovery
        assert actor.user_id is not None
        async with recovery.uow_factory(SYSTEM) as uow:
            return str(await recovery.issue(uow, actor.user_id, purpose, SystemClock().now()))

    async def send(self, case: RouteCase, actor: Actor, world: World, mode: Mode) -> Any:
        if case.name == WEBHOOK_ROUTE:
            return await self.webhook(mode)
        body = body_for(case, actor, world, mode)
        purpose = TOKEN_ROUTES.get(case.name)
        if purpose is not None and mode is Mode.CONTROL and actor.user_id is not None:
            body["token"] = await self.email_token(actor, purpose)
        path = path_for(case, world)
        query = query_for(case, world)
        url = f"{path}?{urlencode(query)}" if query else path
        headers = None if case.method == "GET" else {IDEMPOTENCY_HEADER: secrets.token_hex(8)}
        if case.name == UPLOAD_ROUTE:
            upload = {"Content-Type": "image/png"} | (headers or {})
            return await self.api.call(
                case.method, url, token=actor.token, headers=upload, content=UPLOAD_BYTES
            )
        if is_web_form(case):
            form = {"Content-Type": "application/x-www-form-urlencoded"} | (headers or {})
            content = urlencode(body).encode("utf-8")
            return await self.api.call(
                case.method, url, token=actor.token, headers=form, content=content
            )
        return await self.api.call(case.method, url, token=actor.token, json=body, headers=headers)

    async def probe(self, case: RouteCase, name: str, world: World) -> list[str]:
        actor = world.actors[name]
        before = await snapshot(self.engine, world)
        response = await self.send(case, actor, world, Mode.PROBE)
        after = await snapshot(self.engine, world)
        where = f"{case.name} as {name} on {world.state} store"
        shown = without_echoes(response)
        found = [
            f"{where}: exposes {secret!r}" for secret in self.secrets_of(world) if secret in shown
        ]
        found += [f"{where}: {problem}" for problem in changes(actor, before, after)]
        if response.status_code >= 500:
            found.append(f"{where}: server error {response.status_code}")
        return found

    async def control(self, case: RouteCase, world: World, result: SuiteResult) -> bool:
        for name in self.control_actors:
            response = await self.send(case, world.actors[name], world, Mode.CONTROL)
            if name.startswith("victim") and any(
                secret in response.text for secret in self.secrets_of(world)
            ):
                result.insider_saw_secret = True
            if succeeded(response):
                return True
        return False

    async def stock(self, world: World) -> None:
        variant_id = world.victim.shop.members_only.variant.id
        response = await self.api.call(
            "POST",
            f"/v1/seller/variants/{variant_id}/stock/receipts",
            token=world.victim.owner.token,
            json={"quantity": STOCKED_UNITS},
            headers={IDEMPOTENCY_HEADER: secrets.token_hex(8)},
        )
        if not response.is_success:
            raise SuiteSetupError(f"could not stock the victim: {response.status_code}")

    async def webhook(self, mode: Mode) -> Any:
        body = b'{"event": "payment.authorized", "payload": {}}'
        headers = {"Content-Type": "application/json", "x-razorpay-event-id": unique("evt")}
        if mode is Mode.CONTROL:
            headers["X-Razorpay-Signature"] = hex_hmac(WEBHOOK_SECRET, body)
        return await self.api.client.post(f"/v1{WEBHOOK_PATH}", content=body, headers=headers)

    async def checkout(self, world: World, address: str) -> dict[str, Any] | None:
        body = {
            "store_id": str(world.victim.store.id),
            "lines": [
                {"variant_id": str(world.victim.shop.members_only.variant.id), "quantity": 1}
            ],
            "delivery_address": address,
            "delivery_pin": "560001",
        }
        response = await self.api.call(
            "POST",
            "/v1/checkout",
            token=world.victim.member.token,
            json=body,
            headers={IDEMPOTENCY_HEADER: secrets.token_hex(8)},
        )
        placed: dict[str, Any] = response.json()
        return placed if response.status_code == 201 else None

    async def capture(self, order: dict[str, Any]) -> None:
        captures = self.api.app.state.commerce.captures
        provider_order_id = order["payment"]["provider_order_id"]
        pay_id = f"pay_{secrets.token_hex(7)}"
        await captures.record(provider_order_id, pay_id, order["order"]["total_paise"])

    async def as_owner(self, world: World, path: str) -> dict[str, Any]:
        response = await self.api.call("POST", path, token=world.victim.owner.token)
        if not response.is_success:
            raise SuiteSetupError(f"victim setup failed at {path}: {response.status_code}")
        body: dict[str, Any] = response.json()
        return body

    async def returned(self, world: World, order_id: str) -> str:
        response = await self.api.call(
            "POST",
            f"/v1/orders/{order_id}/returns",
            token=world.victim.member.token,
            json={"reason": unique("reason")},
        )
        if response.status_code != 201:
            raise SuiteSetupError(f"could not ask for a return: {response.status_code}")
        return str(response.json()["id"])

    async def place_orders(self, world: World) -> None:
        address = unique("victim address")
        orders = []
        for position in range(6):
            order = await self.checkout(world, address)
            if order is None:
                return
            if position > 0:
                await self.capture(order)
            orders.append(order)
        ids = [str(order["order"]["id"]) for order in orders]
        for order_id in ids[2:]:
            await self.as_owner(world, f"/v1/seller/orders/{order_id}/ship")
        for order_id in ids[3:]:
            await self.as_owner(world, f"/v1/seller/orders/{order_id}/deliver")
        requested = await self.returned(world, ids[4])
        approved = await self.returned(world, ids[5])
        await self.as_owner(world, f"/v1/seller/returns/{approved}/approve")
        world.orders = VictimOrders(
            ids[0],
            ids[1],
            ids[2],
            ids[3],
            ids[4],
            requested,
            approved,
            address,
            tuple(str(order["payment"]["id"]) for order in orders),
        )

    async def bury_a_job(self, world: World) -> None:
        now = SystemClock().now()
        async with self.engine.begin() as connection:
            await connection.execute(text("SELECT set_config('app.role', 'system', true)"))
            await connection.execute(
                text(
                    "INSERT INTO platform.jobs (id, kind, payload, status, attempts, "
                    "max_attempts, run_after, last_error, created_at, updated_at) VALUES "
                    "(:id, 'leak.suite', '{}', 'dead', 3, 3, :now, 'planted', :now, :now)"
                ),
                {"id": UUID(world.dead_job_id), "now": now},
            )

    async def store_images(self, world: World) -> None:
        store = self.api.app.state.images.store
        for tenant in (world.victim, world.foreign):
            shop = tenant.shop
            for item in (shop.public, shop.members_only, shop.draft):
                for width in IMAGE_WIDTHS:
                    name = object_key(item.image.key, width)
                    await store.put(name, UPLOAD_BYTES, "image/webp")

    async def fill_cart(self, world: World) -> None:
        await self.api.call(
            "PUT",
            "/v1/me/cart",
            token=world.victim.member.token,
            json={"variant_id": str(world.victim.shop.members_only.variant.id), "quantity": 1},
        )

    async def second_image(self, world: World) -> None:
        product_id = world.victim.shop.members_only.product.id
        await self.api.call(
            "POST",
            f"/v1/seller/products/{product_id}/images",
            token=world.victim.owner.token,
            headers={"Content-Type": "image/png", IDEMPOTENCY_HEADER: secrets.token_hex(8)},
            content=UPLOAD_BYTES,
        )

    async def fresh_rate_limits(self) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(text("SELECT set_config('app.role', 'system', true)"))
            await connection.execute(text("DELETE FROM platform.rate_limit_counters"))

    async def prepare(self, case: RouteCase, world: World) -> None:
        await self.fresh_rate_limits()
        await self.stock(world)
        await self.store_images(world)
        if case.name == WEB_CHECKOUT:
            await self.fill_cart(world)
        elif any(marker in case.path for marker in ORDER_ROUTE_MARKERS):
            await self.place_orders(world)
        if case.name == IMAGE_MOVE:
            await self.second_image(world)
        if "{job_id}" in case.path:
            await self.bury_a_job(world)

    async def run(self, cases: Iterable[RouteCase]) -> SuiteResult:
        result = SuiteResult(list(cases), len(self.states))
        for case in result.cases:
            covered = False
            for state, setup in self.states.items():
                world = await build_world(self.seeder, state, setup)
                await self.prepare(case, world)
                for name in FOREIGN_ACTORS:
                    result.leaks += await self.probe(case, name, world)
                    result.probes += 1
                covered = await self.control(case, world, result) or covered
            if not covered:
                result.uncovered.append(case.name)
        return result

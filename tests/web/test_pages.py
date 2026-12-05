import re
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest

from haatly.catalog.public import ProductVisibility
from haatly.identity.public import PRIVACY_VERSION
from haatly.membership.public import MembershipLevel, MembershipStatus
from haatly.stores.public import PriceVisibility, Store, StoreStatus
from tests.world import ANONYMOUS, PASSWORD, Actor, Api, Seeder

pytestmark = pytest.mark.anyio
FORM = {"Content-Type": "application/x-www-form-urlencoded"}


async def page(api: Api, path: str, actor: Actor = ANONYMOUS) -> httpx.Response:
    return await api.call("GET", path, token=actor.token)


async def post(api: Api, path: str, actor: Actor, **fields: Any) -> httpx.Response:
    body = urlencode(fields, doseq=True).encode("utf-8")
    return await api.call("POST", path, token=actor.token, headers=FORM, content=body)


async def open_shop(seeder: Seeder, prices: PriceVisibility = PriceVisibility.PUBLIC) -> Store:
    return (await shop_with_owner(seeder, prices))[1]


async def shop_with_owner(
    seeder: Seeder, prices: PriceVisibility = PriceVisibility.PUBLIC
) -> tuple[Actor, Store]:
    owner = await seeder.user("owner")
    return owner, await seeder.store(owner, StoreStatus.ACTIVE, published=True, prices=prices)


def assert_page(response: httpx.Response) -> None:
    assert response.status_code == 200, response.text[:500]
    policy = response.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in policy
    assert "'unsafe-inline'" not in policy
    assert response.headers["cache-control"] == "no-store"
    assert '<html lang="en">' in response.text


async def test_public_pages_render(api: Api, seeder: Seeder) -> None:
    store = await open_shop(seeder)
    product = await seeder.product(store, title="Banarasi silk", category="sarees")
    await seeder.variant(product, 1_250_000, size="Free size", colour="red")
    paths = (
        "/",
        "/c/sarees",
        "/search?q=banarasi",
        "/search?colour=red&size=Free+size&sort=price&min=1000&max=20000",
        f"/p/{product.id}",
        f"/s/{store.slug}",
        "/login",
        "/register",
        "/forgot",
        "/privacy",
        "/terms",
        "/account/verify?token=x",
        "/account/reset?token=x",
        "/join?token=x",
    )
    for path in paths:
        assert_page(await page(api, path))
    listing = (await page(api, "/c/sarees")).text
    assert "Banarasi silk" in listing
    assert "₹12,500" in listing
    assert PRIVACY_VERSION in (await page(api, "/privacy")).text
    assert (await page(api, "/c/shoes")).status_code == 404
    assert (await page(api, "/p/00000000-0000-0000-0000-000000000000")).status_code == 404


async def test_htmx_fragments_and_load_more(api: Api, seeder: Seeder) -> None:
    store = await open_shop(seeder)
    for position in range(30):
        product = await seeder.product(store, title=f"Kurta {position:02d}", category="kurtas")
        await seeder.variant(product, 50_000 + position)
    first = await page(api, "/c/kurtas")
    assert first.text.count('<article class="group relative">') == 24
    more = re.search(r'hx-get="(/c/kurtas\?after=[^"]+)"', first.text)
    assert more is not None
    second = await api.call(
        "GET", more.group(1).replace("&amp;", "&"), headers={"HX-Request": "true"}
    )
    assert second.text.count('<article class="group relative">') == 6
    assert "<html" not in second.text
    filtered = await api.call("GET", "/c/kurtas?sort=price", headers={"HX-Request": "true"})
    assert filtered.text.startswith('\n<section id="results"') or 'id="results"' in filtered.text


async def test_members_only_prices_never_reach_the_page(api: Api, seeder: Seeder) -> None:
    store = await open_shop(seeder, PriceVisibility.MEMBERS)
    open_product = await seeder.product(store, title="Chikankari kurta")
    await seeder.variant(open_product, 987_654)
    secret = await seeder.product(
        store, title="Secret lehenga", visibility=ProductVisibility.MEMBERS
    )
    await seeder.variant(secret, 876_543)
    stranger = await seeder.user("stranger")
    member = await seeder.user("member")
    await seeder.membership(store, member, MembershipLevel.CONNECTED, MembershipStatus.ACTIVE)
    for actor in (ANONYMOUS, stranger):
        for path in (f"/s/{store.slug}", f"/p/{open_product.id}", "/search?q=kurta", "/"):
            text = (await page(api, path, actor)).text
            assert "9,876" not in text
            assert "987654" not in text
            assert "Secret lehenga" not in text
        assert "Members only" in (await page(api, f"/p/{open_product.id}", actor)).text
        assert (await page(api, f"/p/{secret.id}", actor)).status_code == 404
    member_view = (await page(api, f"/p/{open_product.id}", member)).text
    assert "₹9,876.54" in member_view
    assert "Secret lehenga" in (await page(api, f"/s/{store.slug}", member)).text


async def test_membership_pages_show_memberships(api: Api, seeder: Seeder) -> None:
    owner, store = await shop_with_owner(seeder)
    member = await seeder.user("member")
    asker = await seeder.user("asker")
    await seeder.membership(store, member, MembershipLevel.CONNECTED, MembershipStatus.ACTIVE)
    await seeder.membership(store, asker, MembershipLevel.CONNECTED, MembershipStatus.PENDING)
    listed = await page(api, "/account/memberships", member)
    assert_page(listed)
    assert store.name in listed.text
    assert "You are a member" in (await page(api, f"/s/{store.slug}", member)).text
    assert "Request sent" in (await page(api, f"/s/{store.slug}", asker)).text
    assert_page(await page(api, "/seller/members", owner))
    dashboard = (await page(api, "/seller", owner)).text
    assert re.search(r"Join requests</p><p[^>]*>1<", dashboard)


async def test_sign_in_and_register_through_forms(api: Api, seeder: Seeder) -> None:
    buyer = await seeder.user("buyer")
    wrong = await post(api, "/login", ANONYMOUS, email=buyer.email, password="nope-nope-nope")
    assert wrong.status_code == 400
    assert "do not match" in wrong.text
    signed = await post(
        api, "/login", ANONYMOUS, email=buyer.email, password=PASSWORD, next="/wishlist"
    )
    assert (signed.status_code, signed.headers["location"]) == (303, "/wishlist")
    assert "haatly_session=" in signed.headers["set-cookie"]
    escaped = await post(
        api, "/login", ANONYMOUS, email=buyer.email, password=PASSWORD, next="//evil.test"
    )
    assert escaped.headers["location"] == "/"
    refused = await post(api, "/register", ANONYMOUS, email="new@example.test", password=PASSWORD)
    assert "Accept the privacy notice" in refused.text
    created = await post(
        api, "/register", ANONYMOUS, email="new@example.test", password=PASSWORD, consent="on"
    )
    assert (created.status_code, created.headers["location"]) == (303, "/login")
    gate = await page(api, "/account")
    assert (gate.status_code, gate.headers["location"]) == (303, "/login?next=%2Faccount")


async def test_a_plain_form_post_from_our_own_origin_registers(api: Api) -> None:
    body = urlencode({"email": "form@example.test", "password": PASSWORD, "consent": "on"}).encode(
        "utf-8"
    )
    same_origin = FORM | {"Origin": api.origin, "Referer": f"{api.origin}/register"}
    created = await api.call("POST", "/register", headers=same_origin, content=body)
    assert (created.status_code, created.headers["location"]) == (303, "/login")
    no_referrer = await api.call(
        "POST", "/register", headers=FORM | {"Origin": "null"}, content=body
    )
    assert no_referrer.status_code == 403
    assert no_referrer.json()["error"]["code"] == "origin_not_allowed"


@pytest.mark.parametrize("caddyfile", ["docker/caddy/Caddyfile", "docker/caddy/prod/Caddyfile"])
def test_caddy_keeps_the_origin_on_same_origin_form_posts(caddyfile: str) -> None:
    text = (Path(__file__).parents[2] / caddyfile).read_text(encoding="utf-8")
    assert re.findall(r"Referrer-Policy\s+\"([^\"]+)\"", text) == ["same-origin"]


def test_a_changed_caddyfile_recreates_the_proxy_on_deploy() -> None:
    root = Path(__file__).parents[2]
    assert "haatly.caddyfile-sha: ${HAATLY_CADDYFILE_SHA" in (root / "compose.prod.yaml").read_text(
        encoding="utf-8"
    )
    assert "HAATLY_CADDYFILE_SHA=" in (root / "deploy.ps1").read_text(encoding="utf-8")


async def test_a_buyer_shops_pays_and_follows_the_order(api: Api, seeder: Seeder) -> None:
    owner, store = await shop_with_owner(seeder)
    product = await seeder.product(store, title="Ajrakh dupatta", category="dupattas")
    variant = await seeder.variant(product, 120_000, size="Free size", colour="teal")
    await stock(api, owner, variant.id)
    buyer = await seeder.user("buyer")
    wished = await post(api, "/wishlist/toggle", buyer, product_id=product.id, wished="0")
    assert wished.status_code == 303
    assert "Ajrakh dupatta" in (await page(api, "/wishlist", buyer)).text
    added = await post(
        api, "/bag/add", buyer, product_id=product.id, variant_id=variant.id, quantity=2
    )
    assert added.headers["location"] == "/bag"
    bag = await page(api, "/bag", buyer)
    assert_page(bag)
    assert "₹2,400" in bag.text
    form = await page(api, "/checkout", buyer)
    key = re.search(r'name="form_key" value="([0-9a-f]+)"', form.text)
    assert key is not None
    address = {
        "address_id": "new",
        "name": "Asha Rao",
        "phone": "9876543210",
        "line": "12 MG Road",
        "city": "Bengaluru",
        "pin_code": "560001",
        "label": "Home",
        "form_key": key.group(1),
    }
    placed = await post(api, "/checkout", buyer, **address)
    assert placed.headers["location"].startswith("/pay?order=")
    again = await post(api, "/checkout", buyer, **address)
    assert again.headers["location"] == "/bag"
    order_id = placed.headers["location"].split("=")[1]
    pay = await page(api, placed.headers["location"], buyer)
    assert_page(pay)
    assert "(test)" in pay.text
    paid = await post(api, f"/pay/simulate/{order_id}", buyer, form_key="x")
    assert paid.headers["location"] == f"/orders/{order_id}"
    detail = await page(api, f"/orders/{order_id}", buyer)
    assert_page(detail)
    assert "Paid" in detail.text
    assert "Asha Rao, 12 MG Road, Bengaluru 560001" in detail.text
    assert order_id[:8] in (await page(api, "/orders", buyer)).text
    seller_view = await page(api, f"/seller/orders/{order_id}", owner)
    assert "Mark shipped" in seller_view.text
    stranger = await seeder.user("stranger")
    assert (await page(api, f"/orders/{order_id}", stranger)).status_code == 404


async def stock(api: Api, owner: Actor, variant_id: Any) -> None:
    response = await api.call(
        "POST",
        f"/v1/seller/variants/{variant_id}/stock/receipts",
        token=owner.token,
        json={"quantity": 5},
        headers={"Idempotency-Key": f"stock-{variant_id}"},
    )
    assert response.status_code == 201, response.text


async def test_a_seller_builds_a_product_and_an_admin_approves(api: Api, seeder: Seeder) -> None:
    owner = await seeder.user("owner")
    admin = await seeder.user("admin", admin=True)
    await seeder.verified(owner)
    opened = await post(
        api, "/sell", owner, name="Meera Handlooms", slug="meera-handlooms", form_key="k1"
    )
    assert opened.headers["location"] == "/seller/store"
    fresh = re.search(r"haatly_session=([^;]+)", opened.headers["set-cookie"])
    assert fresh is not None
    seller = Actor("seller", owner.user_id, owner.email, fresh.group(1))
    assert_page(await page(api, "/seller", seller))
    created = await post(
        api,
        "/seller/products/new",
        seller,
        title="Ilkal saree",
        description="Handwoven",
        category="sarees",
        fabric="cotton",
        visibility="public",
    )
    product_path = created.headers["location"]
    assert product_path.startswith("/seller/products/")
    added = await post(
        api,
        f"{product_path}/variants",
        seller,
        label="Free size",
        size="Free size",
        colour="green",
        price="2499.50",
    )
    assert added.headers["location"] == product_path
    editor = await page(api, product_path, seller)
    assert_page(editor)
    assert "2499.50" in editor.text
    assert f'action="{product_path}/status"' in editor.text
    assert ">Publish<" in editor.text
    published = await post(api, f"{product_path}/status", seller, status="active")
    assert published.headers["location"] == product_path
    assert ">Unpublish<" in (await page(api, product_path, seller)).text
    refused = await post(api, f"{product_path}/status", seller, status="sold")
    assert refused.headers["location"] == f"{product_path}?error=validation_error"
    pending = await page(api, "/admin", admin)
    assert "Meera Handlooms" in pending.text
    store_id = re.search(r'action="/admin/stores/([0-9a-f-]+)/approve"', pending.text)
    assert store_id is not None
    approved = await post(
        api, f"/admin/stores/{store_id.group(1)}/approve", admin, status="pending"
    )
    assert approved.status_code == 303
    assert "Meera Handlooms" in (await page(api, "/admin?status=active", admin)).text
    assert (await page(api, "/admin", seller)).status_code == 404
    assert (await page(api, "/admin", owner)).status_code == 303
    for path in ("/admin/audit", "/admin/users?email=" + str(owner.email), "/admin/jobs"):
        assert_page(await page(api, path, admin))


async def test_pwa_files(api: Api) -> None:
    manifest = await page(api, "/manifest.webmanifest")
    assert manifest.json()["display"] == "standalone"
    assert {icon["sizes"] for icon in manifest.json()["icons"]} == {"192x192", "512x512"}
    worker = await page(api, "/sw.js")
    assert worker.headers["service-worker-allowed"] == "/"
    assert "__VERSION__" not in worker.text
    assert "/media" not in worker.text
    assert "/v1" not in worker.text
    assert (await page(api, "/offline")).status_code == 200
    assert (await page(api, "/.well-known/assetlinks.json")).json() == []
    for size in ("192", "512"):
        icon = await page(api, f"/static/icons/icon-{size}.png")
        assert icon.headers["content-type"] == "image/png"

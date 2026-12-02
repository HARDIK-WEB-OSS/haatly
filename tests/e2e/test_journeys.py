import re
import time
from typing import Any
from uuid import UUID

import httpx
import pytest
from playwright.sync_api import Browser, Page, expect

from haatly.catalog.public import ProductVisibility
from haatly.stores.public import PriceVisibility, StoreStatus
from tests.catalog.domain.test_imaging import picture
from tests.e2e.conftest import LiveSite, new_context, shot, sign_in
from tests.world import Actor, Seeder, unique

pytestmark = pytest.mark.e2e
SAREE = "Kanjeevaram silk saree"


def seed_shop(site: LiveSite, prices: PriceVisibility = PriceVisibility.PUBLIC) -> dict[str, Any]:
    async def work(seeder: Seeder) -> dict[str, Any]:
        owner = await seeder.user("owner")
        store = await seeder.store(owner, StoreStatus.ACTIVE, published=True, prices=prices)
        pin = await seeder.pin("560001", 12.9716, 77.5946)
        await seeder.locate(store, pin)
        saree = await seeder.product(store, title=SAREE, category="sarees", fabric="silk")
        red = await seeder.variant(saree, 1_250_000, size="Free size", colour="red")
        blue = await seeder.variant(saree, 1_150_000, size="Free size", colour="blue")
        kurta = await seeder.product(store, title="Block print kurta", category="kurtas")
        await seeder.variant(kurta, 89_900, size="M", colour="blue")
        secret = await seeder.product(
            store, title="Members bridal lehenga", visibility=ProductVisibility.MEMBERS
        )
        await seeder.variant(secret, 4_500_000, size="M", colour="maroon")
        buyer = await seeder.user("buyer")
        return {
            "owner": owner,
            "store": store,
            "saree": saree,
            "red": red,
            "blue": blue,
            "secret": secret,
            "buyer": buyer,
        }

    return site.seed(work)


def stock_up(site: LiveSite, owner: Actor, variant_ids: list[UUID]) -> None:
    for variant_id in variant_ids:
        response = httpx.post(
            f"{site.origin}/v1/seller/variants/{variant_id}/stock/receipts",
            json={"quantity": 20},
            headers={
                "Origin": site.origin,
                "Cookie": f"haatly_session={owner.token}",
                "Idempotency-Key": unique("stock"),
            },
        )
        assert response.status_code == 201, response.text


def place_order(page: Page, product_id: UUID, colour: str) -> str:
    page.goto(f"/p/{product_id}")
    page.locator("label", has_text=colour).first.click()
    page.get_by_role("button", name="Add to bag").click()
    page.wait_for_url("**/bag")
    page.get_by_role("link", name="Place order").click()
    page.wait_for_url("**/checkout")
    if page.get_by_label("Full name").is_visible():
        page.get_by_label("Full name").fill("Asha Rao")
        page.get_by_label("Mobile number").fill("9876543210")
        page.get_by_label("Address (house, street, area)").fill("12 MG Road, Indiranagar")
        page.get_by_label("City").fill("Bengaluru")
        page.get_by_label("PIN code").fill("560001")
    page.get_by_role("button", name="Continue to payment").click()
    page.wait_for_url("**/pay?order=*")
    return page.url.split("order=")[1]


def reload_until_shown(page: Page, text: str, seconds: float = 20) -> None:
    deadline = time.monotonic() + seconds
    while page.get_by_text(text).count() == 0 and time.monotonic() < deadline:
        page.wait_for_timeout(500)
        page.reload()
    expect(page.get_by_text(text)).to_be_visible()


def test_browse_filter_buy_cancel_and_refund(
    browser: Browser, site: LiveSite, viewport: str
) -> None:
    world = seed_shop(site)
    stock_up(site, world["owner"], [world["red"].id, world["blue"].id])
    context = new_context(browser, site, mobile=viewport == "mobile")
    page = context.new_page()
    page.goto("/")
    expect(page.get_by_role("heading", name="Shop by category")).to_be_visible()
    shot(page, "home")
    page.goto("/c/sarees?colour=red&sort=price")
    expect(page.get_by_text(SAREE).first).to_be_visible()
    expect(page.get_by_text("Block print kurta")).to_have_count(0)
    shot(page, "listing")
    page.locator(f"a[href='/p/{world['saree'].id}']").first.click()
    page.wait_for_url(f"**/p/{world['saree'].id}")
    expect(page.get_by_text("Members bridal lehenga")).to_have_count(0)
    shot(page, "product")
    buyer = world["buyer"]
    sign_in(page, str(buyer.email))
    page.goto(f"/p/{world['saree'].id}")
    page.get_by_role("button", name="Wishlist").click()
    expect(page.get_by_role("button", name="Wishlisted")).to_be_visible()
    first = place_order(page, world["saree"].id, "red")
    shot(page, "pay")
    page.get_by_role("button", name=re.compile(r"Pay .* \(test\)")).click()
    page.wait_for_url(f"**/orders/{first}")
    expect(page.get_by_text("Paid").first).to_be_visible()
    shot(page, "order")
    second = place_order(page, world["saree"].id, "blue")
    page.goto(f"/orders/{second}")
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("button", name="Cancel order").click()
    expect(page.get_by_text("Cancelled").first).to_be_visible()
    seller = new_context(browser, site, mobile=False).new_page()
    sign_in(seller, str(world["owner"].email))
    seller.goto(f"/seller/orders/{first}")
    seller.once("dialog", lambda dialog: dialog.accept())
    seller.get_by_role("button", name="Cancel with refund").click()
    seller.wait_for_url(f"**/seller/orders/{first}*")
    page.goto(f"/orders/{first}")
    expect(page.get_by_text(re.compile("Refund pending|Refunded")).first).to_be_visible()
    context.close()


def test_return_flow(browser: Browser, site: LiveSite) -> None:
    world = seed_shop(site)
    stock_up(site, world["owner"], [world["red"].id])
    buyer_page = new_context(browser, site, mobile=False).new_page()
    sign_in(buyer_page, str(world["buyer"].email))
    order_id = place_order(buyer_page, world["saree"].id, "red")
    buyer_page.get_by_role("button", name=re.compile(r"Pay .* \(test\)")).click()
    seller = new_context(browser, site, mobile=False).new_page()
    sign_in(seller, str(world["owner"].email))
    seller.goto(f"/seller/orders/{order_id}")
    seller.get_by_role("button", name="Mark shipped").click()
    seller.get_by_role("button", name="Mark delivered").click()
    expect(seller.get_by_text("Delivered").first).to_be_visible()
    buyer_page.goto(f"/orders/{order_id}")
    buyer_page.get_by_label("Why are you returning it?").fill("The colour is different")
    buyer_page.get_by_role("button", name="Ask for a return").click()
    expect(buyer_page.get_by_text("Return requested").first).to_be_visible()
    seller.goto("/seller/returns")
    shot(seller, "seller-returns")
    seller.get_by_role("button", name="Approve").click()
    seller.get_by_role("button", name="Mark received").click()
    buyer_page.goto(f"/orders/{order_id}")
    expect(buyer_page.get_by_text(re.compile("Refund pending|Refunded")).first).to_be_visible()


def test_seller_adds_a_product_with_images_and_stock_and_admin_approves(
    browser: Browser, site: LiveSite, tmp_path: Any
) -> None:
    async def people(seeder: Seeder) -> tuple[Actor, Actor]:
        owner = await seeder.user("maker")
        await seeder.verified(owner)
        return owner, await seeder.user("admin", admin=True)

    owner, admin = site.seed(people)
    page = new_context(browser, site, mobile=False).new_page()
    sign_in(page, str(owner.email))
    slug = open_store(page)
    add_product(page, tmp_path)
    shot(page, "seller-product")
    admin_page = new_context(browser, site, mobile=False).new_page()
    sign_in(admin_page, str(admin.email))
    admin_page.goto("/admin")
    row = admin_page.locator("li", has_text="Meera Handlooms")
    row.get_by_role("button", name="Approve").click()
    shot(admin_page, "admin-stores")
    page.goto("/seller/store")
    page.get_by_label("Published (buyers can find the store once it is approved)").check()
    page.get_by_role("button", name="Save profile").click()
    expect(page.get_by_text("Saved.")).to_be_visible()
    visitor = new_context(browser, site, mobile=True).new_page()
    visitor.goto(f"/s/{slug}")
    expect(visitor.get_by_text("Ilkal saree").first).to_be_visible()
    expect(visitor.get_by_text("₹2,499")).to_be_visible()


def open_store(page: Page) -> str:
    page.goto("/sell")
    slug = unique("loom")
    page.get_by_label("Store name").fill("Meera Handlooms")
    page.get_by_label("Store address").fill(slug)
    page.get_by_role("button", name="Open store").click()
    page.wait_for_url("**/seller/store")
    page.get_by_label("Store PIN code").fill("560001")
    page.get_by_role("button", name="Save location").click()
    return slug


def add_product(page: Page, tmp_path: Any) -> None:
    page.goto("/seller/products/new")
    page.get_by_label("Title").fill("Ilkal saree")
    page.get_by_label("Description").fill("Handwoven in Ilkal with a red pallu.")
    page.get_by_label("Category").select_option("sarees")
    page.get_by_label("Fabric").select_option("cotton")
    page.get_by_role("button", name="Save and continue").click()
    page.wait_for_url("**/seller/products/*")
    page.locator("#nl").fill("Free size")
    page.locator("#ns").fill("Free size")
    page.locator("#nc").select_option("red")
    page.locator("#np").fill("2499")
    page.get_by_role("button", name="Add option").click()
    expect(page.get_by_text("Available 0")).to_be_visible()
    page.get_by_label("Quantity").first.fill("7")
    page.get_by_role("button", name="Apply").first.click()
    reload_until_shown(page, "Available 7")
    photo = tmp_path / "saree.jpg"
    photo.write_bytes(picture(900, 1200))
    page.set_input_files("#photo-input", str(photo))
    expect(page.get_by_alt_text("Photo 1")).to_be_visible(timeout=20_000)
    page.get_by_label("Status").first.select_option("active")
    page.get_by_role("button", name="Save details").click()
    expect(page.get_by_text("Saved.")).to_be_visible()


def test_members_only_products_and_hidden_prices(browser: Browser, site: LiveSite) -> None:
    world = seed_shop(site, PriceVisibility.MEMBERS)
    page = new_context(browser, site, mobile=True).new_page()
    page.goto(f"/s/{world['store'].slug}")
    expect(page.get_by_text(SAREE).first).to_be_visible()
    expect(page.get_by_text("Members only").first).to_be_visible()
    expect(page.get_by_text("Members bridal lehenga")).to_have_count(0)
    assert "12,500" not in page.content()
    sign_in(page, str(world["buyer"].email))
    page.goto(f"/s/{world['store'].slug}")
    page.get_by_role("button", name="Ask to join").click()
    expect(page.get_by_text("Request sent")).to_be_visible()

    seller = new_context(browser, site, mobile=False).new_page()
    sign_in(seller, str(world["owner"].email))
    seller.goto("/seller/members")
    seller.get_by_role("button", name="Approve").first.click()
    shot(seller, "seller-members")
    page.goto(f"/s/{world['store'].slug}")
    expect(page.get_by_text("Members bridal lehenga").first).to_be_visible()
    expect(page.get_by_text("₹45,000").first).to_be_visible()


def test_password_reset(page: Page, site: LiveSite) -> None:
    async def make(seeder: Seeder) -> Actor:
        return await seeder.user("forgetful")

    person = site.seed(make)
    page.goto("/login")
    page.get_by_role("link", name="Forgot your password?").click()
    page.get_by_label("Email").fill(str(person.email))
    page.get_by_role("button", name="Send the link").click()
    expect(page.get_by_text("Check your email")).to_be_visible()
    page.goto(site.last_link(str(person.email), "/account/reset"))
    page.get_by_label("New password").fill("a-brand-new-password-42")
    page.get_by_role("button", name="Save password").click()
    expect(page.get_by_text("Your password is changed.")).to_be_visible()
    sign_in(page, str(person.email), "a-brand-new-password-42")
    expect(page.get_by_role("link", name="Your account")).to_be_visible()


def test_registration_and_email_confirmation(page: Page, site: LiveSite) -> None:
    email = f"{unique('newbie')}@example.test"
    page.goto("/register")
    page.get_by_label("Email").fill(email)
    page.get_by_label("Password").fill("correct-horse-battery-staple")
    page.get_by_role("checkbox").check()
    page.get_by_role("button", name="Create account").click()
    expect(page.get_by_text("Check your email")).to_be_visible()
    page.goto(site.last_link(email, "/account/verify"))
    page.get_by_role("button", name="Confirm my email").click()
    expect(page.get_by_text("Your email is confirmed.")).to_be_visible()

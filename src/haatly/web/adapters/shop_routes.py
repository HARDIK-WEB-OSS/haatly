import hashlib
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import Response

from haatly.catalog.public import CATEGORY_NAMES
from haatly.web.adapters.context import VisitDep
from haatly.web.adapters.forms import form_of, paise_of
from haatly.web.adapters.internal import ApiFailure
from haatly.web.adapters.render import ONE_YEAR, PIN_COOKIE, fragment, html, redirect, safe_next

BROWSE_KEYS = ("q", "fabric", "size", "colour", "store", "sort", "after")
SIZES = ("XS", "S", "M", "L", "XL", "XXL", "Free size")
NEAR_KM = 25
router = APIRouter(include_in_schema=False)
commerce = APIRouter(include_in_schema=False)


def is_htmx(request: Request) -> bool:
    return request.headers.get("hx-request") == "true"


def browse_params(request: Request, category: str | None) -> list[tuple[str, str]]:
    params = [(k, v) for k, v in request.query_params.multi_items() if k in BROWSE_KEYS and v]
    for key in ("min", "max"):
        paise = paise_of(request.query_params.get(key, ""))
        if paise is not None:
            params.append((f"{key}_paise", str(paise)))
    if category is not None:
        params.append(("category", category))
    return params


async def near_store_ids(visit: Any) -> list[str]:
    if visit.pin is None:
        return []
    stores = await visit.api.maybe(
        "/discover/stores", {"pin_code": visit.pin, "radius_km": NEAR_KM}
    )
    return [store["id"] for store in stores or []]


async def listing(request: Request, visit: Any, category: str | None, title: str) -> Response:
    params = browse_params(request, category)
    near = request.query_params.get("near") == "1"
    if near:
        ids = await near_store_ids(visit)
        params += [("store", store_id) for store_id in ids] or [("store", str(UUID(int=0)))]
    try:
        page = await visit.api.get("/browse", params)
    except ApiFailure:
        page = {"items": [], "next_after": None}
    context = visit.page(page=page, title=title, category=category, sizes=SIZES, near=near)
    if is_htmx(request) and request.query_params.get("after"):
        return fragment(request, "shop/_more.html", context)
    if is_htmx(request):
        return fragment(request, "shop/_results.html", context)
    return html(request, "shop/listing.html", context)


@router.get("/")
async def home(request: Request, visit: VisitDep) -> Response:
    arrivals = await visit.api.maybe("/browse", {"limit": 8}) or {"items": []}
    nearby: list[dict[str, Any]] = []
    if visit.pin is not None:
        nearby = (
            await visit.api.maybe("/discover/stores", {"pin_code": visit.pin, "radius_km": NEAR_KM})
            or []
        )
    return html(request, "shop/home.html", visit.page(arrivals=arrivals["items"], nearby=nearby))


@router.post("/pin")
async def set_pin(request: Request, visit: VisitDep) -> Response:
    form = await form_of(request)
    pin = form.get("pin_code")
    back = safe_next(form.get("next"))
    if await visit.api.maybe(f"/pin-codes/{pin}") is None:
        return redirect(back)
    response = redirect(back, flash="saved")
    response.set_cookie(PIN_COOKIE, pin, max_age=ONE_YEAR, path="/", samesite="lax", secure=True)
    return response


@router.get("/c/{category}")
async def category_page(category: str, request: Request, visit: VisitDep) -> Response:
    if category not in CATEGORY_NAMES:
        return html(request, "errors/404.html", visit.page(), status=404)
    return await listing(request, visit, category, CATEGORY_NAMES[category])


@router.get("/search")
async def search_page(request: Request, visit: VisitDep) -> Response:
    text = request.query_params.get("q", "").strip()
    title = f"Results for “{text}”" if text else "All products"
    return await listing(request, visit, None, title)


async def product_or_none(visit: Any, product_id: UUID) -> dict[str, Any] | None:
    result: dict[str, Any] | None = await visit.api.maybe(f"/products/{product_id}")
    return result


@router.get("/p/{product_id}")
async def product_page(product_id: UUID, request: Request, visit: VisitDep) -> Response:
    product = await product_or_none(visit, product_id)
    if product is None:
        return html(request, "errors/404.html", visit.page(), status=404)
    images = await visit.api.maybe(f"/products/{product_id}/images") or []
    store = await visit.api.maybe(f"/stores/{product['store_id']}")
    states: dict[str, str] = {}
    if visit.checkout and product["variants"]:
        variants = [("variant", v["id"]) for v in product["variants"]]
        states = await visit.api.maybe("/stock-states", variants) or {}
    wished = False
    if visit.signed_in:
        wishlist = await visit.api.maybe("/me/wishlist") or []
        wished = any(item["product_id"] == str(product_id) for item in wishlist)
    context = visit.page(product=product, images=images, store=store, states=states, wished=wished)
    return html(request, "shop/product.html", context)


@router.get("/fragments/delivery")
async def delivery(request: Request, visit: VisitDep) -> Response:
    store = request.query_params.get("store", "")
    pin = request.query_params.get("pin_code", "").strip()
    answer = None
    if pin.isdigit() and len(pin) == 6:
        answer = await visit.api.maybe(f"/stores/{store}/delivery", {"pin_code": pin})
    return fragment(request, "shop/_delivery.html", visit.page(answer=answer, pin=pin))


@router.get("/fragments/recent")
async def recent(request: Request, visit: VisitDep) -> Response:
    wanted = request.query_params.getlist("id")[:8]
    items = []
    for raw in wanted:
        try:
            product = await product_or_none(visit, UUID(raw))
        except ValueError:
            continue
        if product is not None:
            items.append(product)
    covers = {}
    if items:
        covers = await visit.api.maybe("/products/covers", [("product", p["id"]) for p in items])
    cards = [{**item, "cover": (covers or {}).get(item["id"]), "store_name": ""} for item in items]
    return fragment(request, "shop/_recent.html", visit.page(items=cards))


@router.get("/s/{slug}")
async def store_page(slug: str, request: Request, visit: VisitDep) -> Response:
    store = await visit.api.maybe(f"/store-by-slug/{slug}")
    if store is None:
        return html(request, "errors/404.html", visit.page(), status=404)
    page = await visit.api.maybe("/browse", {"store": store["id"], "limit": 48}) or {"items": []}
    membership = None
    if visit.signed_in:
        mine = await visit.api.every_or_none("/me/memberships")
        membership = next((m for m in mine if m["store_id"] == store["id"]), None)
    context = visit.page(store=store, page=page, membership=membership)
    return html(request, "shop/store.html", context)


@router.post("/s/{slug}/join")
async def join_store(slug: str, request: Request, visit: VisitDep) -> Response:
    visit.require()
    form = await form_of(request)
    store = await visit.api.get(f"/store-by-slug/{slug}")
    try:
        await visit.api.write("POST", f"/stores/{store['id']}/join", key=form.get("form_key"))
    except ApiFailure as failure:
        if failure.status != 409:
            raise
    return redirect(f"/s/{slug}", flash="requested")


@router.post("/wishlist/toggle")
async def toggle_wish(request: Request, visit: VisitDep) -> Response:
    visit.require()
    form = await form_of(request)
    picked = form.uuid("product_id")
    if picked is None:
        return redirect("/wishlist")
    product_id = str(picked)
    back = safe_next(form.get("next"), f"/p/{product_id}")
    if form.get("wished") == "1":
        await visit.api.write("DELETE", f"/me/wishlist/{product_id}")
        flash = "unwishlisted"
    else:
        await visit.api.write("POST", "/me/wishlist", {"product_id": product_id})
        flash = "wishlisted"
    if is_htmx(request):
        wished = flash == "wishlisted"
        return fragment(
            request, "shop/_wish.html", visit.page(product_id=product_id, wished=wished)
        )
    return redirect(back, flash=flash)


@router.get("/wishlist")
async def wishlist(request: Request, visit: VisitDep) -> Response:
    visit.require()
    items = await visit.api.get("/me/wishlist")
    ids = [("product", item["product_id"]) for item in items]
    covers = await visit.api.maybe("/products/covers", ids) if ids else {}
    return html(request, "shop/wishlist.html", visit.page(items=items, covers=covers or {}))


@commerce.post("/bag/add")
async def add_to_bag(request: Request, visit: VisitDep) -> Response:
    visit.require()
    form = await form_of(request)
    variant = form.get("variant_id")
    product = form.get("product_id")
    if not variant:
        return redirect(f"/p/{product}?pick=1")
    quantity = max(1, min(10, form.number("quantity", 1)))
    try:
        await visit.api.write("PUT", "/me/cart", {"variant_id": variant, "quantity": quantity})
    except ApiFailure:
        return redirect(f"/p/{product}?unavailable=1")
    return redirect("/bag", flash="added_to_cart")


@commerce.get("/bag")
async def bag(request: Request, visit: VisitDep) -> Response:
    visit.require()
    groups = await visit.api.get("/me/cart")
    ids = [("product", line["product_id"]) for group in groups for line in group["lines"]]
    covers = await visit.api.maybe("/products/covers", ids) if ids else {}
    total = sum(group["total_paise"] for group in groups)
    context = visit.page(groups=groups, covers=covers or {}, total=total)
    return html(request, "shop/bag.html", context)


@commerce.post("/bag/update")
async def update_bag(request: Request, visit: VisitDep) -> Response:
    visit.require()
    form = await form_of(request)
    picked = form.uuid("variant_id")
    if picked is None:
        return redirect("/bag")
    variant = str(picked)
    quantity = form.number("quantity", 1)
    if quantity <= 0:
        await visit.api.write("DELETE", f"/me/cart/{variant}")
        return redirect("/bag", flash="removed")
    body = {"variant_id": variant, "quantity": min(quantity, 10)}
    try:
        await visit.api.write("PUT", "/me/cart", body)
    except ApiFailure:
        await visit.api.write("DELETE", f"/me/cart/{variant}")
        return redirect("/bag", flash="removed")
    return redirect("/bag", flash="saved")


def store_key(form_key: str, store_id: str) -> str:
    return hashlib.sha256(f"{form_key}:{store_id}".encode()).hexdigest()[:40]


@commerce.get("/checkout")
async def checkout_page(request: Request, visit: VisitDep) -> Response:
    visit.require()
    groups = [group for group in await visit.api.get("/me/cart") if group["total_paise"] > 0]
    if not groups:
        return redirect("/bag")
    addresses = await visit.api.get("/me/addresses")
    total = sum(group["total_paise"] for group in groups)
    error = request.query_params.get("error", "")
    context = visit.page(groups=groups, addresses=addresses, total=total, error=error)
    return html(request, "shop/checkout.html", context)


async def chosen_address(visit: Any, form: Any) -> dict[str, Any]:
    picked = form.get("address_id")
    if picked and picked != "new":
        for address in await visit.api.get("/me/addresses"):
            if address["id"] == picked:
                return dict(address)
    fields = ("label", "name", "phone", "line", "city", "pin_code")
    body = {name: form.get(name) for name in fields} | {"label": form.get("label") or "Home"}
    created: dict[str, Any] = await visit.api.write("POST", "/me/addresses", body)
    return created


def snapshot(address: dict[str, Any]) -> str:
    return (
        f"{address['name']}, {address['line']}, {address['city']} {address['pin_code']}. "
        f"Phone {address['phone']}"
    )


@commerce.post("/checkout")
async def place_orders(request: Request, visit: VisitDep) -> Response:
    visit.require()
    form = await form_of(request)
    try:
        address = await chosen_address(visit, form)
    except ApiFailure:
        return redirect("/checkout?error=address")
    placed: list[str] = []
    for group in await visit.api.get("/me/cart"):
        lines = [
            {"variant_id": line["variant_id"], "quantity": line["quantity"]}
            for line in group["lines"]
            if line["available"]
        ]
        if not lines:
            continue
        body = {
            "store_id": group["store_id"],
            "lines": lines,
            "delivery_address": snapshot(address),
            "delivery_pin": address["pin_code"],
        }
        key = store_key(form.get("form_key"), group["store_id"])
        try:
            result = await visit.api.write("POST", "/checkout", body, key=key)
        except ApiFailure as failure:
            if placed:
                break
            return redirect(f"/checkout?error={failure.code}")
        placed.append(result["order"]["id"])
        for line in lines:
            await visit.api.write("DELETE", f"/me/cart/{line['variant_id']}")
    if not placed:
        return redirect("/bag")
    query = "&".join(f"order={order_id}" for order_id in placed)
    return redirect(f"/pay?{query}")


@commerce.get("/pay")
async def pay_page(request: Request, visit: VisitDep) -> Response:
    visit.require()
    orders = []
    for raw in request.query_params.getlist("order")[:10]:
        order = await visit.api.maybe(f"/orders/{raw}")
        if order is None:
            continue
        payment = await visit.api.maybe(f"/orders/{raw}/payment")
        orders.append({"order": order, "payment": payment})
    simulated = request.app.state.web_simulated_payments
    context = visit.page(orders=orders, simulated=simulated)
    return html(request, "shop/pay.html", context, pay=not simulated)


@commerce.get("/orders")
async def orders_page(request: Request, visit: VisitDep) -> Response:
    visit.require()
    params: dict[str, str | int] = {"limit": 20}
    after = request.query_params.get("after")
    if after:
        params["after"] = after
    page = await visit.api.get("/orders", params)
    return html(request, "shop/orders.html", visit.page(page=page))


@commerce.get("/orders/{order_id}")
async def order_page(order_id: UUID, request: Request, visit: VisitDep) -> Response:
    visit.require()
    order = await visit.api.maybe(f"/orders/{order_id}")
    if order is None:
        return html(request, "errors/404.html", visit.page(), status=404)
    events = await visit.api.maybe(f"/orders/{order_id}/events") or []
    payment = await visit.api.maybe(f"/orders/{order_id}/payment")
    returned = await visit.api.maybe(f"/orders/{order_id}/return")
    store = await visit.api.maybe(f"/stores/{order['store_id']}")
    context = visit.page(
        order=order, events=events, payment=payment, returned=returned, store=store
    )
    return html(request, "shop/order.html", context)


@commerce.post("/orders/{order_id}/cancel")
async def cancel_order(order_id: UUID, request: Request, visit: VisitDep) -> Response:
    visit.require()
    form = await form_of(request)
    await visit.api.write("POST", f"/orders/{order_id}/cancel", key=form.get("form_key"))
    return redirect(f"/orders/{order_id}", flash="order_cancelled")


@commerce.post("/orders/{order_id}/return")
async def ask_return(order_id: UUID, request: Request, visit: VisitDep) -> Response:
    visit.require()
    form = await form_of(request)
    reason = form.get("reason") or "Not as described"
    await visit.api.write(
        "POST", f"/orders/{order_id}/returns", {"reason": reason[:500]}, key=form.get("form_key")
    )
    return redirect(f"/orders/{order_id}", flash="return_requested")

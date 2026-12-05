import asyncio
import re
from collections.abc import Iterator
from uuid import uuid4

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.ledger.public import LedgerSettings
from haatly.main import API_PREFIX, COMMERCE_ROUTERS, create_app
from haatly.platform.public import Environment, Settings
from haatly.web.public import COMMERCE_PAGES
from haatly.worker import built_worker

pytestmark = pytest.mark.anyio

PLACEHOLDER = re.compile(r"\{[^}]+\}")
COMMERCE_MARKERS = (
    "/v1/webhooks/razorpay",
    "/bag",
    "/pay",
    "/seller/orders/{order_id}",
    "/v1/admin/stores/{store_id}/platform-fee",
    "/v1/seller/stock",
    "/v1/orders",
    "/v1/admin/jobs/dead",
    "/v1/admin/reconciliation/exceptions",
)
CORE_PAGES = ("/privacy", "/terms", "/register", "/account/verify", "/account/reset")


def router_endpoints(
    router: APIRouter, prefix: str, *, schema_only: bool = False
) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for route in router.routes:
        if isinstance(route, APIRoute) and (route.include_in_schema or not schema_only):
            found |= {(method, prefix + route.path) for method in route.methods or ()}
    return found


def concrete(path: str) -> str:
    return PLACEHOLDER.sub(str(uuid4()), path)


def commerce_endpoints(settings: Settings) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for page_router in COMMERCE_PAGES:
        found |= router_endpoints(page_router, "")
    for router in COMMERCE_ROUTERS:
        found |= router_endpoints(router, API_PREFIX)
    return found


def schema_paths(app: FastAPI) -> set[str]:
    return set(app.openapi()["paths"])


def test_the_flag_removes_every_route_from_m4_onwards(settings: Settings) -> None:
    removed = {path for _, path in commerce_endpoints(settings)}
    for marker in COMMERCE_MARKERS:
        assert marker in removed
    assert not any(path.startswith(("/v1/auth", "/v1/discover")) for path in removed)
    on = schema_paths(create_app(settings.model_copy(update={"feature_checkout": True})))
    in_schema = {
        path
        for router in COMMERCE_ROUTERS
        for _, path in router_endpoints(router, API_PREFIX, schema_only=True)
    }
    assert in_schema
    assert in_schema <= on


def requests_for(settings: Settings) -> Iterator[tuple[str, str]]:
    for method, path in sorted(commerce_endpoints(settings)):
        yield method, concrete(path)


async def test_with_checkout_off_every_commerce_route_answers_404(settings: Settings) -> None:
    off = settings.model_copy(update={"feature_checkout": False})
    app = create_app(off)
    transport = httpx.ASGITransport(app=app)
    headers = {"Origin": off.public_origin}
    async with httpx.AsyncClient(transport=transport, base_url="https://testserver") as client:
        answers = [
            (method, path, (await client.request(method, path, headers=headers)).status_code)
            for method, path in requests_for(settings)
        ]
        schema = (await client.get("/openapi.json")).json()
        pages = [(await client.get(page)).text for page in CORE_PAGES]
    assert len(answers) >= len(COMMERCE_MARKERS)
    assert [answer for answer in answers if answer[2] != 404] == []
    assert not [
        path for path in schema["paths"] if path in {p for _, p in commerce_endpoints(settings)}
    ]
    for marker in ("checkout", "razorpay", "/v1/orders"):
        assert all(marker not in page.lower() for page in pages)


def test_checkout_is_off_unless_turned_on() -> None:
    assert Settings.model_fields["feature_checkout"].default is False


def test_production_starts_without_any_razorpay_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    unset = ("HAATLY_RAZORPAY_KEY_ID", "HAATLY_RAZORPAY_KEY_SECRET", "HAATLY_PAYMENTS_PROVIDER")
    for name in unset:
        monkeypatch.delenv(name, raising=False)
    for name, value in {
        "HAATLY_ENVIRONMENT": "production",
        "HAATLY_DB_OWNER_PASSWORD": "o" * 32,
        "HAATLY_DB_APP_PASSWORD": "a" * 32,
        "HAATLY_PUBLIC_ORIGIN": "https://haatly.example",
        "HAATLY_TRUSTED_PROXIES": "172.30.53.2",
        "HAATLY_SUPPORT_EMAIL": "help@haatly.example",
        "HAATLY_EMAIL_PROVIDER": "smtp",
        "HAATLY_SMTP_HOST": "smtp.haatly.example",
        "HAATLY_SMTP_USERNAME": "no-reply@haatly.example",
        "HAATLY_SMTP_PASSWORD": "p" * 24,
        "HAATLY_EMAIL_FROM": "Haatly <no-reply@haatly.example>",
    }.items():
        monkeypatch.setenv(name, value)
    app = create_app(Settings(_env_file=None))
    assert app.state.settings.environment is Environment.PRODUCTION
    assert app.state.settings.feature_checkout is False
    assert not hasattr(app.state, "checkout")


async def test_the_worker_without_checkout_runs_only_core_tasks(
    migrated: Settings, ledger_settings: LedgerSettings, app_engine: AsyncEngine
) -> None:
    beta = migrated.model_copy(update={"worker_idle_seconds": 0.05, "feature_checkout": False})
    async with built_worker(beta, ledger_settings, None) as worker:
        reconcile_prune_and_sweep_uploads = 3
        assert await worker.run_once() == 2 * reconcile_prune_and_sweep_uploads
        stop = asyncio.Event()
        running = asyncio.create_task(worker.run(stop))
        await asyncio.sleep(0.2)
        stop.set()
        await asyncio.wait_for(running, timeout=5)

import asyncio
import socket
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from playwright.sync_api import Browser, BrowserContext, Page, Playwright, sync_playwright

from haatly.identity.public import Argon2idHasher
from haatly.ledger.public import LedgerSettings
from haatly.main import Adapters, create_app
from haatly.payments.public import FakeRazorpay, PaymentSettings
from haatly.platform.public import (
    DbRole,
    MemoryEmailSender,
    MemoryObjectStore,
    Settings,
    create_engine,
    database_url,
)
from haatly.worker import built_worker
from tests.world import PASSWORD, Seeder

SCREENSHOTS = Path(__file__).resolve().parents[2] / "docs" / "screenshots"
DESKTOP = {"width": 1280, "height": 800}
MOBILE = {"width": 360, "height": 740}


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def on_own_loop[T](work: Coroutine[Any, Any, T]) -> T:
    with ThreadPoolExecutor(max_workers=1) as worker:
        return worker.submit(asyncio.run, work).result()


@dataclass
class LiveSite:
    origin: str
    settings: Settings
    email: MemoryEmailSender
    password_hash: str

    def seed[T](self, work: Callable[[Seeder], Awaitable[T]]) -> T:
        async def run() -> T:
            engine = create_engine(database_url(self.settings, DbRole.APP), pool_size=2)
            try:
                return await work(Seeder(engine, self.password_hash))
            finally:
                await engine.dispose()

        return on_own_loop(run())

    def last_link(self, to: str, path: str) -> str:
        for message in reversed(self.email.sent):
            if message.to == to and path in message.body:
                start = message.body.index(path)
                return message.body[start:].split()[0]
        raise AssertionError(f"no email to {to} with {path}")


class WorkerThread:
    def __init__(
        self,
        settings: Settings,
        ledger: LedgerSettings,
        payments: PaymentSettings,
        objects: MemoryObjectStore,
    ) -> None:
        self.parts = (settings, ledger, payments, objects)
        self.ready = threading.Event()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.stop: asyncio.Event | None = None
        self.thread = threading.Thread(target=lambda: asyncio.run(self.serve()), daemon=True)

    async def serve(self) -> None:
        settings, ledger, payments, objects = self.parts
        self.loop = asyncio.get_running_loop()
        self.stop = asyncio.Event()
        async with built_worker(settings, ledger, payments, objects) as worker:
            self.ready.set()
            await worker.run(self.stop)

    def __enter__(self) -> "WorkerThread":
        self.thread.start()
        if not self.ready.wait(timeout=60):
            raise AssertionError("the worker did not start")
        return self

    def __exit__(self, *_: object) -> None:
        if self.loop is not None and self.stop is not None:
            self.loop.call_soon_threadsafe(self.stop.set)
        self.thread.join(timeout=30)


@pytest.fixture(scope="session")
def site(
    migrated: Settings, ledger_settings: LedgerSettings, payment_settings: PaymentSettings
) -> Iterator[LiveSite]:
    port = free_port()
    origin = f"http://localhost:{port}"
    settings = migrated.model_copy(update={"public_origin": origin})
    email = MemoryEmailSender()
    objects = MemoryObjectStore()
    app = create_app(
        settings,
        ledger=ledger_settings,
        payments=payment_settings,
        adapters=Adapters(provider=FakeRazorpay(), email=email, objects=objects),
    )
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        lifespan="on",
        timeout_keep_alive=1,
        timeout_graceful_shutdown=5,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{origin}/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.2)
    password_hash = on_own_loop(Argon2idHasher().hash(PASSWORD))
    with WorkerThread(settings, ledger_settings, payment_settings, objects):
        yield LiveSite(origin, settings, email, password_hash)
    server.should_exit = True
    thread.join(timeout=30)
    assert not thread.is_alive(), "the test server did not stop"


@pytest.fixture(scope="session")
def playwright(site: LiveSite) -> Iterator[Playwright]:
    with sync_playwright() as driver:
        yield driver


@pytest.fixture(scope="session")
def browser(playwright: Playwright) -> Iterator[Browser]:
    launched = playwright.chromium.launch()
    yield launched
    launched.close()


def new_context(browser: Browser, site: LiveSite, mobile: bool) -> BrowserContext:
    options: dict[str, Any] = {"base_url": site.origin, "viewport": MOBILE if mobile else DESKTOP}
    if mobile:
        options |= {"is_mobile": True, "has_touch": True, "device_scale_factor": 2}
    context = browser.new_context(**options)
    context.set_default_timeout(15_000)
    return context


@pytest.fixture(params=["desktop", "mobile"])
def viewport(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def page(browser: Browser, site: LiveSite) -> Iterator[Page]:
    context = new_context(browser, site, mobile=False)
    yield context.new_page()
    context.close()


def shot(page: Page, name: str) -> None:
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    width = page.viewport_size["width"] if page.viewport_size else 0
    page.screenshot(path=str(SCREENSHOTS / f"{name}-{width}.png"), full_page=True)


def sign_in(page: Page, email: str, password: str = PASSWORD) -> None:
    page.goto("/login")
    page.get_by_label("Email").fill(email)
    page.get_by_label("Password").fill(password)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_url(lambda url: "/login" not in url)

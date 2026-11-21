import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import httpx
import pytest
from fastapi import FastAPI, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncEngine

from haatly.platform.public import (
    IDEMPOTENCY_HEADER,
    ActorRole,
    ApiError,
    IdempotencyGate,
    Outcome,
    SqlUnitOfWorkFactory,
    SystemClock,
    TenantContext,
    Uuid7Source,
    idempotent,
    register_error_handlers,
)

pytestmark = pytest.mark.anyio

SCOPE = "test.create"


@dataclass
class Handler:
    runs: int = 0
    fail_with: BaseException | None = None
    release: asyncio.Event = field(default_factory=asyncio.Event)
    started: asyncio.Event = field(default_factory=asyncio.Event)
    wait: bool = False

    async def __call__(self) -> Outcome:
        self.runs += 1
        self.started.set()
        if self.wait:
            await self.release.wait()
        if self.fail_with is not None:
            raise self.fail_with
        return status.HTTP_201_CREATED, {"created": self.runs}


@dataclass
class Harness:
    client: httpx.AsyncClient
    handler: Handler

    async def post(self, key: str | None, body: str = '{"n": 1}') -> httpx.Response:
        headers = {"Content-Type": "application/json"}
        if key is not None:
            headers[IDEMPOTENCY_HEADER] = key
        return await self.client.post("/things", content=body, headers=headers)


@pytest.fixture
async def harness(app_engine: AsyncEngine) -> AsyncIterator[Harness]:
    handler = Handler()
    context = TenantContext(ActorRole.BUYER, Uuid7Source(SystemClock()).new_id())
    app = FastAPI()
    app.state.idempotency = IdempotencyGate(SqlUnitOfWorkFactory(app_engine), SystemClock())
    register_error_handlers(app)

    @app.post("/things")
    async def create(request: Request) -> Response:
        return await idempotent(request, context, SCOPE, handler)

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield Harness(client, handler)


async def test_a_missing_or_invalid_key_is_refused_before_anything_runs(harness: Harness) -> None:
    missing = await harness.post(None)
    too_long = await harness.post("k" * 256)
    assert (missing.status_code, missing.json()["error"]["code"]) == (
        400,
        "idempotency_key_required",
    )
    assert (too_long.status_code, too_long.json()["error"]["code"]) == (
        400,
        "invalid_idempotency_key",
    )
    assert harness.handler.runs == 0


async def test_a_retry_replays_the_stored_response(harness: Harness) -> None:
    first = await harness.post("order-1")
    again = await harness.post("order-1")
    assert (first.status_code, first.json()) == (201, {"created": 1})
    assert (again.status_code, again.json()) == (201, {"created": 1})
    assert "idempotent-replayed" not in first.headers
    assert again.headers["idempotent-replayed"] == "true"
    assert harness.handler.runs == 1


async def test_the_same_key_with_a_different_body_is_refused(harness: Harness) -> None:
    await harness.post("order-2")
    reused = await harness.post("order-2", body='{"n": 2}')
    assert (reused.status_code, reused.json()["error"]["code"]) == (422, "idempotency_key_reused")
    assert harness.handler.runs == 1


async def test_a_retry_while_the_first_is_running_is_a_conflict(harness: Harness) -> None:
    harness.handler.wait = True
    first = asyncio.create_task(harness.post("order-3"))
    await harness.handler.started.wait()
    second = await harness.post("order-3")
    harness.handler.release.set()
    assert (second.status_code, second.json()["error"]["code"]) == (409, "request_in_progress")
    assert (await first).status_code == 201
    assert harness.handler.runs == 1


async def test_a_business_refusal_is_stored_and_replayed(harness: Harness) -> None:
    harness.handler.fail_with = ApiError(409, "out_of_stock", "not enough stock")
    first = await harness.post("order-4")
    again = await harness.post("order-4")
    assert (first.status_code, first.json()["error"]["code"]) == (409, "out_of_stock")
    assert (again.status_code, again.json()["error"]["code"]) == (409, "out_of_stock")
    assert again.headers["idempotent-replayed"] == "true"
    assert harness.handler.runs == 1


async def test_an_unexpected_failure_releases_the_key_for_a_retry(harness: Harness) -> None:
    harness.handler.fail_with = RuntimeError("crash")
    failed = await harness.post("order-5")
    harness.handler.fail_with = None
    retried = await harness.post("order-5")
    assert failed.status_code == 500
    assert (retried.status_code, retried.json()) == (201, {"created": 2})
    assert harness.handler.runs == 2

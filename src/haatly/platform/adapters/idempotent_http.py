import json
from collections.abc import Awaitable, Callable

from fastapi import Request, Response, status
from fastapi.encoders import jsonable_encoder

from haatly.platform.adapters.http import ApiError, error_body
from haatly.platform.app.idempotency import IdempotencyGate, InvalidIdempotencyKeyError
from haatly.platform.domain.idempotency import (
    BodyMismatch,
    InFlight,
    Replay,
    StoredResponse,
)
from haatly.platform.domain.tenancy import TenantContext

IDEMPOTENCY_HEADER = "Idempotency-Key"
REPLAYED_HEADER = "Idempotent-Replayed"
JSON = "application/json"

type Outcome = tuple[int, object]


def gate_of(request: Request) -> IdempotencyGate:
    gate: IdempotencyGate = request.app.state.idempotency
    return gate


def key_of(request: Request) -> str:
    key = request.headers.get(IDEMPOTENCY_HEADER)
    if key is None:
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            "idempotency_key_required",
            f"send an {IDEMPOTENCY_HEADER} header",
        )
    return key


def stored(response: StoredResponse, replayed: bool) -> Response:
    headers = {REPLAYED_HEADER: "true"} if replayed else None
    return Response(response.body, response.status, headers=headers, media_type=JSON)


async def decide(request: Request, context: TenantContext, scope: str) -> Response | None:
    key = key_of(request)
    try:
        decision = await gate_of(request).begin(context, scope, key, await request.body())
    except InvalidIdempotencyKeyError as error:
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            "invalid_idempotency_key",
            f"{IDEMPOTENCY_HEADER} must be 1 to 255 printable characters",
        ) from error
    if isinstance(decision, Replay):
        return stored(decision.response, replayed=True)
    if isinstance(decision, InFlight):
        raise ApiError(status.HTTP_409_CONFLICT, "request_in_progress", "this request is running")
    if isinstance(decision, BodyMismatch):
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "idempotency_key_reused",
            f"this {IDEMPOTENCY_HEADER} was used with a different request",
        )
    return None


async def idempotent(
    request: Request,
    context: TenantContext,
    scope: str,
    run: Callable[[], Awaitable[Outcome]],
) -> Response:
    replay = await decide(request, context, scope)
    if replay is not None:
        return replay
    gate, key = gate_of(request), key_of(request)
    try:
        code, payload = await run()
    except ApiError as error:
        body = json.dumps(error_body(request, error.code, error.message))
        await gate.complete(context, scope, key, StoredResponse(error.status, body))
        raise
    except BaseException:
        await gate.abandon(context, scope, key)
        raise
    response = StoredResponse(code, json.dumps(jsonable_encoder(payload)))
    await gate.complete(context, scope, key, response)
    return stored(response, replayed=False)

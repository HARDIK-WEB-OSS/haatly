import secrets
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi import Request

from haatly.identity.public import SESSION_COOKIE
from haatly.platform.public import IDEMPOTENCY_HEADER

API = "/v1"
PAGE_LIMIT = 100
EVERY_LIMIT = 1000


class ApiFailure(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"{status} {code}")
        self.status = status
        self.code = code
        self.message = message


def failure_of(response: httpx.Response) -> ApiFailure:
    try:
        error = response.json().get("error", {})
    except ValueError:
        error = {}
    if not isinstance(error, dict):
        error = {}
    code = str(error.get("code", "error"))
    if response.status_code == httpx.codes.UNPROCESSABLE_ENTITY and code == "error":
        code = "validation_error"
    return ApiFailure(response.status_code, code, str(error.get("message", "")))


@dataclass(frozen=True)
class Sent:
    json: Any = None
    params: Any = None
    content: bytes | None = None
    content_type: str | None = None
    idempotency: str | None = None


@dataclass
class Internal:
    request: Request
    origin: str
    set_cookies: list[str] = field(default_factory=list)
    client: httpx.AsyncClient | None = None

    def open(self) -> httpx.AsyncClient:
        if self.client is None:
            peer = self.request.client
            address = (peer.host, peer.port) if peer is not None else ("127.0.0.1", 0)
            transport = httpx.ASGITransport(app=self.request.app, client=address)
            self.client = httpx.AsyncClient(transport=transport, base_url=self.origin)
        return self.client

    def headers(self, idempotency: str | None) -> dict[str, str]:
        sent = {"Origin": self.origin, "Accept": "application/json"}
        request_id = getattr(self.request.state, "request_id", None)
        if request_id:
            sent["X-Request-Id"] = str(request_id)
        session = self.request.cookies.get(SESSION_COOKIE)
        if session:
            sent["Cookie"] = f"{SESSION_COOKIE}={session}"
        if idempotency is not None:
            sent[IDEMPOTENCY_HEADER] = idempotency
        return sent

    async def send(self, method: str, path: str, sent: "Sent | None" = None) -> httpx.Response:
        sent = sent or Sent()
        headers = self.headers(sent.idempotency)
        if sent.content_type is not None:
            headers["Content-Type"] = sent.content_type
        response = await self.open().request(
            method,
            API + path,
            json=sent.json,
            params=sent.params,
            content=sent.content,
            headers=headers,
        )
        self.set_cookies += response.headers.get_list("set-cookie")
        return response

    async def get(self, path: str, params: Any = None) -> Any:
        response = await self.send("GET", path, Sent(params=params))
        if not response.is_success:
            raise failure_of(response)
        return response.json()

    async def every(self, path: str, params: Any = None) -> list[Any]:
        wanted = {**(params or {}), "limit": PAGE_LIMIT}
        items: list[Any] = []
        while True:
            page = await self.get(path, wanted)
            items += page["items"]
            if page.get("next") is None or len(items) >= EVERY_LIMIT:
                return items[:EVERY_LIMIT]
            wanted = {**wanted, "after": page["next"]}

    async def every_or_none(self, path: str, params: Any = None) -> list[Any]:
        try:
            return await self.every(path, params)
        except ApiFailure:
            return []

    async def maybe(self, path: str, params: Any = None) -> Any:
        response = await self.send("GET", path, Sent(params=params))
        return response.json() if response.is_success else None

    async def write(
        self, method: str, path: str, json: Any = None, *, key: str | None = None
    ) -> Any:
        sent = Sent(json=json, idempotency=key or secrets.token_hex(16))
        response = await self.send(method, path, sent)
        if not response.is_success:
            raise failure_of(response)
        if response.status_code == httpx.codes.NO_CONTENT or not response.content:
            return None
        return response.json()

    async def close(self) -> None:
        if self.client is not None:
            await self.client.aclose()

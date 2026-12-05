import asyncio
import hashlib
import hmac
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Self
from urllib.parse import quote
from xml.etree import ElementTree

import httpx
from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from haatly.platform.domain.objects import ObjectNotFoundError, ObjectStore, ObjectStoreError

EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
PRODUCTION_LIKE = frozenset({"staging", "production"})


class ObjectStoreKind(StrEnum):
    MEMORY = "memory"
    S3 = "s3"


class InsecureObjectStoreSettingsError(ValueError):
    pass


class ObjectStoreSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="HAATLY_", env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    environment: str = "development"
    object_store: ObjectStoreKind = ObjectStoreKind.MEMORY
    s3_endpoint: str = "http://127.0.0.1:58333"
    s3_region: str = "us-east-1"
    s3_bucket: str = "haatly-media"
    s3_access_key: str = ""
    s3_secret_key: SecretStr = SecretStr("")
    s3_timeout_seconds: float = 10.0

    @model_validator(mode="after")
    def refuse_memory_in_production(self) -> Self:
        if self.environment not in PRODUCTION_LIKE:
            return self
        if self.object_store is not ObjectStoreKind.S3:
            raise InsecureObjectStoreSettingsError("production must store images in S3")
        if not (self.s3_access_key and self.s3_secret_key.get_secret_value()):
            raise InsecureObjectStoreSettingsError(
                "production needs HAATLY_S3_ACCESS_KEY and HAATLY_S3_SECRET_KEY"
            )
        return self


@dataclass
class MemoryObjectStore:
    objects: dict[str, tuple[bytes, str]] = field(default_factory=dict)
    failing: bool = False

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        self.check()
        self.objects[key] = (data, content_type)

    async def get(self, key: str) -> bytes:
        self.check()
        if key not in self.objects:
            raise ObjectNotFoundError(key)
        return self.objects[key][0]

    async def delete(self, key: str) -> None:
        self.check()
        self.objects.pop(key, None)

    def check(self) -> None:
        if self.failing:
            raise ObjectStoreError("unavailable")


def hmac_sha256(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


@dataclass(frozen=True)
class Unsigned:
    method: str
    host: str
    path: str
    payload_hash: str
    query: str = ""


def canonical_query(params: dict[str, str]) -> str:
    return "&".join(
        f"{quote(key, safe='-_.~')}={quote(value, safe='-_.~')}"
        for key, value in sorted(params.items())
    )


@dataclass(frozen=True)
class SigV4:
    access_key: str
    secret_key: str
    region: str

    def signing_key(self, day: str) -> bytes:
        key = hmac_sha256(("AWS4" + self.secret_key).encode("utf-8"), day)
        for part in (self.region, "s3", "aws4_request"):
            key = hmac_sha256(key, part)
        return key

    def headers(self, request: "Unsigned", now: datetime) -> dict[str, str]:
        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        day = stamp[:8]
        signed = "host;x-amz-content-sha256;x-amz-date"
        payload_hash = request.payload_hash
        canonical = "\n".join(
            (
                request.method,
                request.path,
                request.query,
                f"host:{request.host}\nx-amz-content-sha256:{payload_hash}\nx-amz-date:{stamp}\n",
                signed,
                payload_hash,
            )
        )
        scope = f"{day}/{self.region}/s3/aws4_request"
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        to_sign = f"AWS4-HMAC-SHA256\n{stamp}\n{scope}\n{digest}"
        signature = hmac.new(
            self.signing_key(day), to_sign.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return {
            "x-amz-date": stamp,
            "x-amz-content-sha256": payload_hash,
            "Authorization": (
                f"AWS4-HMAC-SHA256 Credential={self.access_key}/{scope}, "
                f"SignedHeaders={signed}, Signature={signature}"
            ),
        }


@dataclass(frozen=True)
class S3ObjectStore:
    client: httpx.AsyncClient
    bucket: str
    signer: SigV4

    def path(self, key: str) -> str:
        bucket = "/" + quote(self.bucket, safe="")
        return bucket + "/" + quote(key, safe="/-_.~") if key else bucket

    async def send(
        self, method: str, key: str, data: bytes = b"", content_type: str | None = None
    ) -> httpx.Response:
        return await self.signed(method, key, data, content_type, {})

    async def signed(
        self,
        method: str,
        key: str,
        data: bytes,
        content_type: str | None,
        params: dict[str, str],
    ) -> httpx.Response:
        path = self.path(key)
        payload_hash = hashlib.sha256(data).hexdigest() if data else EMPTY_SHA256
        host = self.client.base_url.netloc.decode("ascii")
        query = canonical_query(params)
        unsigned = Unsigned(method, host, path, payload_hash, query)
        headers = self.signer.headers(unsigned, datetime.now(UTC))
        if content_type is not None:
            headers["Content-Type"] = content_type
        url = f"{path}?{query}" if query else path
        try:
            return await self.client.request(method, url, content=data, headers=headers)
        except httpx.HTTPError as error:
            raise ObjectStoreError(type(error).__name__) from error

    async def keys(self, prefix: str) -> list[str]:
        found: list[str] = []
        token = ""
        while True:
            params = {"list-type": "2", "prefix": prefix}
            if token:
                params["continuation-token"] = token
            response = await self.signed("GET", "", b"", None, params)
            if response.status_code != httpx.codes.OK:
                raise ObjectStoreError(f"list_{response.status_code}")
            page = ElementTree.fromstring(response.content)  # noqa: S314
            found += [node.text or "" for node in page.iter() if node.tag.endswith("}Key")]
            next_token = next(
                (n.text for n in page.iter() if n.tag.endswith("}NextContinuationToken")), None
            )
            if not next_token:
                return found
            token = next_token

    async def ensure_bucket(self) -> None:
        response = await self.send("PUT", "")
        if response.status_code not in {httpx.codes.OK, httpx.codes.CONFLICT}:
            raise ObjectStoreError(f"bucket_{response.status_code}")

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        response = await self.send("PUT", key, data, content_type)
        if response.status_code != httpx.codes.OK:
            raise ObjectStoreError(f"put_{response.status_code}")

    async def get(self, key: str) -> bytes:
        response = await self.send("GET", key)
        if response.status_code == httpx.codes.NOT_FOUND:
            raise ObjectNotFoundError(key)
        if response.status_code != httpx.codes.OK:
            raise ObjectStoreError(f"get_{response.status_code}")
        return response.content

    async def delete(self, key: str) -> None:
        response = await self.send("DELETE", key)
        if response.status_code not in {httpx.codes.NO_CONTENT, httpx.codes.OK}:
            raise ObjectStoreError(f"delete_{response.status_code}")


@asynccontextmanager
async def open_object_store(
    settings: ObjectStoreSettings, given: ObjectStore | None = None
) -> AsyncIterator[ObjectStore]:
    if given is not None:
        yield given
        return
    if settings.object_store is ObjectStoreKind.MEMORY:
        yield MemoryObjectStore()
        return
    signer = SigV4(
        settings.s3_access_key, settings.s3_secret_key.get_secret_value(), settings.s3_region
    )
    timeout = httpx.Timeout(settings.s3_timeout_seconds)
    async with httpx.AsyncClient(base_url=settings.s3_endpoint, timeout=timeout) as client:
        yield S3ObjectStore(client, settings.s3_bucket, signer)


async def ensure_bucket(settings: ObjectStoreSettings, attempts: int, pause: float) -> None:
    for attempt in range(attempts):
        try:
            async with open_object_store(settings) as store:
                if isinstance(store, S3ObjectStore):
                    await store.ensure_bucket()
        except ObjectStoreError:
            if attempt == attempts - 1:
                raise
            await asyncio.sleep(pause)
        else:
            return


def make_bucket() -> None:
    asyncio.run(ensure_bucket(ObjectStoreSettings(), attempts=30, pause=1.0))

from typing import Protocol


class ObjectNotFoundError(LookupError):
    pass


class ObjectStoreError(RuntimeError):
    pass


class ObjectStore(Protocol):
    async def put(self, key: str, data: bytes, content_type: str) -> None: ...

    async def get(self, key: str) -> bytes: ...

    async def delete(self, key: str) -> None: ...

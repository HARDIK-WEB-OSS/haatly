import asyncio
import os
import sys
from collections.abc import Awaitable, Callable, Sequence

from haatly.platform.adapters.object_store import (
    ObjectStoreKind,
    ObjectStoreSettings,
    S3ObjectStore,
    ensure_bucket,
    open_object_store,
)

USAGE = "usage: haatly-objects put KEY | get KEY | latest PREFIX | prune PREFIX KEEP"


def backup_settings() -> ObjectStoreSettings:
    settings = ObjectStoreSettings()
    bucket = os.environ.get("HAATLY_BACKUP_BUCKET", "haatly-backups")
    return settings.model_copy(update={"s3_bucket": bucket, "object_store": ObjectStoreKind.S3})


async def put(store: S3ObjectStore, key: str) -> int:
    await store.put(key, sys.stdin.buffer.read(), "application/octet-stream")
    return 0


async def get(store: S3ObjectStore, key: str) -> int:
    sys.stdout.buffer.write(await store.get(key))
    return 0


async def latest(store: S3ObjectStore, prefix: str) -> int:
    keys = sorted(await store.keys(prefix))
    if not keys:
        return 1
    print(keys[-1])
    return 0


async def prune(store: S3ObjectStore, prefix: str, keep: str) -> int:
    if not keep.isdigit():
        return 2
    keys = sorted(await store.keys(prefix))
    for key in keys[: max(0, len(keys) - int(keep))]:
        await store.delete(key)
    return 0


COMMANDS: dict[tuple[str, int], Callable[..., Awaitable[int]]] = {
    ("put", 1): put,
    ("get", 1): get,
    ("latest", 1): latest,
    ("prune", 2): prune,
}


async def run(arguments: Sequence[str]) -> int:
    command, *rest = arguments
    handler = COMMANDS.get((command, len(rest)))
    if handler is None:
        print(USAGE, file=sys.stderr)
        return 2
    settings = backup_settings()
    await ensure_bucket(settings, attempts=5, pause=1.0)
    async with open_object_store(settings) as store:
        if not isinstance(store, S3ObjectStore):
            return 2
        return await handler(store, *rest)


def main() -> None:
    if len(sys.argv) < 2:
        print(USAGE, file=sys.stderr)
        sys.exit(2)
    sys.exit(asyncio.run(run(sys.argv[1:])))

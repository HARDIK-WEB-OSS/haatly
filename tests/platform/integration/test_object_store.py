import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from haatly.platform.public import (
    MemoryObjectStore,
    ObjectNotFoundError,
    ObjectStoreError,
    ObjectStoreKind,
    ObjectStoreSettings,
    S3ObjectStore,
    ensure_bucket,
    open_object_store,
)

pytestmark = pytest.mark.anyio
SEAWEEDFS_IMAGE = "chrislusf/seaweedfs:4.54"
ACCESS = "haatly-test"
SECRET = "haatly-test-secret"
BUCKET = "haatly-media"


def seaweed_config(tmp: Path) -> Path:
    identity = {
        "name": "haatly",
        "credentials": [{"accessKey": ACCESS, "secretKey": SECRET}],
        "actions": ["Admin", "Read", "Write", "List", "Tagging"],
    }
    config = tmp / "s3.json"
    config.write_text(json.dumps({"identities": [identity]}), encoding="utf-8")
    return config


@pytest.fixture(scope="module")
def s3_endpoint(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    config = seaweed_config(tmp_path_factory.mktemp("seaweedfs"))
    container = (
        DockerContainer(SEAWEEDFS_IMAGE)
        .with_command(
            "server -dir=/data -s3 -s3.port=8333 -s3.config=/etc/seaweedfs/s3.json "
            "-master.volumeSizeLimitMB=64 -volume.max=4"
        )
        .with_volume_mapping(str(config), "/etc/seaweedfs/s3.json")
        .with_exposed_ports(8333)
        .waiting_for(LogMessageWaitStrategy("Start Seaweed S3 API Server"))
    )
    with container:
        host = container.get_container_host_ip()
        yield f"http://{host}:{container.get_exposed_port(8333)}"


def settings_for(endpoint: str, secret: str = SECRET) -> ObjectStoreSettings:
    return ObjectStoreSettings(
        _env_file=None,
        object_store=ObjectStoreKind.S3,
        s3_endpoint=endpoint,
        s3_access_key=ACCESS,
        s3_secret_key=SecretStr(secret),
        s3_bucket=BUCKET,
    )


@pytest.fixture
async def bucket(s3_endpoint: str) -> str:
    await ensure_bucket(settings_for(s3_endpoint), attempts=10, pause=0.5)
    await ensure_bucket(settings_for(s3_endpoint), attempts=1, pause=0)
    return s3_endpoint


async def test_s3_round_trip_against_seaweedfs(bucket: str) -> None:
    async with open_object_store(settings_for(bucket)) as store:
        assert isinstance(store, S3ObjectStore)
        key = "products/k ey+/320.webp"
        await store.put(key, b"RIFF-data", "image/webp")
        assert await store.get(key) == b"RIFF-data"
        await store.delete(key)
        await store.delete(key)
        with pytest.raises(ObjectNotFoundError):
            await store.get(key)


async def test_s3_refuses_a_wrong_secret(bucket: str) -> None:
    async with open_object_store(settings_for(bucket, "not-the-secret")) as store:
        with pytest.raises(ObjectStoreError):
            await store.put("x/320.webp", b"x", "image/webp")
        with pytest.raises(ObjectStoreError):
            await store.get("x/320.webp")
        with pytest.raises(ObjectStoreError):
            await store.delete("x/320.webp")


async def test_s3_unreachable_is_a_store_error() -> None:
    with pytest.raises(ObjectStoreError):
        await ensure_bucket(settings_for("http://127.0.0.1:9"), attempts=2, pause=0)
    await ensure_bucket(ObjectStoreSettings(_env_file=None), attempts=1, pause=0)
    async with open_object_store(settings_for("http://127.0.0.1:9")) as store:
        with pytest.raises(ObjectStoreError):
            await store.get("x/320.webp")


async def test_memory_store_and_production_guard() -> None:
    given = MemoryObjectStore()
    async with open_object_store(ObjectStoreSettings(_env_file=None), given) as store:
        assert store is given
    async with open_object_store(ObjectStoreSettings(_env_file=None)) as store:
        assert isinstance(store, MemoryObjectStore)
        with pytest.raises(ObjectNotFoundError):
            await store.get("missing")
        given.failing = True
        with pytest.raises(ObjectStoreError):
            await given.put("k", b"", "image/webp")
    for environment in ("staging", "production"):
        with pytest.raises(ValidationError):
            ObjectStoreSettings(_env_file=None, environment=environment)
        with pytest.raises(ValidationError):
            ObjectStoreSettings(
                _env_file=None, environment=environment, object_store=ObjectStoreKind.S3
            )
        ObjectStoreSettings(
            _env_file=None,
            environment=environment,
            object_store=ObjectStoreKind.S3,
            s3_access_key=ACCESS,
            s3_secret_key=SecretStr(SECRET),
        )

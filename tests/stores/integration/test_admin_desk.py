import pytest

from haatly.stores.public import StoreStatus
from tests.world import Api, Seeder

pytestmark = pytest.mark.anyio


async def test_admins_read_the_audit_log_newest_first(api: Api, seeder: Seeder) -> None:
    admin = await seeder.user("admin", admin=True)
    owner = await seeder.user("owner")
    store = await seeder.store(owner, StoreStatus.PENDING, published=False)
    for action in ("approve", "suspend", "reinstate"):
        done = await api.call("POST", f"/v1/admin/stores/{store.id}/{action}", token=admin.token)
        assert done.status_code == 200, done.text
    rows = (await api.call("GET", "/v1/admin/audit", token=admin.token)).json()
    actions = [row["action"] for row in rows[:3]]
    assert actions == ["store.reinstate", "store.suspend", "store.approve"]
    last = rows[0]
    at = last["occurred_at"].replace("+", "%2B")
    older = await api.call(
        "GET", f"/v1/admin/audit?before_at={at}&before_id={last['id']}", token=admin.token
    )
    assert [row["id"] for row in older.json()][:2] == [rows[1]["id"], rows[2]["id"]]
    for actor in (owner,):
        assert (await api.call("GET", "/v1/admin/audit", token=actor.token)).status_code == 403
    assert (await api.call("GET", "/v1/admin/audit")).status_code == 401


async def test_admins_look_up_a_user_and_the_lookup_is_audited(api: Api, seeder: Seeder) -> None:
    admin = await seeder.user("admin", admin=True)
    owner = await seeder.user("owner")
    store = await seeder.store(owner, StoreStatus.ACTIVE, published=True)
    assert owner.email is not None
    found = await api.call("GET", f"/v1/admin/users?email={owner.email.upper()}", token=admin.token)
    assert found.status_code == 200
    assert (found.json()["id"], found.json()["store_id"]) == (str(owner.user_id), str(store.id))
    missing = await api.call("GET", "/v1/admin/users?email=nobody@example.test", token=admin.token)
    assert missing.status_code == 404
    rows = (await api.call("GET", "/v1/admin/audit", token=admin.token)).json()
    assert rows[0]["action"] == "identity.user_looked_up"
    assert rows[0]["subject_id"] == str(owner.user_id)
    refused = await api.call("GET", f"/v1/admin/users?email={owner.email}", token=owner.token)
    assert refused.status_code == 403

from collections.abc import Sequence

from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ADMIN = "platform.actor_role() = 'admin'"
POLICIES = (
    ("jobs_admin_dead_read", "platform.jobs", f"{ADMIN} AND status = 'dead'"),
    (
        "webhook_inbox_admin_dead_read",
        "payments.webhook_inbox",
        f"{ADMIN} AND status = 'dead_lettered'",
    ),
)
REVIVE = """
CREATE FUNCTION platform.revive_dead_job(target uuid, revived_at timestamptz) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    caller text := current_setting('app.role', true);
    changed integer;
BEGIN
    IF coalesce(caller, '') NOT IN ('admin', 'system') THEN
        RAISE EXCEPTION 'only an admin may revive a job' USING ERRCODE = 'insufficient_privilege';
    END IF;
    PERFORM set_config('app.role', 'system', true);
    UPDATE platform.jobs
    SET status = 'queued', attempts = 0, run_after = revived_at, updated_at = revived_at
    WHERE id = target AND status = 'dead';
    GET DIAGNOSTICS changed = ROW_COUNT;
    PERFORM set_config('app.role', caller, true);
    RETURN changed = 1;
END
$$
"""


def upgrade() -> None:
    for name, table, using in POLICIES:
        op.execute(f"CREATE POLICY {name} ON {table} FOR SELECT USING ({using})")
    op.execute(REVIVE)
    op.execute("REVOKE ALL ON FUNCTION platform.revive_dead_job(uuid, timestamptz) FROM PUBLIC")
    op.execute(
        "GRANT EXECUTE ON FUNCTION platform.revive_dead_job(uuid, timestamptz) "
        "TO haatly_app, haatly_ops"
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION platform.revive_dead_job(uuid, timestamptz)")
    for name, table, _ in POLICIES:
        op.execute(f"DROP POLICY {name} ON {table}")

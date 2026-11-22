from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FEE_GUARD = """
CREATE FUNCTION stores.guard_platform_fee() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.platform_fee_bps IS DISTINCT FROM OLD.platform_fee_bps
       AND platform.actor_role() NOT IN ('admin', 'system') THEN
        RAISE EXCEPTION 'only an admin may change the platform fee'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END
$$
"""

CHECKOUT_FEE = """
CREATE FUNCTION stores.checkout_fee_bps(target uuid) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    caller text := current_setting('app.role', true);
    answer integer;
BEGIN
    PERFORM set_config('app.role', 'system', true);
    SELECT platform_fee_bps FROM stores.stores
    WHERE id = target AND status = 'active' AND is_published INTO answer;
    PERFORM set_config('app.role', coalesce(caller, ''), true);
    RETURN answer;
END
$$
"""

UPDATABLE = "name, description, status, is_published, price_visibility, updated_at"


def upgrade() -> None:
    op.add_column(
        "stores",
        sa.Column("platform_fee_bps", sa.Integer(), server_default="0", nullable=False),
        schema="stores",
    )
    op.create_check_constraint(
        op.f("ck_stores_platform_fee_bps_in_range"),
        "stores",
        "platform_fee_bps BETWEEN 0 AND 10000",
        schema="stores",
    )
    op.execute(f"GRANT UPDATE ({UPDATABLE}, platform_fee_bps) ON stores.stores TO haatly_app")
    op.execute(FEE_GUARD)
    op.execute(
        "CREATE TRIGGER stores_platform_fee_guard BEFORE UPDATE ON stores.stores "
        "FOR EACH ROW EXECUTE FUNCTION stores.guard_platform_fee()"
    )
    op.execute(CHECKOUT_FEE)
    op.execute("REVOKE ALL ON FUNCTION stores.checkout_fee_bps(uuid) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION stores.checkout_fee_bps(uuid) TO haatly_app, haatly_ops")


def downgrade() -> None:
    op.execute("DROP FUNCTION stores.checkout_fee_bps(uuid)")
    op.execute("DROP TRIGGER stores_platform_fee_guard ON stores.stores")
    op.execute("DROP FUNCTION stores.guard_platform_fee()")
    op.execute("REVOKE UPDATE (platform_fee_bps) ON stores.stores FROM haatly_app")
    op.drop_constraint("ck_stores_platform_fee_bps_in_range", "stores", schema="stores")
    op.drop_column("stores", "platform_fee_bps", schema="stores")

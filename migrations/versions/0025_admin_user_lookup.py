from collections.abc import Sequence

from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "CREATE POLICY users_admin_read ON identity.users FOR SELECT "
        "USING (platform.actor_role() = 'admin')"
    )


def downgrade() -> None:
    op.execute("DROP POLICY users_admin_read ON identity.users")

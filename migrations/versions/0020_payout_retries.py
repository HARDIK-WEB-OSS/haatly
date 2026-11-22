from collections.abc import Sequence

from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("pk_payout_items", "payout_items", schema="payouts")
    op.create_primary_key(
        op.f("pk_payout_items"), "payout_items", ["order_id", "payout_id"], schema="payouts"
    )
    op.create_index("ix_payout_items_order_id", "payout_items", ["order_id"], schema="payouts")


def downgrade() -> None:
    op.drop_index("ix_payout_items_order_id", "payout_items", schema="payouts")
    op.drop_constraint("pk_payout_items", "payout_items", schema="payouts")
    op.create_primary_key(op.f("pk_payout_items"), "payout_items", ["order_id"], schema="payouts")

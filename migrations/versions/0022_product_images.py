from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SYSTEM = "platform.actor_role() = 'system'"
SELLER = "store_id = platform.actor_store_id() AND platform.actor_role() = 'seller'"
READABLE = """
product_images.status = 'ready'
AND EXISTS (
    SELECT 1 FROM catalog.products AS shown
    WHERE shown.store_id = product_images.store_id AND shown.id = product_images.product_id
)
"""


def create_table() -> None:
    op.create_table(
        "product_images",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("store_id", sa.UUID(), nullable=False),
        sa.Column("product_id", sa.UUID(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("uploaded_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('uploading', 'ready', 'deleting')",
            name=op.f("ck_product_images_status_known"),
        ),
        sa.CheckConstraint(
            "position >= 0 AND width > 0 AND height > 0",
            name=op.f("ck_product_images_dimensions_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["store_id", "product_id"],
            ["catalog.products.store_id", "catalog.products.id"],
            name=op.f("fk_product_images_store_id_products"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_product_images")),
        sa.UniqueConstraint("key", name=op.f("uq_product_images_key")),
        schema="catalog",
    )
    op.create_index(
        "ix_product_images_product_id",
        "product_images",
        ["product_id", "position"],
        schema="catalog",
    )


def upgrade() -> None:
    create_table()
    op.execute("ALTER TABLE catalog.product_images ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE catalog.product_images FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY product_images_system ON catalog.product_images FOR ALL "
        f"USING ({SYSTEM}) WITH CHECK ({SYSTEM})"
    )
    op.execute(
        "CREATE POLICY product_images_seller ON catalog.product_images FOR ALL "
        f"USING ({SELLER}) WITH CHECK ({SELLER})"
    )
    op.execute(
        "CREATE POLICY product_images_storefront ON catalog.product_images FOR SELECT "
        f"USING ({READABLE})"
    )
    op.execute("REVOKE UPDATE ON catalog.product_images FROM haatly_app")
    op.execute(
        "GRANT UPDATE (status, position, updated_at) ON catalog.product_images TO haatly_app"
    )


def downgrade() -> None:
    op.drop_table("product_images", schema="catalog")

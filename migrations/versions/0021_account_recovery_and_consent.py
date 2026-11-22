from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

IS_SYSTEM = "platform.actor_role() = 'system'"
ANONYMISE = """
CREATE FUNCTION identity.anonymise_user(target uuid, replacement_hash text, at timestamptz)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    caller text := current_setting('app.role', true);
    changed integer;
BEGIN
    IF current_setting('app.user_id', true) IS DISTINCT FROM target::text THEN
        RAISE EXCEPTION 'only the user may delete their account'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    PERFORM set_config('app.role', 'system', true);
    UPDATE identity.users
    SET email = 'deleted-' || id::text || '@deleted.invalid',
        password_hash = replacement_hash,
        deleted_at = at
    WHERE id = target AND deleted_at IS NULL;
    GET DIAGNOSTICS changed = ROW_COUNT;
    DELETE FROM identity.sessions WHERE user_id = target;
    DELETE FROM identity.email_tokens WHERE user_id = target;
    PERFORM set_config('app.role', coalesce(caller, ''), true);
    RETURN changed = 1;
END
$$
"""


def upgrade() -> None:
    for column in (
        sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consent_version", sa.Text(), nullable=True),
        sa.Column("consent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    ):
        op.add_column("users", column, schema="identity")
    op.execute("GRANT UPDATE (email_verified_at) ON identity.users TO haatly_app")
    op.create_table(
        "email_tokens",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "purpose IN ('verify', 'reset')", name=op.f("ck_email_tokens_purpose_known")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["identity.users.id"], name=op.f("fk_email_tokens_user_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_email_tokens")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_email_tokens_token_hash")),
        schema="identity",
    )
    op.create_index("ix_email_tokens_user_id", "email_tokens", ["user_id"], schema="identity")
    op.execute("ALTER TABLE identity.email_tokens ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE identity.email_tokens FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY email_tokens_system ON identity.email_tokens FOR ALL "
        f"USING ({IS_SYSTEM}) WITH CHECK ({IS_SYSTEM})"
    )
    op.execute(ANONYMISE)
    op.execute(
        "REVOKE ALL ON FUNCTION identity.anonymise_user(uuid, text, timestamptz) FROM PUBLIC"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION identity.anonymise_user(uuid, text, timestamptz) "
        "TO haatly_app, haatly_ops"
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION identity.anonymise_user(uuid, text, timestamptz)")
    op.drop_table("email_tokens", schema="identity")
    op.execute("REVOKE UPDATE (email_verified_at) ON identity.users FROM haatly_app")
    for column in ("deleted_at", "consent_at", "consent_version", "email_verified_at"):
        op.drop_column("users", column, schema="identity")

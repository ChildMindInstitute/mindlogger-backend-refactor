"""Revert MSA migrations

Undoes 49d5bb028673 (users.organization_name), 1cac75504b32 (MSA in token_purpose)
and ac36a0d2ad01 (user_legal_acceptances), in reverse order.

Revision ID: 0c77c7da5dc9
Revises: 8f3c2a1d4b6e
Create Date: 2026-12-08 09:56:55.138222

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy_utils import StringEncryptedType

# revision identifiers, used by Alembic.
revision = "0c77c7da5dc9"
down_revision = "8f3c2a1d4b6e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Revert each MSA migration."""

    # downgrade: 49d5bb028673 Add organization name to users
    op.drop_column("users", "organization_name")

    # downgrade: 1cac75504b32 add MSA to token_purpose enum
    op.execute(sa.text("ALTER TYPE token_purpose RENAME TO token_purpose_old"))
    op.execute(sa.text("CREATE TYPE token_purpose AS ENUM ('ACCESS', 'REFRESH', 'MFA', 'DOWNLOAD_RECOVERY_CODES')"))
    op.execute(
        sa.text("ALTER TABLE token_blacklist ALTER COLUMN type TYPE token_purpose USING type::text::token_purpose")
    )
    op.execute(sa.text("DROP TYPE token_purpose_old"))

    # downgrade: ac36a0d2ad01 create user_legal_acceptances table
    op.drop_index("ix_user_legal_acceptances_user_id_doc_type", table_name="user_legal_acceptances")
    op.drop_table("user_legal_acceptances")


def downgrade() -> None:
    """Restore each MSA migration."""

    # upgrade: ac36a0d2ad01 create user_legal_acceptances table
    op.create_table(
        "user_legal_acceptances",
        sa.Column("is_deleted", sa.Boolean(), nullable=True),
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("timezone('utc', now())"), nullable=True),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("timezone('utc', now())"), nullable=True),
        sa.Column("migrated_date", sa.DateTime(), nullable=True),
        sa.Column("migrated_updated", sa.DateTime(), nullable=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("doc_type", sa.String(length=50), nullable=False),
        sa.Column("version", sa.String(length=50), nullable=False),
        sa.Column("accepted_at", sa.DateTime(), nullable=False),
        sa.Column("source", sa.String(length=50), nullable=False),
        sa.Column("client_source", sa.String(length=50), nullable=True),
        sa.Column("ip_address", sa.Text(), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_user_legal_acceptances_user_id_users"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_legal_acceptances")),
    )
    op.create_index(
        "ix_user_legal_acceptances_user_id_doc_type", "user_legal_acceptances", ["user_id", "doc_type"], unique=False
    )

    # upgrade: 1cac75504b32 add MSA to token_purpose enum
    op.execute(sa.text("ALTER TYPE token_purpose ADD VALUE IF NOT EXISTS 'MSA'"))

    # upgrade: 49d5bb028673 Add organization name to users
    op.add_column("users", sa.Column("organization_name", StringEncryptedType(), nullable=True))

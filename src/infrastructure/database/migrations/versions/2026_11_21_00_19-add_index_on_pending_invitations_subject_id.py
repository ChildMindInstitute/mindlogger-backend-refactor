"""Add index on pending invitations subject_id

Revision ID: 1abd40667705
Revises: 49d5bb028673
Create Date: 2026-11-21 00:19:25.025644

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "1abd40667705"
down_revision = "49d5bb028673"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_invitations_pending_subject_id",
        "invitations",
        [sa.text("((meta ->> 'subject_id')::uuid)")],
        unique=False,
        postgresql_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    op.drop_index("ix_invitations_pending_subject_id", table_name="invitations")

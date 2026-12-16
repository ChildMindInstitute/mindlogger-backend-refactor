"""Add index on events (applet_id, user_id)

Revision ID: a991daa342d3
Revises: 1abd40667705
Create Date: 2026-12-15 11:04:04.887250

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "a991daa342d3"
down_revision = "1abd40667705"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_events_applet_id_user_id", "events", ["applet_id", "user_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_events_applet_id_user_id", table_name="events")

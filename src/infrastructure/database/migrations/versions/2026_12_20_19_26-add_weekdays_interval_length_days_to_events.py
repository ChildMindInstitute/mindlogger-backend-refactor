"""Add weekdays, interval and length_days to events

Revision ID: 88e3e6a0ca9a
Revises: a991daa342d3
Create Date: 2026-12-20 19:26:00.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "88e3e6a0ca9a"
down_revision = "a991daa342d3"
branch_labels = None
depends_on = None

# Both tables share _BaseEventSchema, so the columns go on both and the backfill runs on both.
TABLES = ("events", "event_histories")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(table, sa.Column("weekdays", postgresql.ARRAY(sa.SmallInteger()), nullable=True))
        op.add_column(table, sa.Column("interval", sa.SmallInteger(), server_default=sa.text("1"), nullable=False))
        op.add_column(table, sa.Column("length_days", sa.SmallInteger(), nullable=True))

        # Backfill from the existing columns so every row describes the same windows as before:
        # - length_days: an end time earlier than the start time closes the next day (1), anything else the same
        #   day (0). Equal times stay 0, a window that never opens, which is what the apps do with them today.
        #   ALWAYS has no window.
        # - weekdays: ISO weekdays (1 = Monday ... 7 = Sunday). WEEKLY repeats on the weekday of selected_date,
        #   WEEKDAYS on Monday to Friday. Every other type has none.
        op.execute(f"""
        UPDATE {table}
        SET length_days = CASE
                WHEN periodicity = 'ALWAYS' OR start_time IS NULL OR end_time IS NULL THEN NULL
                WHEN end_time < start_time THEN 1
                ELSE 0
            END,
            weekdays = CASE
                WHEN periodicity = 'WEEKLY' AND selected_date IS NOT NULL
                    THEN ARRAY[EXTRACT(ISODOW FROM selected_date)::smallint]
                WHEN periodicity = 'WEEKDAYS' THEN ARRAY[1, 2, 3, 4, 5]::smallint[]
                ELSE NULL
            END
        """)


def downgrade() -> None:
    for table in TABLES:
        op.drop_column(table, "length_days")
        op.drop_column(table, "interval")
        op.drop_column(table, "weekdays")

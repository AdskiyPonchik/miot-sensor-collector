"""latest_readings table; history indexes on the time of the measurement.

`/latest` and the WebSocket snapshot used to find the newest value of every
series with DISTINCT ON over the whole `readings` table, which gets slower with
every packet. They now read `latest_readings`, which the pipeline keeps up to
date. The old history index was on `received_at`, but the queries filter and
sort by `coalesce(measured_at, received_at)`, so Postgres could not use it for
the time; the new indexes are on that expression.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Time of a reading, the same expression as `TS` in miot_collector/repo.py,
# written as Postgres prints it back (as in models.py).
TS = "COALESCE(measured_at, received_at)"


def upgrade() -> None:
    op.create_table(
        "latest_readings",
        sa.Column("building", sa.Text(), nullable=False),
        sa.Column("node_id", sa.SmallInteger(), nullable=False),
        sa.Column("sensor", sa.Text(), nullable=False),
        sa.Column("quantity", sa.Text(), nullable=False),
        sa.Column("value", sa.Double(), nullable=False),
        sa.Column("unit", sa.Text(), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("building", "node_id", "sensor", "quantity"),
        sa.ForeignKeyConstraint(["building", "node_id"], ["nodes.building", "nodes.node_id"]),
    )
    # Fill it from the history once, by the rule of the old query: the newest
    # measurement wins, and of two with the same time the one stored last.
    op.execute(
        f"""
        INSERT INTO latest_readings (building, node_id, sensor, quantity, value, unit, ts)
        SELECT DISTINCT ON (building, node_id, sensor, quantity)
               building, node_id, sensor, quantity, value, unit, {TS}
        FROM readings
        ORDER BY building, node_id, sensor, quantity, {TS} DESC, id DESC
        """
    )

    op.drop_index("readings_node_q_time", table_name="readings")
    # One index per shape of the history query: with and without `quantity`.
    op.create_index(
        "readings_node_q_ts",
        "readings",
        ["building", "node_id", "quantity", sa.text(f"{TS} DESC"), sa.text("id DESC")],
    )
    op.create_index(
        "readings_node_ts",
        "readings",
        ["building", "node_id", sa.text(f"{TS} DESC"), sa.text("id DESC")],
    )


def downgrade() -> None:
    op.drop_index("readings_node_ts", table_name="readings")
    op.drop_index("readings_node_q_ts", table_name="readings")
    op.create_index(
        "readings_node_q_time",
        "readings",
        ["building", "node_id", "quantity", sa.text("received_at DESC")],
    )
    op.drop_table("latest_readings")

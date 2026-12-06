"""Initial schema: raw_messages, nodes, readings.

Revision ID: 0001
Revises:
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "raw_messages",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("path", sa.Text(), nullable=True),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("payload", postgresql.JSONB(), nullable=True),
        sa.Column("payload_text", sa.Text(), nullable=True),
        sa.Column("parse_status", sa.Text(), server_default=sa.text("'pending'"), nullable=False),
        sa.Column("parse_error", sa.Text(), nullable=True),
    )
    op.create_table(
        "nodes",
        sa.Column("building", sa.Text(), nullable=False),
        sa.Column("node_id", sa.SmallInteger(), nullable=False),
        sa.Column("room", sa.Text(), nullable=True),
        sa.Column("first_seen", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seq", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("building", "node_id"),
    )
    op.create_table(
        "readings",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("raw_id", sa.BigInteger(), sa.ForeignKey("raw_messages.id"), nullable=False),
        sa.Column("building", sa.Text(), nullable=False),
        sa.Column("node_id", sa.SmallInteger(), nullable=False),
        sa.Column("sensor", sa.Text(), nullable=False),
        sa.Column("quantity", sa.Text(), nullable=False),
        sa.Column("value", sa.Double(), nullable=False),
        sa.Column("unit", sa.Text(), nullable=False),
        sa.Column("measured_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("experiment_id", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["building", "node_id"], ["nodes.building", "nodes.node_id"]),
    )
    op.create_index(
        "readings_node_q_time",
        "readings",
        ["building", "node_id", "quantity", sa.text("received_at DESC")],
    )


def downgrade() -> None:
    op.drop_index("readings_node_q_time", table_name="readings")
    op.drop_table("readings")
    op.drop_table("nodes")
    op.drop_table("raw_messages")

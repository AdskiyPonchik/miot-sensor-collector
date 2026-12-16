"""node_id as text, so that sources other than the G29 boards fit.

A G29 node is identified by one byte from its EEPROM (0-255), which was stored
as SMALLINT. Building automation systems name their data points with text, and
future sources may do the same, so `node_id` becomes TEXT in `nodes`,
`readings` and `latest_readings`. Existing IDs keep their value: 18 becomes
"18". The foreign keys are dropped while the columns change type, the indexes
are rebuilt by Postgres.

The downgrade works only while every node_id is a number up to 32767; with
other IDs in the database it fails and changes nothing.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("nodes", "readings", "latest_readings")
FOREIGN_KEYS = {
    "readings": "readings_building_node_id_fkey",
    "latest_readings": "latest_readings_building_node_id_fkey",
}


def _drop_foreign_keys() -> None:
    for table, name in FOREIGN_KEYS.items():
        op.drop_constraint(name, table, type_="foreignkey")


def _create_foreign_keys() -> None:
    for table, name in FOREIGN_KEYS.items():
        op.create_foreign_key(
            name, table, "nodes", ["building", "node_id"], ["building", "node_id"]
        )


def upgrade() -> None:
    _drop_foreign_keys()
    for table in TABLES:
        op.alter_column(
            table,
            "node_id",
            type_=sa.Text(),
            existing_type=sa.SmallInteger(),
            existing_nullable=False,
            postgresql_using="node_id::text",
        )
    _create_foreign_keys()


def downgrade() -> None:
    _drop_foreign_keys()
    for table in TABLES:
        op.alter_column(
            table,
            "node_id",
            type_=sa.SmallInteger(),
            existing_type=sa.Text(),
            existing_nullable=False,
            postgresql_using="node_id::smallint",
        )
    _create_foreign_keys()

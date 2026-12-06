"""ORM models. The schema itself is created by the Alembic migrations in `migrations/`."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    Double,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class RawMessage(Base):
    """Every packet as it arrived, stored before it is parsed."""

    __tablename__ = "raw_messages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source: Mapped[str] = mapped_column(Text)  # 'http'
    path: Mapped[str | None] = mapped_column(Text)  # '/api/v1/ingest/g29'
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    payload: Mapped[Any | None] = mapped_column(JSONB)  # NULL if the body is not JSON
    payload_text: Mapped[str | None] = mapped_column(Text)  # the body when it is not JSON
    parse_status: Mapped[str] = mapped_column(
        Text, server_default=text("'pending'")
    )  # pending | ok | failed
    parse_error: Mapped[str | None] = mapped_column(Text)


class Node(Base):
    """A testbed node, identified by building and the node ID from its EEPROM."""

    __tablename__ = "nodes"

    building: Mapped[str] = mapped_column(Text, primary_key=True)  # 'g29'
    node_id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    room: Mapped[str | None] = mapped_column(Text)  # from config/node_rooms.json
    first_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seq: Mapped[int | None] = mapped_column(Integer)


class Reading(Base):
    """One measured value, linked to the raw packet it came from."""

    __tablename__ = "readings"
    __table_args__ = (
        ForeignKeyConstraint(["building", "node_id"], ["nodes.building", "nodes.node_id"]),
        Index(
            "readings_node_q_time",
            "building",
            "node_id",
            "quantity",
            text("received_at DESC"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    raw_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("raw_messages.id"))
    building: Mapped[str] = mapped_column(Text)
    node_id: Mapped[int] = mapped_column(SmallInteger)
    sensor: Mapped[str] = mapped_column(Text)
    quantity: Mapped[str] = mapped_column(Text)
    value: Mapped[float] = mapped_column(Double)
    unit: Mapped[str] = mapped_column(Text)
    measured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    experiment_id: Mapped[str | None] = mapped_column(Text)

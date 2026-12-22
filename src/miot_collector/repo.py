"""All database access of the application."""

import logging
from datetime import datetime

from sqlalchemy import func, null, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from miot_collector.config import NodeRoom
from miot_collector.models import LatestReading as LatestReadingRow
from miot_collector.models import Node, Reading
from miot_collector.models import RawMessage as RawMessageRow
from miot_collector.proc.base import RawMessage, decode_json
from miot_collector.schemas import LatestReading, ReadingBatch, ReadingOut

log = logging.getLogger(__name__)

# Time of a reading in every history query: the node's clock if it had one.
# The history indexes (models.Reading, migration 0002) are built on exactly this
# expression: change them together, or Postgres stops using them.
TS = func.coalesce(Reading.measured_at, Reading.received_at)


class Repo:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    # --- pipeline -----------------------------------------------------------

    async def save_raw(self, msg: RawMessage) -> int:
        """Store the packet as it arrived, in its own transaction. Returns its id."""
        try:
            payload, payload_text = decode_json(msg.body), None
        except ValueError:
            # Not JSON (or not storable as JSONB): keep the body as text.
            # ASSUMPTION: bytes that are not UTF-8 become U+FFFD, NUL as well,
            # because Postgres TEXT cannot hold them.
            text = msg.body.decode("utf-8", errors="replace").replace("\x00", "�")
            payload, payload_text = null(), text
        stmt = (
            insert(RawMessageRow)
            .values(
                source=msg.source,
                path=msg.path,
                received_at=msg.received_at,
                payload=payload,
                payload_text=payload_text,
            )
            .returning(RawMessageRow.id)
        )
        async with self._sessionmaker.begin() as session:
            return (await session.execute(stmt)).scalar_one()

    async def mark_failed(self, raw_id: int, error: str) -> None:
        stmt = (
            update(RawMessageRow)
            .where(RawMessageRow.id == raw_id)
            .values(parse_status="failed", parse_error=error)
        )
        async with self._sessionmaker.begin() as session:
            await session.execute(stmt)

    async def save_batch(self, raw_id: int, batch: ReadingBatch) -> str | None:
        """Update the node, store the readings, update the newest values and mark
        the raw packet ok, all in one transaction.

        Returns the node's room (None if the room table does not know the node).
        """
        node = insert(Node).values(
            building=batch.building,
            node_id=batch.node_id,
            first_seen=batch.received_at,
            last_seen=batch.received_at,
            last_seq=batch.seq,
        )
        node = node.on_conflict_do_update(
            index_elements=[Node.building, Node.node_id],
            set_={
                "first_seen": func.coalesce(Node.first_seen, node.excluded.first_seen),
                "last_seen": node.excluded.last_seen,
                "last_seq": node.excluded.last_seq,
            },
        ).returning(Node.room)

        rows = [
            {
                "raw_id": raw_id,
                "building": batch.building,
                "node_id": batch.node_id,
                "sensor": r.sensor,
                "quantity": r.quantity,
                "value": r.value,
                "unit": r.unit,
                "measured_at": batch.measured_at,
                "received_at": batch.received_at,
                "experiment_id": batch.experiment_id,
            }
            for r in batch.readings
        ]

        # One row per series. If a packet holds the same series twice, the
        # later value wins, as it does in `readings`, where it gets the higher id.
        newest = {(r.sensor, r.quantity): r for r in batch.readings}
        latest_rows = [
            {
                "building": batch.building,
                "node_id": batch.node_id,
                "sensor": sensor,
                "quantity": quantity,
                "value": r.value,
                "unit": r.unit,
                "ts": batch.ts,
            }
            for (sensor, quantity), r in newest.items()
        ]
        latest = insert(LatestReadingRow)
        latest = latest.on_conflict_do_update(
            index_elements=[
                LatestReadingRow.building,
                LatestReadingRow.node_id,
                LatestReadingRow.sensor,
                LatestReadingRow.quantity,
            ],
            set_={
                "value": latest.excluded.value,
                "unit": latest.excluded.unit,
                "ts": latest.excluded.ts,
            },
            # A late packet with an older measurement does not replace a newer
            # value; of two with the same time, the later packet wins.
            where=LatestReadingRow.ts <= latest.excluded.ts,
        )

        async with self._sessionmaker.begin() as session:
            room = (await session.execute(node)).scalar_one()
            if rows:
                await session.execute(insert(Reading), rows)
                await session.execute(latest, latest_rows)
            await session.execute(
                update(RawMessageRow)
                .where(RawMessageRow.id == raw_id)
                .values(parse_status="ok", parse_error=None)
            )
        return room

    # --- queries for the API -------------------------------------------------

    async def list_nodes(self) -> list[Node]:
        # Shorter IDs first, so that numeric IDs come in numeric order ("4", "18").
        stmt = select(Node).order_by(Node.building, func.length(Node.node_id), Node.node_id)
        async with self._sessionmaker() as session:
            return list((await session.scalars(stmt)).all())

    async def get_node(self, building: str, node_id: str) -> Node | None:
        async with self._sessionmaker() as session:
            return await session.get(Node, (building, node_id))

    async def latest(self, building: str, node_id: str) -> list[LatestReading]:
        """The newest value of every (sensor, quantity) pair of one node."""
        stmt = (
            select(
                LatestReadingRow.sensor,
                LatestReadingRow.quantity,
                LatestReadingRow.value,
                LatestReadingRow.unit,
                LatestReadingRow.ts,
            )
            .where(LatestReadingRow.building == building, LatestReadingRow.node_id == node_id)
            .order_by(LatestReadingRow.sensor, LatestReadingRow.quantity)
        )
        async with self._sessionmaker() as session:
            rows = (await session.execute(stmt)).mappings().all()
        return [LatestReading.model_validate(dict(row)) for row in rows]

    async def latest_all(self) -> dict[tuple[str, str], list[LatestReading]]:
        """`latest` for every node at once, keyed by (building, node_id)."""
        stmt = select(
            LatestReadingRow.building,
            LatestReadingRow.node_id,
            LatestReadingRow.sensor,
            LatestReadingRow.quantity,
            LatestReadingRow.value,
            LatestReadingRow.unit,
            LatestReadingRow.ts,
        ).order_by(
            LatestReadingRow.building,
            LatestReadingRow.node_id,
            LatestReadingRow.sensor,
            LatestReadingRow.quantity,
        )
        async with self._sessionmaker() as session:
            rows = (await session.execute(stmt)).mappings().all()
        result: dict[tuple[str, str], list[LatestReading]] = {}
        for row in rows:
            key = (row["building"], row["node_id"])
            result.setdefault(key, []).append(LatestReading.model_validate(dict(row)))
        return result

    async def readings(
        self,
        building: str,
        node_id: str,
        *,
        quantity: str | None,
        since: datetime | None,
        until: datetime | None,
        before_id: int | None = None,
        limit: int,
    ) -> list[ReadingOut]:
        """History of one node, newest first. `since` is inclusive, `until` exclusive.

        With `before_id`, rows at exactly `until` with a smaller id are included
        too: all values of a packet have the same time, so the time alone cannot
        say where the previous page ended.
        """
        stmt = select(
            Reading.id,
            Reading.sensor,
            Reading.quantity,
            Reading.value,
            Reading.unit,
            TS.label("ts"),
            Reading.measured_at,
            Reading.received_at,
            Reading.experiment_id,
            Reading.raw_id,
        ).where(Reading.building == building, Reading.node_id == node_id)
        if quantity is not None:
            stmt = stmt.where(Reading.quantity == quantity)
        if since is not None:
            stmt = stmt.where(TS >= since)
        if until is not None and before_id is not None:
            stmt = stmt.where(tuple_(TS, Reading.id) < tuple_(until, before_id))
        elif until is not None:
            stmt = stmt.where(TS < until)
        stmt = stmt.order_by(TS.desc(), Reading.id.desc()).limit(limit)
        async with self._sessionmaker() as session:
            rows = (await session.execute(stmt)).mappings().all()
        return [ReadingOut.model_validate(dict(row)) for row in rows]

    # --- startup ------------------------------------------------------------

    async def upsert_node_rooms(self, rooms: list[NodeRoom]) -> None:
        """Write the "node -> room" table into `nodes.room`; other columns stay as they are."""
        if not rooms:
            return
        stmt = insert(Node).values(
            [{"building": r.building, "node_id": r.node_id, "room": r.room} for r in rooms]
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[Node.building, Node.node_id],
            set_={"room": stmt.excluded.room},
        )
        async with self._sessionmaker.begin() as session:
            await session.execute(stmt)
        log.info("node rooms loaded: %d entries", len(rooms))

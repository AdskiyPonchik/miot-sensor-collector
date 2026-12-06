"""All database access of the application."""

import logging

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from miot_collector.config import NodeRoom
from miot_collector.models import Node

log = logging.getLogger(__name__)


class Repo:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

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

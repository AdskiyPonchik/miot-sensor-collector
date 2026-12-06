"""LiveHub: hands every parsed batch to the WebSocket clients."""

import asyncio
import logging
from typing import Any

from miot_collector.schemas import BatchMessage, ReadingBatch

log = logging.getLogger(__name__)

Message = dict[str, Any]


class LiveHub:
    """Fan-out of live messages, one bounded queue per WebSocket client.

    When a client's queue is full its oldest message is dropped, so a slow
    client never holds up the pipeline.
    """

    def __init__(self, queue_size: int = 100) -> None:
        self._queue_size = queue_size
        self._clients: set[asyncio.Queue[Message]] = set()

    @property
    def client_count(self) -> int:
        return len(self._clients)

    def subscribe(self) -> asyncio.Queue[Message]:
        queue: asyncio.Queue[Message] = asyncio.Queue(maxsize=self._queue_size)
        self._clients.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[Message]) -> None:
        self._clients.discard(queue)

    def publish(self, batch: ReadingBatch, room: str | None) -> None:
        """Queue a batch for every client. Never waits."""
        if not self._clients:
            return
        message = BatchMessage.from_batch(batch, room).model_dump(mode="json")
        for queue in self._clients:
            if queue.full():
                queue.get_nowait()
                log.debug("live client too slow, dropped its oldest message")
            queue.put_nowait(message)

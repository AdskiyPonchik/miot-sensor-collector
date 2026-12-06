"""LiveHub: hands every parsed batch to the WebSocket clients."""

from miot_collector.schemas import ReadingBatch


class LiveHub:
    def publish(self, batch: ReadingBatch, room: str | None) -> None:
        """Deliver a batch to the live clients. There are none until the WebSocket step."""

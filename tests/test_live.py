"""Unit tests of LiveHub. No database needed."""

from datetime import UTC, datetime

from miot_collector.live import LiveHub
from miot_collector.schemas import ReadingBatch, SensorError, SensorReading

RECEIVED_AT = datetime(2026, 12, 6, 15, 42, 10, tzinfo=UTC)


def batch(seq: int = 1) -> ReadingBatch:
    return ReadingBatch(
        building="g29",
        node_id="18",
        seq=seq,
        measured_at=None,
        received_at=RECEIVED_AT,
        experiment_id=None,
        readings=[SensorReading(sensor="sht3x", quantity="temperature", value=21.4, unit="C")],
        errors=[SensorError(sensor="sht3x", quantity="humidity", code="no_response")],
    )


async def test_message_format() -> None:
    hub = LiveHub()
    queue = hub.subscribe()

    hub.publish(batch(), "G29-312")

    assert queue.get_nowait() == {
        "v": 1,
        "type": "batch",
        "building": "g29",
        "node_id": "18",
        "room": "G29-312",
        "ts": "2026-12-06T15:42:10Z",
        "readings": [{"sensor": "sht3x", "quantity": "temperature", "value": 21.4, "unit": "C"}],
        "errors": [{"sensor": "sht3x", "quantity": "humidity", "code": "no_response"}],
    }


async def test_every_client_gets_every_batch() -> None:
    hub = LiveHub()
    first, second = hub.subscribe(), hub.subscribe()

    hub.publish(batch(), None)

    assert first.qsize() == second.qsize() == 1


async def test_full_queue_drops_oldest() -> None:
    hub = LiveHub(queue_size=3)
    queue = hub.subscribe()

    for seq in range(5):
        hub.publish(batch(seq), f"room-{seq}")

    assert queue.qsize() == 3
    assert [queue.get_nowait()["room"] for _ in range(3)] == ["room-2", "room-3", "room-4"]


async def test_unsubscribed_client_gets_nothing() -> None:
    hub = LiveHub()
    queue = hub.subscribe()
    hub.unsubscribe(queue)

    hub.publish(batch(), None)

    assert queue.empty()
    assert hub.client_count == 0

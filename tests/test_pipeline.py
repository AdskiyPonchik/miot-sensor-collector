"""Integration tests of Proc.handle(): save first, then parse, on the test database."""

import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from miot_collector.live import LiveHub
from miot_collector.proc.base import RawMessage
from miot_collector.proc.g82 import G82Proc
from miot_collector.proc.miot import MIoTProc
from miot_collector.repo import Repo
from tests.packets import body


@pytest.fixture
def hub() -> LiveHub:
    return LiveHub()


@pytest.fixture
def proc(repo: Repo, hub: LiveHub) -> MIoTProc:
    return MIoTProc(repo, hub)


def message(data: bytes, received_at: datetime | None = None) -> RawMessage:
    return RawMessage(
        source="http",
        path="/api/v1/ingest/g29",
        body=data,
        received_at=received_at or datetime.now(UTC),
    )


async def rows(engine: AsyncEngine, sql: str) -> list[dict]:
    async with engine.connect() as conn:
        return [dict(r) for r in (await conn.execute(text(sql))).mappings()]


async def test_valid_packet_is_stored_and_parsed(
    proc: MIoTProc, hub: LiveHub, engine: AsyncEngine
) -> None:
    live = hub.subscribe()

    result = await proc.handle(message(body()))

    assert (result.status, result.error) == ("ok", None)
    [raw] = await rows(engine, "SELECT * FROM raw_messages")
    assert raw["id"] == result.raw_id
    assert (raw["source"], raw["path"], raw["parse_status"]) == ("http", "/api/v1/ingest/g29", "ok")
    assert raw["payload"]["node_id"] == 18
    assert raw["payload_text"] is None

    readings = await rows(engine, "SELECT * FROM readings ORDER BY id")
    assert len(readings) == 5
    assert {r["raw_id"] for r in readings} == {result.raw_id}
    assert readings[0]["sensor"] == "bme680"
    assert readings[0]["value"] == 21.53
    assert readings[0]["received_at"] == raw["received_at"]

    [node] = await rows(engine, "SELECT * FROM nodes")
    assert (node["building"], node["node_id"], node["last_seq"]) == ("g29", 18, 1042)
    assert node["room"] is None  # this test's repo has no room table loaded
    assert node["first_seen"] == node["last_seen"] == raw["received_at"]

    sent = live.get_nowait()
    assert sent["type"] == "batch"
    assert sent["errors"] == [{"sensor": "sht3x", "quantity": "humidity", "code": "no_response"}]


async def test_not_json_is_kept_as_text(proc: MIoTProc, hub: LiveHub, engine: AsyncEngine) -> None:
    live = hub.subscribe()

    result = await proc.handle(message(b"{oops"))

    assert result.status == "failed"
    assert "not valid JSON" in result.error
    [raw] = await rows(engine, "SELECT * FROM raw_messages")
    assert (raw["parse_status"], raw["payload"], raw["payload_text"]) == ("failed", None, "{oops")
    assert raw["parse_error"] == result.error
    assert await rows(engine, "SELECT * FROM readings") == []
    assert await rows(engine, "SELECT * FROM nodes") == []
    assert live.empty()


async def test_wrong_version_keeps_the_json(proc: MIoTProc, engine: AsyncEngine) -> None:
    result = await proc.handle(message(body(v=2)))

    assert result.status == "failed"
    [raw] = await rows(engine, "SELECT * FROM raw_messages")
    assert raw["parse_status"] == "failed"
    assert raw["payload"]["v"] == 2
    assert "unsupported schema version" in raw["parse_error"]


async def test_body_postgres_cannot_store_as_json(proc: MIoTProc, engine: AsyncEngine) -> None:
    result = await proc.handle(message(b'{"v": 1, "x": "a\\u0000b", "y": NaN}\xff\x00'))

    assert result.status == "failed"
    [raw] = await rows(engine, "SELECT * FROM raw_messages")
    assert raw["payload"] is None
    assert raw["payload_text"].startswith('{"v": 1, "x": "a\\u0000b"')
    assert "\x00" not in raw["payload_text"]


async def test_packet_without_readings(proc: MIoTProc, hub: LiveHub, engine: AsyncEngine) -> None:
    live = hub.subscribe()
    errors = [{"sensor": "bme680", "code": "no_response"}]

    result = await proc.handle(message(body(readings=[], errors=errors)))

    assert result.status == "ok"
    assert await rows(engine, "SELECT * FROM readings") == []
    [node] = await rows(engine, "SELECT * FROM nodes")
    assert node["last_seen"] is not None  # the node is alive even if its sensors are not
    sent = live.get_nowait()
    assert sent["readings"] == []
    assert sent["errors"] == [{"sensor": "bme680", "quantity": None, "code": "no_response"}]


async def test_next_packet_updates_the_node(proc: MIoTProc, engine: AsyncEngine) -> None:
    first_time = datetime(2026, 12, 6, 15, 0, tzinfo=UTC)
    second_time = first_time + timedelta(seconds=10)

    await proc.handle(message(body(seq=1), first_time))
    await proc.handle(message(body(seq=2), second_time))

    [node] = await rows(engine, "SELECT * FROM nodes")
    assert (node["first_seen"], node["last_seen"], node["last_seq"]) == (first_time, second_time, 2)
    assert len(await rows(engine, "SELECT * FROM readings")) == 10


async def test_room_comes_from_the_node_table(proc: MIoTProc, hub: LiveHub, repo: Repo) -> None:
    from miot_collector.config import NodeRoom

    await repo.upsert_node_rooms([NodeRoom(building="g29", node_id=18, room="G29-312")])
    live = hub.subscribe()

    await proc.handle(message(body()))

    assert live.get_nowait()["room"] == "G29-312"


async def test_measured_at_is_stored(proc: MIoTProc, engine: AsyncEngine) -> None:
    await proc.handle(message(body(measured_at="2026-12-06T15:42:00Z", experiment_id="exp-1")))

    reading = (await rows(engine, "SELECT * FROM readings"))[0]
    assert reading["measured_at"] == datetime(2026, 12, 6, 15, 42, tzinfo=UTC)
    assert reading["experiment_id"] == "exp-1"


async def test_unset_node_id_is_saved_with_warning(
    proc: MIoTProc, engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        result = await proc.handle(message(body(node_id=254)))

    assert result.status == "ok"
    assert (await rows(engine, "SELECT node_id FROM nodes")) == [{"node_id": 254}]
    assert "EEPROM" in caplog.text


async def test_pending_packet_is_only_stored(repo: Repo, hub: LiveHub, engine: AsyncEngine) -> None:
    live = hub.subscribe()
    g82 = G82Proc(repo, hub, token="t")
    msg = RawMessage(
        source="http", path="/api/v1/ingest/g82", body=b'{"x": 1}', received_at=datetime.now(UTC)
    )

    result = await g82.handle(msg)

    assert (result.status, result.error) == ("pending", None)
    [raw] = await rows(engine, "SELECT * FROM raw_messages")
    assert (raw["id"], raw["parse_status"], raw["payload"]) == (result.raw_id, "pending", {"x": 1})
    assert raw["parse_error"] is None
    assert await rows(engine, "SELECT * FROM readings") == []
    assert await rows(engine, "SELECT * FROM nodes") == []
    assert live.empty()

"""Integration tests of Proc.handle(): save first, then parse, on the test database."""

import logging
import random
from datetime import UTC, datetime, timedelta
from operator import itemgetter

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from miot_collector.live import LiveHub
from miot_collector.proc.base import RawMessage
from miot_collector.proc.g82 import G82Proc
from miot_collector.proc.miot import MIoTProc
from miot_collector.repo import Repo
from miot_collector.schemas import ReadingBatch, SensorReading
from tests.packets import body

T0 = datetime(2026, 12, 6, 15, 0, tzinfo=UTC)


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
    assert (node["building"], node["node_id"], node["last_seq"]) == ("g29", "18", 1042)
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

    await repo.upsert_node_rooms([NodeRoom(building="g29", node_id="18", room="G29-312")])
    live = hub.subscribe()

    await proc.handle(message(body()))

    assert live.get_nowait()["room"] == "G29-312"


async def test_measured_at_is_stored(proc: MIoTProc, engine: AsyncEngine) -> None:
    await proc.handle(
        message(
            body(measured_at="2026-12-06T15:42:00Z", experiment_id="exp-1"), T0 + timedelta(hours=1)
        )
    )

    reading = (await rows(engine, "SELECT * FROM readings"))[0]
    assert reading["measured_at"] == datetime(2026, 12, 6, 15, 42, tzinfo=UTC)
    assert reading["experiment_id"] == "exp-1"


# --- latest_readings ------------------------------------------------------------------

SHT3X_TEMPERATURE = {"sensor": "sht3x", "quantity": "temperature", "unit": "C"}

# What /latest used to compute before latest_readings: a search through the history.
LATEST_FROM_HISTORY = """
    SELECT DISTINCT ON (building, node_id, sensor, quantity)
           building, node_id, sensor, quantity, value, unit,
           coalesce(measured_at, received_at) AS ts
    FROM readings
    ORDER BY building, node_id, sensor, quantity, coalesce(measured_at, received_at) DESC, id DESC
"""


async def test_latest_readings_follow_the_packets(proc: MIoTProc, engine: AsyncEngine) -> None:
    first_time = datetime(2026, 12, 6, 15, 0, tzinfo=UTC)
    second_time = first_time + timedelta(seconds=10)
    await proc.handle(message(body(), first_time))
    await proc.handle(message(body(readings=[{**SHT3X_TEMPERATURE, "value": 22.5}]), second_time))

    latest = await rows(engine, "SELECT * FROM latest_readings")
    by_key = {(r["sensor"], r["quantity"]): (r["value"], r["ts"]) for r in latest}

    assert len(by_key) == 5  # one row per series of the first packet
    assert by_key[("sht3x", "temperature")] == (22.5, second_time)
    assert by_key[("bme680", "pressure")] == (1013.4, first_time)  # not in the second packet


async def test_same_series_twice_in_one_packet(proc: MIoTProc, engine: AsyncEngine) -> None:
    twice = [{**SHT3X_TEMPERATURE, "value": 21.0}, {**SHT3X_TEMPERATURE, "value": 21.5}]

    result = await proc.handle(message(body(readings=twice)))

    assert result.status == "ok"
    assert len(await rows(engine, "SELECT * FROM readings")) == 2
    # The later one, as in `readings`, where it gets the higher id.
    assert await rows(engine, "SELECT value FROM latest_readings") == [{"value": 21.5}]


async def test_late_packet_does_not_replace_a_newer_value(
    proc: MIoTProc, engine: AsyncEngine
) -> None:
    for measured_at, value in [
        ("2026-12-06T15:10:00Z", 22.0),
        ("2026-12-06T15:05:00Z", 11.0),  # arrives later, but was measured earlier: ignored
        ("2026-12-06T15:10:00Z", 23.0),  # measured at the same time, arrives later: wins
    ]:
        readings = [{**SHT3X_TEMPERATURE, "value": value}]
        data = body(measured_at=measured_at, readings=readings)
        await proc.handle(message(data, T0 + timedelta(minutes=15)))

    assert await rows(engine, "SELECT value, ts FROM latest_readings") == [
        {"value": 23.0, "ts": datetime(2026, 12, 6, 15, 10, tzinfo=UTC)}
    ]


async def test_latest_readings_match_the_history(proc: MIoTProc, engine: AsyncEngine) -> None:
    # Random packets of two nodes: late ones, equal times, the same series twice.
    rng = random.Random(7)
    start = datetime(2026, 12, 6, 15, 0, tzinfo=UTC)
    series = [("bme680", "temperature"), ("bme680", "humidity"), ("sht3x", "temperature")]
    for i in range(40):
        readings = [
            {"sensor": sensor, "quantity": quantity, "value": float(i), "unit": "u"}
            for sensor, quantity in rng.sample(series, rng.randint(1, len(series)))
        ]
        if rng.random() < 0.2:
            readings.append({**readings[0], "value": i + 0.5})
        measured_at = None if rng.random() < 0.3 else f"2026-12-06T15:0{rng.randint(0, 5)}:00Z"
        data = body(node_id=rng.choice([18, 19]), measured_at=measured_at, readings=readings)
        await proc.handle(message(data, start + timedelta(minutes=rng.randint(0, 5))))

    latest = await rows(
        engine, "SELECT building, node_id, sensor, quantity, value, unit, ts FROM latest_readings"
    )
    key = itemgetter("building", "node_id", "sensor", "quantity")
    assert sorted(latest, key=key) == sorted(await rows(engine, LATEST_FROM_HISTORY), key=key)


async def test_unset_node_id_is_saved_with_warning(
    proc: MIoTProc, engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        result = await proc.handle(message(body(node_id=254)))

    assert result.status == "ok"
    assert (await rows(engine, "SELECT node_id FROM nodes")) == [{"node_id": "254"}]
    assert "EEPROM" in caplog.text


async def test_pending_packet_is_only_stored(repo: Repo, hub: LiveHub, engine: AsyncEngine) -> None:
    live = hub.subscribe()
    g82 = G82Proc(repo, hub, url="https://bas.example/api", interval_s=30)
    msg = RawMessage(
        source="poll",
        path="https://bas.example/api",
        body=b'{"x": 1}',
        received_at=datetime.now(UTC),
    )

    result = await g82.handle(msg)

    assert (result.status, result.error) == ("pending", None)
    [raw] = await rows(engine, "SELECT * FROM raw_messages")
    assert (raw["id"], raw["parse_status"], raw["payload"]) == (result.raw_id, "pending", {"x": 1})
    assert raw["parse_error"] is None
    assert await rows(engine, "SELECT * FROM readings") == []
    assert await rows(engine, "SELECT * FROM nodes") == []
    assert live.empty()


async def test_text_node_id_without_seq(repo: Repo, engine: AsyncEngine) -> None:
    """A source other than G29: a data point name as node ID, no packet counter."""
    raw_id = await repo.save_raw(
        RawMessage(source="poll", path="https://bas.example/api", body=b"{}", received_at=T0)
    )
    batch = ReadingBatch(
        building="g82",
        node_id="AHU-1.supply_temp",
        seq=None,
        measured_at=None,
        received_at=T0,
        experiment_id=None,
        readings=[SensorReading(sensor="ahu1", quantity="temperature", value=35.5, unit="C")],
        errors=[],
    )

    assert await repo.save_batch(raw_id, batch) is None  # no room configured

    assert await rows(engine, "SELECT building, node_id, last_seq FROM nodes") == [
        {"building": "g82", "node_id": "AHU-1.supply_temp", "last_seq": None}
    ]
    [latest] = await repo.latest("g82", "AHU-1.supply_temp")
    assert (latest.quantity, latest.value) == ("temperature", 35.5)

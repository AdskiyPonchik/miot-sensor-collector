"""Unit tests of the G29 packet format (MIoTProc.parse). No database needed."""

import json
import logging
from datetime import UTC, datetime, timedelta

import pytest

from miot_collector.proc.base import ParseError, RawMessage, decode_json
from miot_collector.proc.miot import MIoTProc
from tests.packets import VALID_PACKET, packet

RECEIVED_AT = datetime(2026, 12, 6, 15, 42, 10, tzinfo=UTC)


@pytest.fixture
def proc() -> MIoTProc:
    # parse() touches neither the database nor the hub.
    return MIoTProc(repo=None, hub=None)  # type: ignore[arg-type]


def message(body: bytes | dict) -> RawMessage:
    if isinstance(body, dict):
        body = json.dumps(body).encode()
    return RawMessage(source="http", path="/api/v1/ingest/g29", body=body, received_at=RECEIVED_AT)


def test_valid_packet(proc: MIoTProc) -> None:
    batch = proc.parse(message(VALID_PACKET))

    assert batch.building == "g29"
    assert batch.node_id == "18"  # stored and served as text
    assert batch.seq == 1042
    assert batch.measured_at is None
    assert batch.received_at == RECEIVED_AT
    assert batch.ts == RECEIVED_AT
    assert len(batch.readings) == 5
    first = batch.readings[0]
    assert (first.sensor, first.quantity, first.value, first.unit) == (
        "bme680",
        "temperature",
        21.53,
        "C",
    )
    assert batch.readings[3].value == 51230.0


def test_not_json(proc: MIoTProc) -> None:
    with pytest.raises(ParseError, match="not valid JSON"):
        proc.parse(message(b"{this is not json"))


@pytest.mark.parametrize("version", [2, 0, "1", True, None])
def test_wrong_version(proc: MIoTProc, version) -> None:
    with pytest.raises(ParseError, match="unsupported schema version"):
        proc.parse(message(packet(v=version)))


def test_missing_version(proc: MIoTProc) -> None:
    data = packet()
    del data["v"]
    with pytest.raises(ParseError, match="unsupported schema version"):
        proc.parse(message(data))


def test_empty_readings(proc: MIoTProc) -> None:
    errors = [
        {"sensor": "bme680", "quantity": None, "code": "no_response"},
        {"sensor": "sht3x", "code": "no_response"},
    ]
    batch = proc.parse(message(packet(readings=[], errors=errors)))

    assert batch.readings == []
    assert [e.sensor for e in batch.errors] == ["bme680", "sht3x"]


def test_packet_with_errors(proc: MIoTProc) -> None:
    batch = proc.parse(message(VALID_PACKET))

    assert len(batch.errors) == 1
    error = batch.errors[0]
    assert (error.sensor, error.quantity, error.code) == ("sht3x", "humidity", "no_response")


def test_measured_at_is_converted_to_utc(proc: MIoTProc) -> None:
    batch = proc.parse(message(packet(measured_at="2026-12-06T16:42:00+01:00")))

    assert batch.measured_at == datetime(2026, 12, 6, 15, 42, tzinfo=UTC)
    assert batch.measured_at.utcoffset().total_seconds() == 0
    assert batch.ts == batch.measured_at


@pytest.mark.parametrize(
    ("offset", "trusted"),
    [
        (timedelta(minutes=5), True),
        (timedelta(minutes=5, seconds=1), False),
        (-timedelta(hours=24), True),
        (-timedelta(hours=24, seconds=1), False),
    ],
)
def test_measured_at_far_from_the_arrival_is_dropped(
    proc: MIoTProc, caplog: pytest.LogCaptureFixture, offset: timedelta, trusted: bool
) -> None:
    measured_at = RECEIVED_AT + offset
    batch = proc.parse(message(packet(measured_at=measured_at.isoformat())))

    assert batch.measured_at == (measured_at if trusted else None)
    assert batch.ts == (measured_at if trusted else RECEIVED_AT)
    assert ("measured_at" in caplog.text) is not trusted


def test_measured_at_without_timezone_is_rejected(proc: MIoTProc) -> None:
    with pytest.raises(ParseError, match="measured_at"):
        proc.parse(message(packet(measured_at="2026-12-06T15:42:00")))


def test_experiment_id_is_kept(proc: MIoTProc) -> None:
    assert proc.parse(message(packet(experiment_id="exp-7"))).experiment_id == "exp-7"


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"node_id": 256}, "node_id"),
        ({"node_id": -1}, "node_id"),
        ({"node_id": "18"}, "node_id"),  # strict: no string -> int conversion
        ({"seq": 2**31}, "seq"),
        ({"readings": "none"}, "readings"),
        ({"readings": [{"sensor": "x", "quantity": "t", "value": "21", "unit": "C"}]}, "value"),
        ({"readings": [{"sensor": "x", "quantity": "t", "value": 1, "unit": "°C"}]}, "unit"),
        ({"readings": [{"sensor": "", "quantity": "t", "value": 1, "unit": "C"}]}, "sensor"),
    ],
)
def test_invalid_fields(proc: MIoTProc, changes: dict, field: str) -> None:
    with pytest.raises(ParseError, match=field):
        proc.parse(message(packet(**changes)))


def test_missing_errors_list(proc: MIoTProc) -> None:
    data = packet()
    del data["errors"]
    with pytest.raises(ParseError, match="errors"):
        proc.parse(message(data))


@pytest.mark.parametrize(
    "body",
    [
        b'{"v": 1, "value": NaN}',
        b'{"v": 1, "value": 1e999}',
        b'{"v": 1, "sensor": "a\\u0000b"}',
        b'{"v": 1, "sensor": "\\ud800"}',
        b'{"v": 1, "\\udc00": 1}',
        b"\xff\xfe not utf-8",
    ],
)
def test_json_that_postgres_cannot_store(proc: MIoTProc, body: bytes) -> None:
    with pytest.raises(ValueError):
        decode_json(body)
    with pytest.raises(ParseError, match="not valid JSON"):
        proc.parse(message(body))


def test_json_array_is_rejected(proc: MIoTProc) -> None:
    with pytest.raises(ParseError, match="JSON object"):
        proc.parse(message(b"[1, 2, 3]"))


@pytest.mark.parametrize(("node_id", "hex_id"), [(254, "0xFE"), (255, "0xFF")])
def test_unset_node_id_is_parsed_with_warning(
    proc: MIoTProc, caplog: pytest.LogCaptureFixture, node_id: int, hex_id: str
) -> None:
    with caplog.at_level(logging.WARNING, logger="miot_collector.proc.miot"):
        batch = proc.parse(message(packet(node_id=node_id)))

    assert batch.node_id == str(node_id)
    assert "EEPROM" in caplog.text
    assert hex_id in caplog.text


def test_regular_node_id_has_no_warning(proc: MIoTProc, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="miot_collector.proc.miot"):
        proc.parse(message(packet(node_id=253)))

    assert caplog.text == ""


def test_unknown_fields_are_ignored(proc: MIoTProc) -> None:
    assert proc.parse(message(packet(firmware="0.1"))).node_id == "18"

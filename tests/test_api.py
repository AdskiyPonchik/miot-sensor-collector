"""Integration tests of the HTTP and WebSocket API on the test database."""

import json
import logging
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from miot_collector import __version__
from miot_collector.config import Settings
from miot_collector.main import create_app
from miot_collector.proc.http import MAX_BODY_BYTES
from tests.conftest import sql
from tests.packets import body, packet

INGEST = "/api/v1/ingest/g29"
JSON = {"Content-Type": "application/json"}


def post(client: TestClient, data: bytes, path: str = INGEST):
    return client.post(path, content=data, headers=JSON)


# A recent full hour: a measurement time far from the arrival time is not used.
HOUR = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)


def at(minute: int, second: int = 0) -> str:
    return (HOUR + timedelta(minutes=minute, seconds=second)).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- health and ingest ------------------------------------------------------------


def test_health(client: TestClient) -> None:
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "version": __version__,
        "db": True,
        "polls": {},  # G82_API_URL not set
    }


def test_ingest_valid_packet(client: TestClient, clean_db: str) -> None:
    response = post(client, body())

    assert response.status_code == 201
    assert response.json() == {"raw_id": 1, "status": "ok"}
    assert sql(clean_db, "SELECT count(*) AS n FROM readings") == [{"n": 5}]


def test_ingest_broken_packet(client: TestClient, clean_db: str) -> None:
    response = post(client, b"not json")

    assert response.status_code == 422
    answer = response.json()
    assert answer["raw_id"] == 1
    assert answer["status"] == "failed"
    assert "not valid JSON" in answer["error"]
    assert sql(clean_db, "SELECT parse_status FROM raw_messages") == [{"parse_status": "failed"}]

    # The app keeps working.
    assert post(client, body()).status_code == 201


def test_ingest_unknown_building(client: TestClient, clean_db: str) -> None:
    response = post(client, body(), path="/api/v1/ingest/g99")

    assert response.status_code == 404
    assert sql(clean_db, "SELECT count(*) AS n FROM raw_messages") == [{"n": 0}]


def test_ingest_too_large(client: TestClient, clean_db: str) -> None:
    response = post(client, b" " * (MAX_BODY_BYTES + 1))

    assert response.status_code == 413
    assert sql(clean_db, "SELECT count(*) AS n FROM raw_messages") == [{"n": 0}]


def test_ingest_exactly_at_the_limit_is_accepted(client: TestClient) -> None:
    data = body()
    padded = data + b" " * (MAX_BODY_BYTES - len(data))  # JSON allows trailing spaces

    assert post(client, padded).status_code == 201


def test_database_down(tmp_path: Path) -> None:
    # Nothing listens on port 1; no rooms file, so startup needs no database.
    settings = Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://miot:miot@127.0.0.1:1/miot",
        node_rooms_path=tmp_path / "missing.json",
    )
    with TestClient(create_app(settings)) as client:
        ingest = post(client, body())
        assert ingest.status_code == 503
        assert ingest.json() == {"detail": "database unavailable"}

        health = client.get("/api/v1/health")
        assert health.status_code == 503
        assert health.json() == {
            "status": "degraded",
            "version": __version__,
            "db": False,
            "polls": {},
        }

        assert client.get("/api/v1/nodes").status_code == 503


# --- G82: fetched by the backend, not posted ---------------------------------------


def test_g82_cannot_be_posted_to(client: TestClient, clean_db: str) -> None:
    response = post(client, b'{"x": 1}', path="/api/v1/ingest/g82")

    assert response.status_code == 404
    assert sql(clean_db, "SELECT count(*) AS n FROM raw_messages") == [{"n": 0}]


@pytest.fixture
def fake_g82_api() -> Iterator[str]:
    """A real HTTP server on localhost that answers every GET with one JSON document."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = b'{"points": [{"id": "B82.R204.Temp", "value": 21.5}]}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/api/values"
    server.shutdown()
    server.server_close()


def wait_for_poll(client: TestClient, key: str) -> dict:
    """The g82 entry of the health check once `key` is set; the poller runs in the background."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state = client.get("/api/v1/health").json()["polls"]["g82"]
        if state[key] is not None:
            return state
        time.sleep(0.02)
    raise AssertionError(f"the poller set no {key} within 5 s")


def test_g82_is_polled_and_stored(settings: Settings, clean_db: str, fake_g82_api: str) -> None:
    polling = settings.model_copy(update={"g82_api_url": fake_g82_api, "g82_poll_interval_s": 0.05})
    with TestClient(create_app(polling)) as client:
        state = wait_for_poll(client, "last_ok")

    assert state["url"] == fake_g82_api
    assert state["last_error"] is None
    stored = sql(clean_db, "SELECT DISTINCT source, path, parse_status FROM raw_messages")
    assert stored == [{"source": "poll", "path": fake_g82_api, "parse_status": "pending"}]


def test_g82_api_key_stays_out_of_the_log(
    settings: Settings, clean_db: str, fake_g82_api: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with_key = fake_g82_api + "?apikey=k-123-secret"
    polling = settings.model_copy(update={"g82_api_url": with_key, "g82_poll_interval_s": 0.05})
    with TestClient(create_app(polling)) as client:
        state = wait_for_poll(client, "last_ok")

    assert state["url"] == fake_g82_api
    assert f"polling {fake_g82_api} every" in caplog.text
    # httpx logs every request with its full URL unless the app quiets it
    assert "k-123-secret" not in caplog.text


def test_g82_failure_is_reported_in_health(settings: Settings, clean_db: str) -> None:
    unreachable = "http://127.0.0.1:9/api/values"  # the discard port: nothing listens
    polling = settings.model_copy(update={"g82_api_url": unreachable})
    with TestClient(create_app(polling)) as client:
        state = wait_for_poll(client, "last_error")
        health = client.get("/api/v1/health")

    assert health.status_code == 200  # the API itself still works
    assert state["last_ok"] is None
    assert sql(clean_db, "SELECT count(*) AS n FROM raw_messages") == [{"n": 0}]


# --- REST for Unity ---------------------------------------------------------------


def test_nodes(client: TestClient, clean_db: str) -> None:
    post(client, body(node_id=18))
    post(client, body(node_id=42))  # not in the room table
    post(client, body(node_id=4))
    sql(
        clean_db,
        "UPDATE nodes SET last_seen = now() - interval '31 seconds' WHERE node_id = '42'",
    )

    nodes = client.get("/api/v1/nodes").json()

    by_id = {n["node_id"]: n for n in nodes}
    # IDs are text; numeric ones are still listed in numeric order.
    assert [n["node_id"] for n in nodes] == ["4", "18", "19", "42"]
    assert by_id["18"]["room"] == "G29-312"
    assert by_id["18"]["online"] is True
    assert by_id["18"]["last_seen"].endswith("Z")
    assert by_id["19"] == {
        "building": "g29",
        "node_id": "19",
        "room": "G29-314",
        "last_seen": None,
        "online": False,
    }
    assert by_id["42"]["room"] is None
    assert by_id["42"]["online"] is False


def test_latest_uses_measurement_time(client: TestClient) -> None:
    temperature = [{"sensor": "sht3x", "quantity": "temperature", "value": 0, "unit": "C"}]
    # Sent later, but measured earlier: must not win.
    newer = [{**temperature[0], "value": 22.0}]
    older = [{**temperature[0], "value": 11.0}]
    post(client, body(measured_at=at(10), readings=newer, errors=[]))
    post(client, body(measured_at=at(5), readings=older, errors=[]))
    post(client, body(measured_at=at(1), errors=[]))

    latest = client.get("/api/v1/nodes/g29/18/latest").json()

    by_key = {(r["sensor"], r["quantity"]): r for r in latest}
    assert len(latest) == 5  # one per sensor + quantity
    assert by_key[("sht3x", "temperature")]["value"] == 22.0
    assert by_key[("sht3x", "temperature")]["ts"] == at(10)
    assert by_key[("bme680", "pressure")]["ts"] == at(1)


def test_readings_history(client: TestClient) -> None:
    for minute in range(1, 6):
        post(client, body(measured_at=at(minute), seq=minute))

    url = "/api/v1/nodes/g29/18/readings"
    all_rows = client.get(url).json()
    assert len(all_rows) == 25
    times = [r["ts"] for r in all_rows]
    assert times == sorted(times, reverse=True)  # newest first

    temperature = client.get(url, params={"quantity": "temperature"}).json()
    assert len(temperature) == 10
    assert {r["quantity"] for r in temperature} == {"temperature"}
    assert set(temperature[0]) == {
        "id",
        "sensor",
        "quantity",
        "value",
        "unit",
        "ts",
        "measured_at",
        "received_at",
        "experiment_id",
        "raw_id",
    }

    window = client.get(url, params={"quantity": "temperature", "from": at(2), "to": at(4)}).json()
    assert sorted({r["ts"] for r in window}) == [at(2), at(3)]  # from inclusive, to exclusive

    limited = client.get(url, params={"limit": 3}).json()
    assert [r["ts"] for r in limited] == [at(5)] * 3

    assert client.get(url, params={"limit": 5001}).status_code == 422
    assert client.get(url, params={"limit": 0}).status_code == 422


def test_paging_loses_and_repeats_nothing(client: TestClient) -> None:
    for minute in range(1, 8):  # 7 packets with 5 values each, all with one time per packet
        post(client, body(measured_at=at(minute), seq=minute))
    url = "/api/v1/nodes/g29/18/readings"
    everything = client.get(url).json()
    assert len(everything) == 35

    for query in ({}, {"quantity": "temperature"}):
        expected = client.get(url, params=query).json()
        paged: list[dict] = []
        page = client.get(url, params={**query, "limit": 3}).json()  # ends inside a packet
        while page:
            paged += page
            after = {"to": page[-1]["ts"], "before_id": page[-1]["id"]}
            page = client.get(url, params={**query, **after, "limit": 3}).json()
        assert paged == expected


def test_before_id_needs_to(client: TestClient) -> None:
    post(client, body())
    url = "/api/v1/nodes/g29/18/readings"
    assert client.get(url, params={"before_id": 3}).status_code == 422
    assert client.get(url, params={"before_id": 0, "to": at(1)}).status_code == 422


@pytest.mark.parametrize("wrong", ["2036-01-01T00:00:00Z", "1970-01-01T00:00:05Z"])
def test_wrong_clock_does_not_freeze_latest(client: TestClient, wrong: str) -> None:
    def temperature(value: float) -> list[dict]:
        return [{"sensor": "sht3x", "quantity": "temperature", "value": value, "unit": "C"}]

    assert post(client, body(readings=temperature(20.0))).status_code == 201
    assert post(client, body(measured_at=wrong, readings=temperature(99.0))).status_code == 201
    url = "/api/v1/nodes/g29/18/latest"
    assert client.get(url).json()[0]["value"] == 99.0  # the value counts, its time does not

    assert post(client, body(readings=temperature(21.0))).status_code == 201
    assert client.get(url).json()[0]["value"] == 21.0


@pytest.mark.parametrize("edge", ["0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-05:00"])
def test_measured_at_at_the_edge_of_the_calendar(client: TestClient, edge: str) -> None:
    assert post(client, body(measured_at=edge)).status_code == 201


def test_unpaired_surrogate_is_stored(client: TestClient, clean_db: str) -> None:
    data = b'{"v": 1, "x": "\\ud800"}'

    assert post(client, data).status_code == 422

    [raw] = sql(clean_db, "SELECT payload, payload_text, parse_status FROM raw_messages")
    assert raw == {"payload": None, "payload_text": data.decode(), "parse_status": "failed"}


def test_readings_time_without_offset_is_utc(client: TestClient) -> None:
    post(client, body(measured_at=at(3)))

    rows = client.get(
        "/api/v1/nodes/g29/18/readings", params={"from": at(3).removesuffix("Z")}
    ).json()

    assert len(rows) == 5


def test_unknown_node(client: TestClient) -> None:
    assert client.get("/api/v1/nodes/g29/77/latest").status_code == 404
    assert client.get("/api/v1/nodes/g29/77/readings").status_code == 404
    assert client.get("/api/v1/nodes/g82/18/latest").status_code == 404
    # Configured but silent so far: known, just no data.
    assert client.get("/api/v1/nodes/g29/19/latest").json() == []
    # Not a possible node ID: rejected before the database is asked.
    assert client.get("/api/v1/nodes/g29/a%20b/latest").status_code == 422
    assert client.get(f"/api/v1/nodes/g29/{'x' * 65}/latest").status_code == 422


# --- WebSocket ----------------------------------------------------------------------


def test_websocket_snapshot_then_batches(client: TestClient) -> None:
    post(client, body(measured_at=at(1)))

    with client.websocket_connect("/api/v1/ws") as ws:
        snapshot = ws.receive_json()
        assert snapshot["v"] == 1
        assert snapshot["type"] == "snapshot"
        nodes = {n["node_id"]: n for n in snapshot["nodes"]}
        assert set(nodes) == {"18", "19"}
        assert nodes["18"]["room"] == "G29-312"
        assert nodes["18"]["online"] is True
        assert len(nodes["18"]["latest"]) == 5
        assert nodes["19"]["latest"] == []

        readings = [{"sensor": "sht3x", "quantity": "temperature", "value": 20.5, "unit": "C"}]
        errors = [{"sensor": "bme680", "quantity": None, "code": "no_response"}]
        assert post(client, body(readings=readings, errors=errors)).status_code == 201

        batch = ws.receive_json()
        assert batch["v"] == 1
        assert batch["type"] == "batch"
        assert (batch["building"], batch["node_id"], batch["room"]) == ("g29", "18", "G29-312")
        assert batch["readings"] == readings
        assert batch["errors"] == errors
        assert datetime.fromisoformat(batch["ts"]) > datetime.now(UTC) - timedelta(minutes=1)

        post(client, b"broken")  # failed packets are not broadcast
        post(client, json.dumps(packet(node_id=19)).encode())
        assert ws.receive_json()["node_id"] == "19"


def test_websocket_client_is_removed_after_disconnect(client: TestClient) -> None:
    hub = client.app.state.hub

    with client.websocket_connect("/api/v1/ws") as ws:
        ws.receive_json()
        assert hub.client_count == 1

    for _ in range(50):
        if hub.client_count == 0:
            break
        time.sleep(0.02)
    assert hub.client_count == 0

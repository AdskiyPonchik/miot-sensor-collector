"""Integration tests of the HTTP and WebSocket API on the test database."""

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from miot_collector.config import Settings
from miot_collector.main import create_app
from miot_collector.proc.http import MAX_BODY_BYTES
from tests.conftest import G82_TOKEN, sql
from tests.packets import body, packet

INGEST = "/api/v1/ingest/g29"
INGEST_G82 = "/api/v1/ingest/g82"
JSON = {"Content-Type": "application/json"}


def post(client: TestClient, data: bytes, path: str = INGEST):
    return client.post(path, content=data, headers=JSON)


def at(minute: int, second: int = 0) -> str:
    return f"2026-12-06T15:{minute:02d}:{second:02d}Z"


# --- health and ingest ------------------------------------------------------------


def test_health(client: TestClient) -> None:
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": True}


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
        assert health.json() == {"status": "degraded", "db": False}

        assert client.get("/api/v1/nodes").status_code == 503


# --- G82 (Siemens) ---------------------------------------------------------------


def post_g82(client: TestClient, data: bytes, token: str | None = G82_TOKEN):
    headers = dict(JSON)
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return client.post(INGEST_G82, content=data, headers=headers)


def test_g82_json_is_stored_pending(client: TestClient, clean_db: str) -> None:
    response = post_g82(client, b'[{"point": "B82.R1.Temp", "value": 21.5}]')

    assert response.status_code == 202
    assert response.json() == {"raw_id": 1, "status": "pending"}
    [raw] = sql(clean_db, "SELECT path, payload, payload_text, parse_status FROM raw_messages")
    assert raw == {
        "path": INGEST_G82,
        "payload": [{"point": "B82.R1.Temp", "value": 21.5}],
        "payload_text": None,
        "parse_status": "pending",
    }
    assert sql(clean_db, "SELECT count(*) AS n FROM readings") == [{"n": 0}]
    assert sql(clean_db, "SELECT count(*) AS n FROM nodes WHERE building = 'g82'") == [{"n": 0}]


def test_g82_not_json_is_stored_failed(client: TestClient, clean_db: str) -> None:
    response = post_g82(client, b"<xml/>")

    assert response.status_code == 422
    assert response.json()["status"] == "failed"
    assert sql(clean_db, "SELECT payload_text, parse_status FROM raw_messages") == [
        {"payload_text": "<xml/>", "parse_status": "failed"}
    ]


def test_g82_without_right_token_stores_nothing(client: TestClient, clean_db: str) -> None:
    for token in (None, "wrong"):
        response = post_g82(client, b"{}", token=token)

        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"
    assert sql(clean_db, "SELECT count(*) AS n FROM raw_messages") == [{"n": 0}]


def test_g82_token_is_checked_before_the_size(client: TestClient) -> None:
    response = post_g82(client, b" " * (MAX_BODY_BYTES + 1), token="wrong")

    assert response.status_code == 401


def test_g82_without_configured_token_rejects_all(settings: Settings, clean_db: str) -> None:
    unset = settings.model_copy(update={"g82_token": None})
    with TestClient(create_app(unset)) as client:
        assert post_g82(client, b"{}").status_code == 401
        assert post_g82(client, b"{}", token="").status_code == 401
        assert post(client, body()).status_code == 201  # G29 needs no token
    assert sql(clean_db, "SELECT count(*) AS n FROM raw_messages") == [{"n": 1}]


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


def test_readings_time_without_offset_is_utc(client: TestClient) -> None:
    post(client, body(measured_at=at(3)))

    rows = client.get(
        "/api/v1/nodes/g29/18/readings", params={"from": "2026-12-06T15:03:00"}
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

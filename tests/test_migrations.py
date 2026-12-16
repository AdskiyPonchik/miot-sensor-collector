"""Integration tests of the migrations on the test database, down and up again."""

from datetime import UTC, datetime, timedelta

import pytest
from alembic import command

from tests.conftest import migrate, sql

T0 = datetime(2026, 12, 6, 15, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


def readings_indexes(url: str) -> list[str]:
    rows = sql(url, "SELECT indexname FROM pg_indexes WHERE tablename = 'readings' ORDER BY 1")
    return [row["indexname"] for row in rows]


def test_0002_fills_latest_readings_from_the_history(clean_db: str) -> None:
    migrate(clean_db, command.downgrade, "0001")
    try:
        assert readings_indexes(clean_db) == ["readings_node_q_time", "readings_pkey"]
        assert sql(clean_db, "SELECT to_regclass('latest_readings') AS t") == [{"t": None}]

        sql(clean_db, "INSERT INTO nodes (building, node_id) VALUES ('g29', 18), ('g29', 19)")
        [raw] = sql(clean_db, "INSERT INTO raw_messages (source) VALUES ('http') RETURNING id")
        sql(
            clean_db,
            """
            INSERT INTO readings
                (raw_id, building, node_id, sensor, quantity, value, unit, measured_at, received_at)
            VALUES
                (:raw, 'g29', 18, 'sht3x', 'temperature', 20.0, 'C', :t0, :t0),
                (:raw, 'g29', 18, 'sht3x', 'temperature', 21.0, 'C', NULL, :t10),
                (:raw, 'g29', 18, 'sht3x', 'temperature', 19.0, 'C', :early, :t20),
                (:raw, 'g29', 18, 'bme680', 'pressure', 1000.0, 'hPa', :t0, :t0),
                (:raw, 'g29', 18, 'bme680', 'pressure', 1001.0, 'hPa', :t0, :t0),
                (:raw, 'g29', 19, 'sht3x', 'humidity', 40.0, '%RH', NULL, :t5)
            """,
            raw=raw["id"],
            t0=T0,
            t5=T0 + 5 * MINUTE,
            t10=T0 + 10 * MINUTE,
            t20=T0 + 20 * MINUTE,
            early=T0 - 10 * MINUTE,
        )

        migrate(clean_db, command.upgrade, "head")
    finally:
        migrate(clean_db, command.upgrade, "head")  # the other tests need the newest schema

    assert sql(
        clean_db,
        "SELECT node_id, sensor, quantity, value, ts FROM latest_readings ORDER BY node_id, sensor",
    ) == [
        # Same time twice: the reading stored later.
        {"node_id": "18", "sensor": "bme680", "quantity": "pressure", "value": 1001.0, "ts": T0},
        # The newest measurement, not the one that arrived last.
        {
            "node_id": "18",
            "sensor": "sht3x",
            "quantity": "temperature",
            "value": 21.0,
            "ts": T0 + 10 * MINUTE,
        },
        {
            "node_id": "19",
            "sensor": "sht3x",
            "quantity": "humidity",
            "value": 40.0,
            "ts": T0 + 5 * MINUTE,
        },
    ]
    assert readings_indexes(clean_db) == ["readings_node_q_ts", "readings_node_ts", "readings_pkey"]


def column_types(url: str) -> dict[str, str]:
    rows = sql(
        url,
        """
        SELECT table_name, data_type FROM information_schema.columns
        WHERE column_name = 'node_id' AND table_schema = 'public'
        """,
    )
    return {row["table_name"]: row["data_type"] for row in rows}


def foreign_keys(url: str) -> list[str]:
    rows = sql(url, "SELECT conname FROM pg_constraint WHERE contype = 'f' ORDER BY 1")
    return [row["conname"] for row in rows]


ALL_FOREIGN_KEYS = [
    "latest_readings_building_node_id_fkey",
    "readings_building_node_id_fkey",
    "readings_raw_id_fkey",
]


def test_0003_turns_node_ids_into_text(clean_db: str) -> None:
    migrate(clean_db, command.downgrade, "0002")
    try:
        assert set(column_types(clean_db).values()) == {"smallint"}
        sql(clean_db, "INSERT INTO nodes (building, node_id, room) VALUES ('g29', 18, 'G29-312')")
        [raw] = sql(clean_db, "INSERT INTO raw_messages (source) VALUES ('http') RETURNING id")
        sql(
            clean_db,
            """
            INSERT INTO readings (raw_id, building, node_id, sensor, quantity, value, unit,
                                  received_at)
            VALUES (:raw, 'g29', 18, 'sht3x', 'temperature', 21.0, 'C', :t0)
            """,
            raw=raw["id"],
            t0=T0,
        )
        sql(
            clean_db,
            """
            INSERT INTO latest_readings (building, node_id, sensor, quantity, value, unit, ts)
            VALUES ('g29', 18, 'sht3x', 'temperature', 21.0, 'C', :t0)
            """,
            t0=T0,
        )

        migrate(clean_db, command.upgrade, "head")
    finally:
        migrate(clean_db, command.upgrade, "head")

    assert column_types(clean_db) == {
        "nodes": "text",
        "readings": "text",
        "latest_readings": "text",
    }
    assert sql(clean_db, "SELECT node_id, room FROM nodes") == [
        {"node_id": "18", "room": "G29-312"}
    ]
    assert sql(clean_db, "SELECT node_id FROM readings") == [{"node_id": "18"}]
    assert sql(clean_db, "SELECT node_id FROM latest_readings") == [{"node_id": "18"}]
    assert foreign_keys(clean_db) == ALL_FOREIGN_KEYS
    # A data point name of a building automation system fits now.
    sql(clean_db, "INSERT INTO nodes (building, node_id) VALUES ('g82', 'AHU-1.supply_temp')")


def test_0003_downgrade_keeps_numeric_ids(clean_db: str) -> None:
    sql(clean_db, "INSERT INTO nodes (building, node_id) VALUES ('g29', '18')")

    migrate(clean_db, command.downgrade, "0002")
    try:
        assert sql(clean_db, "SELECT node_id FROM nodes") == [{"node_id": 18}]
        assert foreign_keys(clean_db) == ALL_FOREIGN_KEYS
    finally:
        migrate(clean_db, command.upgrade, "head")


def test_0003_downgrade_with_text_ids_fails_and_changes_nothing(clean_db: str) -> None:
    sql(clean_db, "INSERT INTO nodes (building, node_id) VALUES ('g82', 'AHU-1.supply_temp')")

    with pytest.raises(Exception, match="invalid input syntax"):
        migrate(clean_db, command.downgrade, "0002")

    assert sql(clean_db, "SELECT version_num FROM alembic_version") == [{"version_num": "0003"}]
    assert column_types(clean_db)["nodes"] == "text"
    assert sql(clean_db, "SELECT node_id FROM nodes") == [{"node_id": "AHU-1.supply_temp"}]

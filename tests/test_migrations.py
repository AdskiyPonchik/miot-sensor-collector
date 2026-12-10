"""Integration test of migration 0002 on the test database, down and up again."""

from datetime import UTC, datetime, timedelta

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
        {"node_id": 18, "sensor": "bme680", "quantity": "pressure", "value": 1001.0, "ts": T0},
        # The newest measurement, not the one that arrived last.
        {
            "node_id": 18,
            "sensor": "sht3x",
            "quantity": "temperature",
            "value": 21.0,
            "ts": T0 + 10 * MINUTE,
        },
        {
            "node_id": 19,
            "sensor": "sht3x",
            "quantity": "humidity",
            "value": 40.0,
            "ts": T0 + 5 * MINUTE,
        },
    ]
    assert readings_indexes(clean_db) == ["readings_node_q_ts", "readings_node_ts", "readings_pkey"]

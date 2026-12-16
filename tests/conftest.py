"""Fixtures for the integration tests.

They run against the database `miot_test` in the same Postgres as the app
(`docker compose up -d db`). The database is created and migrated once per
run and emptied before every test. Without a reachable Postgres these tests
are skipped; the unit tests still run.
"""

import asyncio
import concurrent.futures
import json
import os
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from miot_collector.config import Settings, get_settings
from miot_collector.db import make_engine, make_sessionmaker
from miot_collector.main import create_app
from miot_collector.repo import Repo

ROOT = Path(__file__).resolve().parents[1]

G82_TOKEN = "test-g82-token"

TEST_ROOMS = [
    {"building": "g29", "node_id": "18", "room": "G29-312"},
    {"building": "g29", "node_id": 19, "room": "G29-314"},  # a number is accepted too
]


def run_in_thread[T](make_coro: Callable[[], Coroutine[Any, Any, T]]) -> T:
    """Run a coroutine on its own event loop in a fresh thread, from any test."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(make_coro())).result()


def _test_db_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        return url
    app_url = make_url(get_settings().database_url)
    return app_url.set(database="miot_test").render_as_string(hide_password=False)


async def _create_database(url: str) -> None:
    target = make_url(url)
    admin = create_async_engine(target.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            exists = await conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": target.database},
            )
            if not exists:
                await conn.execute(text(f'CREATE DATABASE "{target.database}"'))
    finally:
        await admin.dispose()


async def _execute(url: str, sql: str, params: dict | None = None) -> list[dict]:
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            result = await conn.execute(text(sql), params or {})
            return [dict(row) for row in result.mappings()] if result.returns_rows else []
    finally:
        await engine.dispose()


def sql(url: str, statement: str, **params: Any) -> list[dict]:
    """Run one SQL statement against the test database; rows as dicts."""
    return run_in_thread(lambda: _execute(url, statement, params))


def migrate(url: str, action: Callable[[Config, str], None], revision: str) -> None:
    """Run an Alembic command (`command.upgrade`, `command.downgrade`) on a database.

    In a fresh thread, because migrations/env.py starts its own event loop.
    """
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    config.attributes["configure_logger"] = False  # keep pytest's log capture working
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(action, config, revision).result()


@pytest.fixture(scope="session")
def db_url() -> str:
    url = _test_db_url()
    try:
        run_in_thread(lambda: _create_database(url))
    except (OSError, SQLAlchemyError) as e:
        reason = f"test Postgres not reachable at {url} ({e}); run `docker compose up -d db`"
        if os.environ.get("CI"):
            # In a pipeline a missing database is an error: skipping would
            # leave only the unit tests and still look green.
            pytest.fail(reason)
        pytest.skip(reason)

    migrate(url, command.upgrade, "head")
    return url


@pytest.fixture
def clean_db(db_url: str) -> str:
    sql(db_url, "TRUNCATE latest_readings, readings, nodes, raw_messages RESTART IDENTITY CASCADE")
    return db_url


@pytest.fixture
def rooms_file(tmp_path: Path) -> Path:
    path = tmp_path / "node_rooms.json"
    path.write_text(json.dumps(TEST_ROOMS))
    return path


@pytest.fixture
def settings(clean_db: str, rooms_file: Path) -> Settings:
    return Settings(
        _env_file=None,
        database_url=clean_db,
        node_rooms_path=rooms_file,
        offline_after_s=30,
        g82_token=G82_TOKEN,
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.fixture
async def engine(clean_db: str) -> AsyncIterator[AsyncEngine]:
    engine = make_engine(clean_db)
    yield engine
    await engine.dispose()


@pytest.fixture
def repo(engine: AsyncEngine) -> Repo:
    return Repo(make_sessionmaker(engine))

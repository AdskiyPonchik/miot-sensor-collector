"""Tests of G82: the polling transport (PollProc) and G82Proc's raw-only parsing.

The API is faked with httpx.MockTransport. The tests that store answers use
the test database; the others stop before anything is stored.
"""

import asyncio
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from miot_collector.live import LiveHub
from miot_collector.proc import poll
from miot_collector.proc.base import ParseError, RawMessage
from miot_collector.proc.g82 import G82Proc
from miot_collector.proc.poll import without_secrets
from miot_collector.repo import Repo

URL = "https://user:secret@bas.example.org:8443/api/g82/values?apikey=k3y#top"
PUBLIC_URL = "https://bas.example.org:8443/api/g82/values"
ANSWER = b'[{"point": "B82.R204.Temp", "value": 21.5}]'


def g82(repo: Repo | None = None, hub: LiveHub | None = None, **kwargs) -> G82Proc:
    kwargs.setdefault("url", URL)
    kwargs.setdefault("interval_s", 30)
    return G82Proc(repo, hub or LiveHub(), **kwargs)  # type: ignore[arg-type]


def api(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def answer(content: bytes = ANSWER, status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=content)

    return handler


async def rows(engine: AsyncEngine, sql: str) -> list[dict]:
    async with engine.connect() as conn:
        return [dict(r) for r in (await conn.execute(text(sql))).mappings()]


# --- parse --------------------------------------------------------------------------


def message(body: bytes) -> RawMessage:
    return RawMessage(source="poll", path=PUBLIC_URL, body=body, received_at=datetime.now(UTC))


@pytest.mark.parametrize("body", [b'{"any": "object"}', b"[1, 2, 3]", b'"text"', b"null"])
def test_any_json_stays_pending(body: bytes) -> None:
    assert g82().parse(message(body)) is None


@pytest.mark.parametrize("body", [b"", b"{oops", b"<xml/>", b'{"x": NaN}'])
def test_not_json_fails(body: bytes) -> None:
    with pytest.raises(ParseError, match="not valid JSON"):
        g82().parse(message(body))


# --- what leaves the settings -------------------------------------------------------


def test_url_without_secrets() -> None:
    assert without_secrets(URL) == PUBLIC_URL
    assert without_secrets("http://10.0.0.5/values") == "http://10.0.0.5/values"


# --- one request ----------------------------------------------------------------------


async def test_answer_is_stored_pending(repo: Repo, engine: AsyncEngine) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=ANSWER)

    # Credentials either in the URL (user, password, query) or as headers; here
    # a header and an API key in the query.
    url = "https://bas.example.org:8443/api/g82/values?apikey=k3y"
    proc = g82(repo, url=url, headers={"Authorization": "Bearer t0ken"})
    async with api(handler) as client:
        result = await proc.poll_once(client)

    assert result is not None and result.status == "pending"
    [request] = seen
    assert request.method == "GET"
    assert str(request.url) == url
    assert request.headers["authorization"] == "Bearer t0ken"
    [raw] = await rows(engine, "SELECT source, path, payload, parse_status FROM raw_messages")
    assert raw == {
        "source": "poll",
        "path": PUBLIC_URL,  # no password, no API key in the database
        "payload": [{"point": "B82.R204.Temp", "value": 21.5}],
        "parse_status": "pending",
    }
    assert await rows(engine, "SELECT * FROM nodes") == []
    assert proc.state.last_ok is not None
    assert proc.state.last_error is None


async def test_answer_that_is_not_json_is_stored_failed(repo: Repo, engine: AsyncEngine) -> None:
    proc = g82(repo)
    async with api(answer(b"<html>maintenance</html>")) as client:
        result = await proc.poll_once(client)

    assert result is not None and result.status == "failed"
    assert await rows(engine, "SELECT payload_text, parse_status FROM raw_messages") == [
        {"payload_text": "<html>maintenance</html>", "parse_status": "failed"}
    ]


@pytest.mark.parametrize(
    ("handler", "error"),
    [
        (answer(status=401), "HTTP 401"),
        (answer(status=503), "HTTP 503"),
        (answer(b" " * (poll.MAX_ANSWER_BYTES + 1)), "larger than"),
    ],
)
async def test_unusable_answer_stores_nothing(handler, error: str) -> None:
    proc = g82()  # no repository: nothing may be stored
    async with api(handler) as client:
        assert await proc.poll_once(client) is None

    assert error in (proc.state.last_error or "")
    assert proc.state.last_error_at is not None
    assert proc.state.last_ok is None


async def test_unreachable_api_stores_nothing(caplog: pytest.LogCaptureFixture) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    proc = g82()
    async with api(refuse) as client:
        assert await proc.poll_once(client) is None
        assert await proc.poll_once(client) is None

    assert proc.state.last_error == "connection refused"
    # The failure is logged once, not on every request.
    assert sum("polling" in r.message and "failed" in r.message for r in caplog.records) == 1


async def test_recovery_clears_the_error(repo: Repo) -> None:
    answers = iter([answer(status=500), answer()])

    def handler(request: httpx.Request) -> httpx.Response:
        return next(answers)(request)

    proc = g82(repo)
    async with api(handler) as client:
        await proc.poll_once(client)
        assert proc.state.last_error == "HTTP 500"
        await proc.poll_once(client)

    assert proc.state.last_error is None
    assert proc.state.last_ok is not None


# --- the loop ---------------------------------------------------------------------


async def test_run_polls_at_the_interval_until_cancelled() -> None:
    times: list[float] = []
    loop = asyncio.get_running_loop()

    def handler(request: httpx.Request) -> httpx.Response:
        times.append(loop.time())
        return httpx.Response(503)  # nothing is stored, no database needed

    proc = g82(interval_s=0.05)
    async with api(handler) as client:
        task = asyncio.create_task(proc.run(client))
        await asyncio.sleep(0.23)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert 4 <= len(times) <= 6
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    assert all(gap >= 0.04 for gap in gaps)


async def test_run_survives_an_unexpected_error(monkeypatch: pytest.MonkeyPatch) -> None:
    proc = g82(interval_s=0.01)
    calls = 0

    async def broken(client: httpx.AsyncClient) -> None:
        nonlocal calls
        calls += 1
        raise RuntimeError("bug")

    monkeypatch.setattr(proc, "poll_once", broken)
    async with api(answer()) as client:
        task = asyncio.create_task(proc.run(client))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert calls >= 2

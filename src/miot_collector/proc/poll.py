"""PollProc: the polling transport. GET an API at a fixed interval -> RawMessage -> handle().

The counterpart of HTTPProc: there the source sends its data to us, here the
backend fetches it. Every answer of the API is stored, like a received packet,
and goes through the same pipeline.
"""

import asyncio
import logging
from abc import ABC
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import httpx

from miot_collector.proc.base import DB_ERRORS, HandleResult, Proc, RawMessage

if TYPE_CHECKING:
    from miot_collector.live import LiveHub
    from miot_collector.repo import Repo

log = logging.getLogger(__name__)

# Larger answers are not stored. ASSUMPTION: the API returns the current values
# of one building, far below this; revisit once a sample of the answer is known.
MAX_ANSWER_BYTES = 1024 * 1024


class PollError(Exception):
    """The API gave no usable answer this time; nothing is stored."""


def without_secrets(url: str) -> str:
    """The URL without user, password, query and fragment, for logs and raw_messages.

    An API key may be part of the query, so it never leaves the settings.
    """
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.port is not None:
        host = f"{host}:{parts.port}"
    return f"{parts.scheme}://{host}{parts.path}"


@dataclass(slots=True)
class PollState:
    """What the health check reports about one poller."""

    url: str
    last_ok: datetime | None = None
    last_error: str | None = None
    last_error_at: datetime | None = None


class PollProc(Proc, ABC):
    source = "poll"

    def __init__(
        self,
        repo: "Repo",
        hub: "LiveHub",
        *,
        url: str,
        interval_s: float,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(repo, hub)
        self.url = url
        self.interval_s = interval_s
        self.headers = headers or {}
        self.state = PollState(url=without_secrets(url))

    async def _fetch(self, client: httpx.AsyncClient) -> bytes:
        async with client.stream("GET", self.url, headers=self.headers) as response:
            if response.status_code != 200:
                raise PollError(f"HTTP {response.status_code}")
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > MAX_ANSWER_BYTES:
                    raise PollError(f"answer is larger than {MAX_ANSWER_BYTES} bytes")
                chunks.append(chunk)
            return b"".join(chunks)

    def _failed(self, error: str) -> None:
        if self.state.last_error is None:  # log a change, not every repetition
            log.warning("polling %s failed: %s", self.state.url, error)
        self.state.last_error = error
        self.state.last_error_at = datetime.now(UTC)

    def _succeeded(self, at: datetime) -> None:
        if self.state.last_error is not None:
            log.info("polling %s works again", self.state.url)
        self.state.last_ok = at
        self.state.last_error = None

    async def poll_once(self, client: httpx.AsyncClient) -> HandleResult | None:
        """Fetch the API once and run the answer through the pipeline.

        Returns None when nothing was stored: no answer, an error status, an
        answer that is too large, or no database.
        """
        try:
            body = await self._fetch(client)
        except (httpx.HTTPError, PollError) as e:
            self._failed(str(e) or type(e).__name__)
            return None
        received_at = datetime.now(UTC)
        msg = RawMessage(
            source=self.source, path=self.state.url, body=body, received_at=received_at
        )
        try:
            result = await self.handle(msg)
        except DB_ERRORS:
            log.exception("database error while storing the answer of %s", self.state.url)
            self._failed("database unavailable")
            return None
        self._succeeded(received_at)
        return result

    async def run(self, client: httpx.AsyncClient) -> None:
        """Poll forever, one request every `interval_s` seconds, until cancelled."""
        loop = asyncio.get_running_loop()
        log.info("polling %s every %g s", self.state.url, self.interval_s)
        while True:
            started = loop.time()
            try:
                await self.poll_once(client)
            except Exception:  # a bug must not end the polling for good
                log.exception("unexpected error while polling %s", self.state.url)
            await asyncio.sleep(max(0.0, self.interval_s - (loop.time() - started)))

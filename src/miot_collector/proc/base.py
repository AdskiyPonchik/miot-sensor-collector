"""Proc: the pipeline every packet goes through. Save first, then parse."""

import json
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, ClassVar, Literal, NoReturn, final

from sqlalchemy.exc import SQLAlchemyError

from miot_collector.schemas import ReadingBatch

if TYPE_CHECKING:
    from miot_collector.live import LiveHub
    from miot_collector.repo import Repo

log = logging.getLogger(__name__)

# What counts as "the database is unavailable": driver and SQLAlchemy errors,
# refused connections and timeouts (both are OSError).
DB_ERRORS = (SQLAlchemyError, OSError)


@dataclass(frozen=True, slots=True)
class RawMessage:
    """A packet exactly as the transport received it."""

    source: str  # 'http' or 'poll'
    path: str  # '/api/v1/ingest/g29', or the URL that was polled
    body: bytes
    received_at: datetime


class ParseError(Exception):
    """The packet cannot be turned into a ReadingBatch. The raw packet stays stored."""


@dataclass(frozen=True, slots=True)
class HandleResult:
    raw_id: int
    status: Literal["ok", "failed", "pending"]
    error: str | None = None


class Proc(ABC):
    """Owns the whole pipeline (`handle`). Subclasses only say how to parse.

    Transport classes turn whatever they get into a RawMessage and call
    `handle`: HTTPProc for sources that post to us, PollProc for APIs the
    backend fetches. Building classes (MIoTProc, G82Proc) implement `parse`.
    """

    building: ClassVar[str]  # 'g29'
    source: ClassVar[str]  # 'http' or 'poll'

    def __init__(self, repo: "Repo", hub: "LiveHub") -> None:
        self.repo = repo
        self.hub = hub

    @final
    async def handle(self, msg: RawMessage) -> HandleResult:
        raw_id = await self.repo.save_raw(msg)  # 1. always, and first
        try:
            batch = self.parse(msg)  # 2. building format -> ReadingBatch
        except ParseError as e:
            await self.repo.mark_failed(raw_id, str(e))  # the data is already stored
            log.warning("parse failed raw_id=%s: %s", raw_id, e)
            return HandleResult(raw_id, "failed", str(e))
        if batch is None:  # no parser for this format yet: the raw packet stays pending
            return HandleResult(raw_id, "pending")
        room = await self.repo.save_batch(raw_id, batch)  # 3. nodes + readings + raw ok
        self.hub.publish(batch, room)  # 4. live data for WebSocket clients, no waiting
        return HandleResult(raw_id, "ok")

    @abstractmethod
    def parse(self, msg: RawMessage) -> ReadingBatch | None:
        """Turn the raw packet into a ReadingBatch or raise ParseError.

        None means the packet is accepted but its format has no parser yet; it
        stays in raw_messages with parse_status 'pending'.
        """


def _reject_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} is not allowed in JSON")


def _has_nul(value: Any) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any("\x00" in k or _has_nul(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_has_nul(v) for v in value)
    return False


def decode_json(body: bytes) -> Any:
    """Parse a body as strict JSON that Postgres JSONB can store; ValueError otherwise.

    Rejects what Python's json module accepts but JSONB does not: NaN and
    Infinity (also as overflowing numbers like 1e999), NUL characters and
    unpaired surrogates ("\\ud800").
    """
    try:
        value = json.loads(body.decode("utf-8"), parse_constant=_reject_constant)
        # Fails on inf (1e999 was parsed as inf) and, in encode(), on unpaired
        # surrogates, which have no UTF-8 form.
        json.dumps(value, allow_nan=False, ensure_ascii=False).encode("utf-8")
        if _has_nul(value):
            raise ValueError("NUL characters are not allowed")
    except RecursionError as e:
        raise ValueError("JSON is nested too deeply") from e
    return value

"""HTTPProc: the HTTP POST transport. Body -> RawMessage -> handle() -> status code."""

import logging
from abc import ABC
from datetime import UTC, datetime

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from miot_collector.proc.base import Proc, RawMessage
from miot_collector.schemas import IngestResponse

log = logging.getLogger(__name__)

MAX_BODY_BYTES = 16 * 1024

# What counts as "the database is unavailable": driver and SQLAlchemy errors,
# refused connections and timeouts (both are OSError).
DB_ERRORS = (SQLAlchemyError, OSError)


async def read_body(request: Request, limit: int) -> bytes | None:
    """The request body, or None when it is longer than `limit` bytes."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        return None
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


# HTTP status of the answer for every outcome of Proc.handle().
STATUS_CODES = {"ok": 201, "pending": 202, "failed": 422}


class HTTPProc(Proc, ABC):
    source = "http"

    def authorized(self, request: Request) -> bool:
        """Whether the sender may post here. Open by default: the G29 nodes send no token."""
        return True

    async def ingest(self, request: Request) -> JSONResponse:
        if not self.authorized(request):
            log.warning(
                "rejected a packet on %s from %s: missing or wrong token",
                request.url.path,
                request.client.host if request.client else "?",
            )
            return JSONResponse(
                {"detail": "missing or wrong token"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        # Read the body as bytes, not through a pydantic body parameter: a
        # broken packet must still reach save_raw().
        received_at = datetime.now(UTC)
        body = await read_body(request, MAX_BODY_BYTES)
        if body is None:
            return JSONResponse(
                {"detail": f"body is larger than {MAX_BODY_BYTES} bytes"}, status_code=413
            )
        msg = RawMessage(
            source=self.source, path=request.url.path, body=body, received_at=received_at
        )
        try:
            result = await self.handle(msg)
        except DB_ERRORS:
            log.exception("database error while handling a packet on %s", msg.path)
            return JSONResponse({"detail": "database unavailable"}, status_code=503)

        response = IngestResponse(raw_id=result.raw_id, status=result.status, error=result.error)
        return JSONResponse(
            response.model_dump(exclude_none=True), status_code=STATUS_CODES[result.status]
        )

"""G82Proc: building G82, whose data Siemens posts from its own systems over the internet.

The format of the Siemens packets is not known yet, so nothing is parsed: every
JSON packet is stored as it arrived and stays in raw_messages with
parse_status 'pending'. Once a sample is there, parse() can be written and the
pending rows parsed again.
"""

import hmac
from typing import TYPE_CHECKING

from fastapi import Request

from miot_collector.proc.base import ParseError, RawMessage, decode_json
from miot_collector.proc.http import HTTPProc
from miot_collector.schemas import ReadingBatch

if TYPE_CHECKING:
    from miot_collector.live import LiveHub
    from miot_collector.repo import Repo


class G82Proc(HTTPProc):
    building = "g82"

    def __init__(self, repo: "Repo", hub: "LiveHub", token: str | None) -> None:
        super().__init__(repo, hub)
        # Without a configured token nobody may post here.
        self._token = token.encode() if token else None

    def authorized(self, request: Request) -> bool:
        # ASSUMPTION: Siemens sends a shared secret as `Authorization: Bearer <token>`,
        # which webhook senders can usually be configured to add.
        if self._token is None:
            return False
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        return scheme.lower() == "bearer" and hmac.compare_digest(
            value.strip().encode(), self._token
        )

    def parse(self, msg: RawMessage) -> ReadingBatch | None:
        # ASSUMPTION: any JSON value is accepted (object or array): the
        # architecture doc fixes JSON for G82, but not its structure.
        try:
            decode_json(msg.body)
        except ValueError as e:
            raise ParseError(f"body is not valid JSON: {e}") from e
        return None

"""G82Proc: building G82, whose building automation data the backend fetches from an API.

Every `G82_POLL_INTERVAL_S` seconds (30 by default) the backend sends a GET to
the university's API (`G82_API_URL`) and receives JSON. The format of the
answer is not known yet, so nothing is parsed: every answer is stored as it
arrived and stays in raw_messages with parse_status 'pending'. Once a sample
is there, parse() can be written and the pending rows parsed again.
"""

from miot_collector.proc.base import ParseError, RawMessage, decode_json
from miot_collector.proc.poll import PollProc
from miot_collector.schemas import ReadingBatch


class G82Proc(PollProc):
    building = "g82"

    def parse(self, msg: RawMessage) -> ReadingBatch | None:
        # ASSUMPTION: any JSON value is accepted (object or array): JSON is
        # fixed for G82, but not its structure.
        try:
            decode_json(msg.body)
        except ValueError as e:
            raise ParseError(f"answer is not valid JSON: {e}") from e
        return None

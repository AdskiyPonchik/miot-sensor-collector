"""MIoTProc: the packet format of the G29 (FIN) nodes, contract v1."""

import logging
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError

from miot_collector.proc.base import ParseError, RawMessage, decode_json
from miot_collector.proc.http import HTTPProc
from miot_collector.schemas import UNSET_NODE_IDS, PacketV1, ReadingBatch

log = logging.getLogger(__name__)

# How far a node's clock may be from the arrival time. Outside this window the
# clock is wrong (not set yet: 1970; or far in the future) and the arrival time
# is used. One packet "from 2036" would otherwise stay the newest value of its
# node for years. The past is wider, so that a packet that was held back during
# an outage keeps its time.
MAX_CLOCK_AHEAD = timedelta(minutes=5)
MAX_CLOCK_BEHIND = timedelta(hours=24)


def trusted_time(measured_at: datetime | None, received_at: datetime) -> datetime | None:
    """`measured_at` in UTC, or None when it is missing or cannot be right."""
    if measured_at is None:
        return None
    # Compare before converting: astimezone() overflows at the years 1 and 9999.
    if not -MAX_CLOCK_BEHIND <= measured_at - received_at <= MAX_CLOCK_AHEAD:
        return None
    return measured_at.astimezone(UTC)


def _describe(error: ValidationError) -> str:
    parts = []
    for item in error.errors(include_url=False):
        location = ".".join(str(p) for p in item["loc"]) or "packet"
        parts.append(f"{location}: {item['msg']}")
    return "invalid packet: " + "; ".join(parts)


class MIoTProc(HTTPProc):
    building = "g29"

    def parse(self, msg: RawMessage) -> ReadingBatch:
        try:
            data = decode_json(msg.body)
        except ValueError as e:
            raise ParseError(f"body is not valid JSON: {e}") from e
        if not isinstance(data, dict):
            raise ParseError("packet must be a JSON object")

        version = data.get("v")
        if isinstance(version, bool) or version != 1:
            raise ParseError(f"unsupported schema version v={version!r}, only 1 is accepted")

        try:
            packet = PacketV1.model_validate_json(msg.body)
        except ValidationError as e:
            raise ParseError(_describe(e)) from e

        if packet.node_id in UNSET_NODE_IDS:
            log.warning(
                "packet from node_id %d (0x%X) on %s: the node's EEPROM holds no ID",
                packet.node_id,
                packet.node_id,
                msg.path,
            )

        measured_at = trusted_time(packet.measured_at, msg.received_at)
        if packet.measured_at is not None and measured_at is None:
            log.warning(
                "node %d: measured_at %s is too far from the arrival time %s, using the latter",
                packet.node_id,
                packet.measured_at.isoformat(),
                msg.received_at.isoformat(),
            )

        return ReadingBatch(
            building=self.building,
            node_id=str(packet.node_id),  # the EEPROM byte as text: 18 -> "18"
            seq=packet.seq,
            measured_at=measured_at,
            received_at=msg.received_at,
            experiment_id=packet.experiment_id,
            readings=packet.readings,
            errors=packet.errors,
        )

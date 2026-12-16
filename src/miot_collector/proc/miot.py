"""MIoTProc: the packet format of the G29 (FIN) nodes, contract v1."""

import logging
from datetime import UTC

from pydantic import ValidationError

from miot_collector.proc.base import ParseError, RawMessage, decode_json
from miot_collector.proc.http import HTTPProc
from miot_collector.schemas import UNSET_NODE_IDS, PacketV1, ReadingBatch

log = logging.getLogger(__name__)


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

        return ReadingBatch(
            building=self.building,
            node_id=str(packet.node_id),  # the EEPROM byte as text: 18 -> "18"
            seq=packet.seq,
            measured_at=packet.measured_at.astimezone(UTC) if packet.measured_at else None,
            received_at=msg.received_at,
            experiment_id=packet.experiment_id,
            readings=packet.readings,
            errors=packet.errors,
        )

"""Packet contract v1, the internal ReadingBatch and the API response models."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

# ASSUMPTION: names, codes and units are printable ASCII of limited length. The
# nodes send no UTF-8, and Postgres TEXT cannot hold a NUL character.
AsciiName = Annotated[
    str, StringConstraints(min_length=1, max_length=64, pattern=r"^[\x20-\x7e]+$")
]
AsciiUnit = Annotated[str, StringConstraints(max_length=16, pattern=r"^[\x20-\x7e]*$")]
ExperimentId = Annotated[
    str, StringConstraints(min_length=1, max_length=128, pattern=r"^[\x20-\x7e]+$")
]

# ID of a node in the database and the API, for every source: a G29 board's
# EEPROM byte as decimal text ("18"), or the name of a data point of a building
# automation system. Limited to characters that need no escaping in a URL path.
NODE_ID_PATTERN = r"^[A-Za-z0-9._:~-]+$"
NODE_ID_MAX_LENGTH = 64
NodeId = Annotated[
    str,
    StringConstraints(min_length=1, max_length=NODE_ID_MAX_LENGTH, pattern=NODE_ID_PATTERN),
]

# Node IDs that mean "the EEPROM holds no ID" (see board.c of miot-nucleo-f767zi):
# 0xFE is the board's fallback, used when the EEPROM cannot be read, or when it
# reads 0xFF in a DEVELHELP build; without DEVELHELP the raw 0xFF comes through.
UNSET_NODE_IDS = frozenset({0xFE, 0xFF})


class _DeviceModel(BaseModel):
    """Part of the device contract: strict, no silent "18" -> 18 conversions.

    Strictness is per model, so every model inside the packet needs it.
    """

    model_config = ConfigDict(strict=True)


class SensorReading(_DeviceModel):
    sensor: AsciiName  # 'bme680'
    quantity: AsciiName  # 'temperature'
    value: float = Field(allow_inf_nan=False)
    unit: AsciiUnit  # 'C', '%RH', 'hPa', 'Ohm'


class SensorError(_DeviceModel):
    sensor: AsciiName
    quantity: AsciiName | None = None
    code: AsciiName  # 'no_response'


class PacketV1(_DeviceModel):
    """What a G29 node posts to /api/v1/ingest/g29, once every 10 s."""

    v: Literal[1]
    node_id: int = Field(ge=0, le=255)
    seq: int = Field(ge=0, le=2**31 - 1)  # stored in nodes.last_seq (INTEGER)
    uptime_ms: int = Field(ge=0)
    measured_at: AwareDatetime | None = None  # null until the node has SNTP
    experiment_id: ExperimentId | None = None
    readings: list[SensorReading]
    errors: list[SensorError]


class ReadingBatch(BaseModel):
    """One parsed packet, whatever building and format it came from."""

    building: str
    node_id: NodeId
    seq: int | None  # packet counter, from sources that have one (G29)
    measured_at: datetime | None
    received_at: datetime
    experiment_id: str | None
    readings: list[SensorReading]
    errors: list[SensorError]

    @property
    def ts(self) -> datetime:
        """Time of the measurement: the node's clock if it has one, else arrival time."""
        return self.measured_at or self.received_at


class IngestResponse(BaseModel):
    raw_id: int
    status: Literal["ok", "failed", "pending"]
    error: str | None = None


# --- API for Unity --------------------------------------------------------------
# All times are UTC. `ts` is the time of the measurement: measured_at if the
# node had a clock, otherwise received_at.


class NodeOut(BaseModel):
    building: str
    node_id: str
    room: str | None
    last_seen: datetime | None
    online: bool


class LatestReading(BaseModel):
    sensor: str
    quantity: str
    value: float
    unit: str
    ts: datetime


class ReadingOut(BaseModel):
    id: int  # for paging, see `before_id`
    sensor: str
    quantity: str
    value: float
    unit: str
    ts: datetime
    measured_at: datetime | None
    received_at: datetime
    experiment_id: str | None
    raw_id: int


class PollStatus(BaseModel):
    """State of one polled source in /api/v1/health."""

    url: str  # without user, password and query
    last_ok: datetime | None  # last answer that was stored
    last_error: str | None  # why the last request failed; None once it works again
    last_error_at: datetime | None


# --- WebSocket messages (/api/v1/ws) ---------------------------------------------
# Versioned by `v`; a client first gets one snapshot, then a batch per packet.


class SnapshotNode(NodeOut):
    latest: list[LatestReading]


class SnapshotMessage(BaseModel):
    v: Literal[1] = 1
    type: Literal["snapshot"] = "snapshot"
    nodes: list[SnapshotNode]


class BatchMessage(BaseModel):
    v: Literal[1] = 1
    type: Literal["batch"] = "batch"
    building: str
    node_id: str
    room: str | None
    ts: datetime
    readings: list[SensorReading]
    errors: list[SensorError]

    @classmethod
    def from_batch(cls, batch: ReadingBatch, room: str | None) -> "BatchMessage":
        return cls(
            building=batch.building,
            node_id=batch.node_id,
            room=room,
            ts=batch.ts,
            readings=batch.readings,
            errors=batch.errors,
        )

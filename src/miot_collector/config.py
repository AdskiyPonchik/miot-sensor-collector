"""Application settings, read from environment variables and an optional `.env` file."""

from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from pydantic_settings import BaseSettings, SettingsConfigDict

from miot_collector.schemas import NodeId


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Inside Docker Compose this is overridden to point at the `db` service.
    # The default fits tools run on the host against the published port.
    database_url: str = "postgresql+asyncpg://miot:miot@localhost:5433/miot"

    # A node counts as offline when its last packet is at least this old
    # (3 x the 10 s send interval).
    offline_after_s: int = 30

    # Mapping "node -> room", upserted into `nodes.room` at startup.
    node_rooms_path: Path = Path("config/node_rooms.json")

    # Shared secret Siemens sends for building G82 (`Authorization: Bearer ...`).
    # Unset or empty: POST /api/v1/ingest/g82 rejects every packet.
    g82_token: str | None = None

    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()


class NodeRoom(BaseModel):
    """One entry of config/node_rooms.json."""

    # A G29 node may be written as a number (18) or as text ("18").
    model_config = ConfigDict(coerce_numbers_to_str=True)

    building: str = Field(pattern=r"^[a-z0-9]+$")
    node_id: NodeId
    room: str = Field(min_length=1)


def load_node_rooms(path: Path) -> list[NodeRoom]:
    """Read the "node -> room" table. A missing file means an empty table."""
    if not path.exists():
        return []
    return TypeAdapter(list[NodeRoom]).validate_json(path.read_bytes())

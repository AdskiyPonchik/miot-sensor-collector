"""Application settings, read from environment variables and an optional `.env` file."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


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

    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()

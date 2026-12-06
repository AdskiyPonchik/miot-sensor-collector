"""FastAPI application: lifespan, routers."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from miot_collector import __version__
from miot_collector.api import rest
from miot_collector.config import Settings, get_settings
from miot_collector.db import make_engine

log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logging.basicConfig(
            level=settings.log_level.upper(),
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
        engine = make_engine(settings.database_url)
        app.state.settings = settings
        app.state.engine = engine
        log.info("miot-sensor-collector %s started", __version__)
        try:
            yield
        finally:
            await engine.dispose()

    app = FastAPI(title="MIoT sensor collector", version=__version__, lifespan=lifespan)
    # Open CORS for the v0 prototype only.
    app.add_middleware(
        CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
    )
    app.include_router(rest.router)
    return app


app = create_app()

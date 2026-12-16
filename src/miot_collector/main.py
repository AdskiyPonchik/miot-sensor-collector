"""FastAPI application: lifespan, Proc registry, routers."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from miot_collector import __version__
from miot_collector.api import ingest, rest, ws
from miot_collector.config import Settings, get_settings, load_node_rooms
from miot_collector.db import make_engine, make_sessionmaker
from miot_collector.live import LiveHub
from miot_collector.proc.base import DB_ERRORS
from miot_collector.proc.g82 import G82Proc
from miot_collector.proc.http import HTTPProc
from miot_collector.proc.miot import MIoTProc
from miot_collector.proc.poll import PollProc
from miot_collector.repo import Repo

log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logging.basicConfig(
            level=settings.log_level.upper(),
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
        # httpx logs every request with its full URL at INFO, the API key of a
        # polled source included. The pollers log their own, cleaned URL.
        for name in ("httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.WARNING)
        engine = make_engine(settings.database_url)
        repo = Repo(make_sessionmaker(engine))
        hub = LiveHub()
        # Sources that post to us. POST /api/v1/ingest/{building} looks the
        # building up here.
        procs: dict[str, HTTPProc] = {"g29": MIoTProc(repo, hub)}
        # Sources the backend fetches itself, each in its own background task.
        pollers: dict[str, PollProc] = {}
        if settings.g82_api_url:
            pollers["g82"] = G82Proc(
                repo,
                hub,
                url=settings.g82_api_url,
                interval_s=settings.g82_poll_interval_s,
                headers=settings.g82_api_headers,
            )
        else:
            log.warning("G82_API_URL is not set: the data of G82 is not fetched")
        app.state.settings = settings
        app.state.engine = engine
        app.state.repo = repo
        app.state.hub = hub
        app.state.procs = procs
        app.state.pollers = pollers
        client = httpx.AsyncClient(timeout=httpx.Timeout(10.0))
        tasks: list[asyncio.Task[None]] = []
        try:
            await repo.upsert_node_rooms(load_node_rooms(settings.node_rooms_path))
            tasks = [
                asyncio.create_task(poller.run(client), name=f"poll-{building}")
                for building, poller in pollers.items()
            ]
            log.info("miot-sensor-collector %s started", __version__)
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await client.aclose()
            await engine.dispose()

    app = FastAPI(title="MIoT sensor collector", version=__version__, lifespan=lifespan)

    async def database_unavailable(request: Request, exc: Exception) -> JSONResponse:
        log.error("database error on %s %s", request.method, request.url.path, exc_info=exc)
        return JSONResponse({"detail": "database unavailable"}, status_code=503)

    for error in DB_ERRORS:
        app.add_exception_handler(error, database_unavailable)
    # Open CORS for the v0 prototype only.
    app.add_middleware(
        CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
    )
    app.include_router(ingest.router)
    app.include_router(rest.router)
    app.include_router(ws.router)
    return app


app = create_app()

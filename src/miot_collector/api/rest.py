"""REST API: health check and the read endpoints used by Unity."""

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse

from miot_collector import __version__, db
from miot_collector.models import Node
from miot_collector.proc.poll import PollProc
from miot_collector.repo import Repo
from miot_collector.schemas import (
    NODE_ID_MAX_LENGTH,
    NODE_ID_PATTERN,
    LatestReading,
    NodeOut,
    PollStatus,
    ReadingOut,
)

router = APIRouter(prefix="/api/v1")

NodeIdPath = Annotated[
    str,
    Path(
        min_length=1,
        max_length=NODE_ID_MAX_LENGTH,
        pattern=NODE_ID_PATTERN,
        description='e.g. "18" for a G29 node',
    ),
]


def node_out(node: Node, now: datetime, offline_after_s: int) -> NodeOut:
    online = node.last_seen is not None and now - node.last_seen < timedelta(
        seconds=offline_after_s
    )
    return NodeOut(
        building=node.building,
        node_id=node.node_id,
        room=node.room,
        last_seen=node.last_seen,
        online=online,
    )


def as_utc(value: datetime | None) -> datetime | None:
    # ASSUMPTION: a time without an offset in a query means UTC.
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


async def _existing_node(repo: Repo, building: str, node_id: str) -> Node:
    node = await repo.get_node(building, node_id)
    if node is None:
        raise HTTPException(status_code=404, detail=f"unknown node {building}/{node_id}")
    return node


@router.get("/health", tags=["service"])
async def health(request: Request) -> JSONResponse:
    db_ok = await db.ping(request.app.state.engine)
    pollers: dict[str, PollProc] = request.app.state.pollers
    polls = {
        building: PollStatus.model_validate(poller.state, from_attributes=True).model_dump(
            mode="json"
        )
        for building, poller in pollers.items()
    }
    # ASSUMPTION: without the database the service cannot do its job, so the
    # health check answers 503 (the body still says what is wrong). A failing
    # poll is reported, but does not change the status: the API still works.
    return JSONResponse(
        {
            "status": "ok" if db_ok else "degraded",
            "version": __version__,
            "db": db_ok,
            "polls": polls,
        },
        status_code=200 if db_ok else 503,
    )


@router.get("/nodes", tags=["unity"], summary="All known nodes and whether they are online")
async def list_nodes(request: Request) -> list[NodeOut]:
    repo: Repo = request.app.state.repo
    offline_after_s: int = request.app.state.settings.offline_after_s
    now = datetime.now(UTC)
    return [node_out(node, now, offline_after_s) for node in await repo.list_nodes()]


@router.get(
    "/nodes/{building}/{node_id}/latest",
    tags=["unity"],
    summary="Newest value of every sensor + quantity pair of a node",
)
async def latest(request: Request, building: str, node_id: NodeIdPath) -> list[LatestReading]:
    repo: Repo = request.app.state.repo
    await _existing_node(repo, building, node_id)
    return await repo.latest(building, node_id)


@router.get(
    "/nodes/{building}/{node_id}/readings",
    tags=["unity"],
    summary="History of a node, newest first",
)
async def readings(
    request: Request,
    building: str,
    node_id: NodeIdPath,
    quantity: Annotated[str | None, Query(description="e.g. temperature")] = None,
    from_: Annotated[
        datetime | None,
        Query(alias="from", description="inclusive, ISO 8601, e.g. 2026-12-06T15:00:00Z"),
    ] = None,
    to: Annotated[datetime | None, Query(description="exclusive, ISO 8601")] = None,
    before_id: Annotated[
        int | None,
        Query(
            ge=1,
            le=2**63 - 1,
            description="next page: `id` of the last row, together with `to` = its `ts`",
        ),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=5000)] = 500,
) -> list[ReadingOut]:
    if before_id is not None and to is None:
        raise HTTPException(status_code=422, detail="before_id needs `to`")
    repo: Repo = request.app.state.repo
    await _existing_node(repo, building, node_id)
    return await repo.readings(
        building,
        node_id,
        quantity=quantity,
        since=as_utc(from_),
        until=as_utc(to),
        before_id=before_id,
        limit=limit,
    )

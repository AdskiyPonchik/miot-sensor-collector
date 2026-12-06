"""WebSocket for Unity: first a snapshot of all nodes, then every new batch."""

import asyncio
import logging
from datetime import UTC, datetime

from fastapi import APIRouter, WebSocket

from miot_collector.api.rest import node_out
from miot_collector.live import LiveHub, Message
from miot_collector.proc.http import DB_ERRORS
from miot_collector.repo import Repo
from miot_collector.schemas import SnapshotMessage, SnapshotNode

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1")


async def build_snapshot(repo: Repo, offline_after_s: int) -> Message:
    now = datetime.now(UTC)
    latest = await repo.latest_all()
    nodes = [
        SnapshotNode(
            **node_out(node, now, offline_after_s).model_dump(),
            latest=latest.get((node.building, node.node_id), []),
        )
        for node in await repo.list_nodes()
    ]
    return SnapshotMessage(nodes=nodes).model_dump(mode="json")


async def _forward(websocket: WebSocket, queue: asyncio.Queue[Message]) -> None:
    while True:
        await websocket.send_json(await queue.get())


async def _wait_for_disconnect(websocket: WebSocket) -> None:
    # Clients have nothing to say; reading is how a closed connection shows up
    # even when no batches arrive.
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return


@router.websocket("/ws")
async def live(websocket: WebSocket) -> None:
    state = websocket.app.state
    hub: LiveHub = state.hub
    await websocket.accept()
    # Subscribe before reading the snapshot, so that no batch falls between
    # the two. A batch may then show up in both, which is harmless.
    queue = hub.subscribe()
    try:
        try:
            snapshot = await build_snapshot(state.repo, state.settings.offline_after_s)
        except DB_ERRORS:
            log.exception("cannot build the WebSocket snapshot")
            await websocket.close(code=1011, reason="database unavailable")
            return
        await websocket.send_json(snapshot)

        tasks = {
            asyncio.create_task(_forward(websocket, queue)),
            asyncio.create_task(_wait_for_disconnect(websocket)),
        }
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            # A failed send just means the client is gone.
            await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        hub.unsubscribe(queue)

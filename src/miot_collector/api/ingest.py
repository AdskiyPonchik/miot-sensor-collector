"""Receiver: the G29 nodes and the Siemens systems of G82 post their packets here."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from miot_collector.proc.http import HTTPProc

router = APIRouter(prefix="/api/v1", tags=["ingest"])

_EXAMPLE_PACKET = {
    "v": 1,
    "node_id": 18,
    "seq": 1042,
    "uptime_ms": 10420000,
    "measured_at": None,
    "experiment_id": None,
    "readings": [
        {"sensor": "bme680", "quantity": "temperature", "value": 21.53, "unit": "C"},
        {"sensor": "sht3x", "quantity": "temperature", "value": 21.41, "unit": "C"},
    ],
    "errors": [{"sensor": "sht3x", "quantity": "humidity", "code": "no_response"}],
}


@router.post(
    "/ingest/{building}",
    status_code=201,
    summary="Receive one packet of a building",
    # The body is read as raw bytes (see HTTPProc.ingest), so FastAPI does not
    # know its schema; document the expected packet by example.
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"example": _EXAMPLE_PACKET}},
        }
    },
    responses={
        201: {"description": "Stored and parsed", "content": {"application/json": {}}},
        202: {"description": "Stored, not parsed yet (g82: Siemens format not known yet)"},
        401: {"description": "g82 only: missing or wrong token; nothing stored"},
        404: {"description": "Unknown building; nothing stored"},
        413: {"description": "Body larger than 16 KB; nothing stored"},
        422: {"description": "Stored, but the packet could not be parsed"},
        503: {"description": "Database unavailable; send again later"},
    },
)
async def ingest(building: str, request: Request) -> JSONResponse:
    procs: dict[str, HTTPProc] = request.app.state.procs
    proc = procs.get(building)
    if proc is None:
        raise HTTPException(status_code=404, detail=f"unknown building {building!r}")
    return await proc.ingest(request)

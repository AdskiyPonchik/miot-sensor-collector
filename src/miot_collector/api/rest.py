"""REST API: health check and the read endpoints used by Unity."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from miot_collector import db

router = APIRouter(prefix="/api/v1")


@router.get("/health")
async def health(request: Request) -> JSONResponse:
    db_ok = await db.ping(request.app.state.engine)
    # ASSUMPTION: without the database the service cannot do its job, so the
    # health check answers 503 (the body still says what is wrong).
    return JSONResponse(
        {"status": "ok" if db_ok else "degraded", "db": db_ok},
        status_code=200 if db_ok else 503,
    )

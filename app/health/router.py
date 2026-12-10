from fastapi import APIRouter, HTTPException, Request

from app.health.schemas import HealthResponse
from app.health.service import check_database
from app.openapi import INTERNAL_ERROR, service_unavailable

router = APIRouter(tags=["health"])


@router.get(
    "/health",
    responses=service_unavailable("The database is unavailable.") | INTERNAL_ERROR,
)
async def health(request: Request) -> HealthResponse:
    state = request.app.state
    if not await check_database(state.engine, state.settings.health_db_timeout_seconds):
        raise HTTPException(status_code=503, detail="The database is unavailable.")
    return HealthResponse()

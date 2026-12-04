from fastapi import APIRouter, HTTPException, Request

from app.errors import ProblemDetail
from app.health.schemas import HealthResponse
from app.health.service import check_database

router = APIRouter(tags=["health"])


@router.get(
    "/health",
    responses={503: {"model": ProblemDetail, "description": "The database is unavailable"}},
)
async def health(request: Request) -> HealthResponse:
    state = request.app.state
    if not await check_database(state.engine, state.settings.health_db_timeout_seconds):
        raise HTTPException(status_code=503, detail="The database is unavailable.")
    return HealthResponse()

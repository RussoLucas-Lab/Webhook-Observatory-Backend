"""The admin API. Everything included here requires a key; only the admin key can write."""

from fastapi import APIRouter, Depends

from app.access import router as access_router
from app.auth import require_api_key
from app.deliveries.router import router as deliveries_router
from app.destinations.router import (
    destinations_router,
    endpoint_destinations_router,
    project_destinations_router,
)
from app.endpoints.router import endpoints_router, project_endpoints_router
from app.events.router import router as events_router
from app.openapi import ADMIN_RESPONSES
from app.projects.router import router as projects_router
from app.stats.router import router as stats_router

# The dependency sits on the parent router: a new route cannot forget it.
api_router = APIRouter(
    prefix="/api/v1",
    dependencies=[Depends(require_api_key)],
    responses=ADMIN_RESPONSES,
)
api_router.include_router(access_router)
api_router.include_router(projects_router)
api_router.include_router(project_endpoints_router)
api_router.include_router(endpoints_router)
api_router.include_router(events_router)
api_router.include_router(project_destinations_router)
api_router.include_router(destinations_router)
api_router.include_router(endpoint_destinations_router)
api_router.include_router(deliveries_router)
api_router.include_router(stats_router)

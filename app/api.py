"""The admin API. Everything included here requires the admin key."""

from fastapi import APIRouter, Depends

from app.auth import require_admin
from app.projects.router import router as projects_router

# The dependency sits on the parent router: a new route cannot forget it.
api_router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_admin)])
api_router.include_router(projects_router)

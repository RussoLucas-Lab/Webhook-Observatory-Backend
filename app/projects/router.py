"""Project routes. Mounted under `/api/v1` by `app.api`, which adds authentication."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.openapi import not_found
from app.pagination import Page, PageQuery
from app.projects import service
from app.projects.models import Project
from app.projects.schemas import ProjectCreate, ProjectRead, ProjectUpdate

router = APIRouter(prefix="/projects", tags=["projects"])

Session = Annotated[AsyncSession, Depends(get_session)]


def _found(project: Project | None) -> Project:
    if project is None:
        raise HTTPException(404, "Project not found.")
    return project


@router.post("", status_code=201, response_model=ProjectRead)
async def create_project(data: ProjectCreate, session: Session) -> Any:
    return await service.create(session, data)


@router.get("", response_model=Page[ProjectRead])
async def list_projects(params: PageQuery, session: Session) -> Page[ProjectRead]:
    return await service.list_page(session, params)


@router.get("/{project_id}", response_model=ProjectRead, responses=not_found("Project"))
async def get_project(project_id: UUID, session: Session) -> Any:
    return _found(await service.get(session, project_id))


@router.patch("/{project_id}", response_model=ProjectRead, responses=not_found("Project"))
async def update_project(project_id: UUID, data: ProjectUpdate, session: Session) -> Any:
    return _found(await service.update(session, project_id, data))

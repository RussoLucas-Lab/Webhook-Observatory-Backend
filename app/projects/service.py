"""Project operations. Each one is a single short transaction."""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.pagination import Cursor, Page, PageParams, build_page, paginate
from app.projects.models import Project
from app.projects.schemas import ProjectCreate, ProjectRead, ProjectUpdate


async def create(session: AsyncSession, data: ProjectCreate) -> Project:
    project = Project(name=data.name, description=data.description)
    session.add(project)
    await session.commit()
    # Load server-generated columns now: async sessions cannot lazy-load them later.
    await session.refresh(project)
    return project


async def get(session: AsyncSession, project_id: UUID) -> Project | None:
    return await session.get(Project, project_id)


async def list_page(session: AsyncSession, params: PageParams) -> Page[ProjectRead]:
    statement = paginate(select(Project), Project.created_at, Project.id, params)
    rows = (await session.scalars(statement)).all()
    return build_page(
        rows,
        params,
        to_item=ProjectRead.model_validate,
        to_cursor=lambda project: Cursor(project.created_at, project.id),
    )


async def update(session: AsyncSession, project_id: UUID, data: ProjectUpdate) -> Project | None:
    """Last write wins per field: no invariant spans fields, so no row lock."""
    project = await session.get(Project, project_id)
    if project is None:
        return None
    changes = {
        field: value
        for field, value in data.model_dump(exclude_unset=True).items()
        if getattr(project, field) != value
    }
    if changes:
        for field, value in changes.items():
            setattr(project, field, value)
        project.updated_at = func.now()
        await session.commit()
        await session.refresh(project)
    return project

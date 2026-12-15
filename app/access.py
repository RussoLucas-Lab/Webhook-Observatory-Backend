"""What the presented key allows, so a client can disable actions without trying them."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.auth import Access, authenticate

router = APIRouter(tags=["access"])


class AccessRead(BaseModel):
    access: Access


@router.get("/access", summary="What this API key allows")
async def read_access(access: Annotated[Access, Depends(authenticate)]) -> AccessRead:
    # FastAPI caches the dependency: the router already ran it for this request.
    return AccessRead(access=access)

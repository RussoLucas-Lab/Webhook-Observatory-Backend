"""API authentication: a static Bearer key (ADR-0003), and an optional read-only one (ADR-0015)."""

import hmac
from enum import StrEnum
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import SecretStr

# auto_error=False: every failure reaches the single `raise` below, so all look the same.
bearer = HTTPBearer(auto_error=False, scheme_name="AdminApiKey")


class Access(StrEnum):
    ADMIN = "admin"
    READ_ONLY = "read_only"


def _matches(candidate: bytes, key: SecretStr | None) -> bool:
    # Constant-time comparison. As bytes: `compare_digest` raises on non-ASCII `str`.
    return key is not None and hmac.compare_digest(
        candidate, key.get_secret_value().encode("utf-8")
    )


async def authenticate(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Access:
    """Which key the request carries. `401` unless it is one of the configured ones."""
    settings = request.app.state.settings
    candidate = credentials.credentials.encode("utf-8") if credentials else b""
    # Both comparisons always run, so timing does not tell which key was closer.
    is_admin = _matches(candidate, settings.admin_api_key)
    is_reader = _matches(candidate, settings.readonly_api_key)
    if is_admin:
        return Access.ADMIN
    if is_reader:
        return Access.READ_ONLY
    raise HTTPException(
        401, "Missing or invalid admin API key.", headers={"WWW-Authenticate": "Bearer"}
    )


def _read_only() -> HTTPException:
    return HTTPException(403, "This API key is read-only.")


async def require_api_key(
    request: Request, access: Annotated[Access, Depends(authenticate)]
) -> None:
    """Either key may `GET`; every other method needs the admin key, so writes are closed."""
    if access is not Access.ADMIN and request.method != "GET":
        raise _read_only()


async def require_admin(access: Annotated[Access, Depends(authenticate)]) -> None:
    if access is not Access.ADMIN:
        raise _read_only()

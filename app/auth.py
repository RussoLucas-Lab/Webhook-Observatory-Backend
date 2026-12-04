"""Admin API authentication: one static Bearer key (ADR-0003)."""

import hmac
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

# auto_error=False: every failure reaches the single `raise` below, so all look the same.
bearer = HTTPBearer(auto_error=False, scheme_name="AdminApiKey")


async def require_admin(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> None:
    expected = request.app.state.settings.admin_api_key.get_secret_value()
    # Constant-time comparison. As bytes: `compare_digest` raises on non-ASCII `str`.
    if credentials is None or not hmac.compare_digest(
        credentials.credentials.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(
            401, "Missing or invalid admin API key.", headers={"WWW-Authenticate": "Bearer"}
        )

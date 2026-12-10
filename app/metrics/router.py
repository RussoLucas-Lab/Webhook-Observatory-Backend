from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_PLAIN_0_0_4

from app.auth import require_admin
from app.metrics import service
from app.openapi import INTERNAL_ERROR, UNAUTHORIZED

router = APIRouter(tags=["metrics"])


@router.get(
    "/metrics",
    summary="Prometheus metrics",
    # At the root, where Prometheus looks by default, so the protection is not inherited from
    # `/api/v1`: it is declared here, and a test lists this route among the protected ones.
    dependencies=[Depends(require_admin)],
    response_class=PlainTextResponse,
    responses={
        200: {"content": {"text/plain": {}}, "description": "Prometheus text exposition format."},
        **UNAUTHORIZED,
        **INTERNAL_ERROR,
    },
)
async def metrics(request: Request) -> Response:
    body = await service.render(request.app.state.engine, request.app.state.settings)
    # `generate_latest` writes format 0.0.4, which is what this header announces. (The library's
    # `CONTENT_TYPE_LATEST` says 1.0.0 in recent versions.)
    return Response(body, media_type=CONTENT_TYPE_PLAIN_0_0_4)

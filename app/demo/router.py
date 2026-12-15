"""Public demo routes, included only when `DEMO_MODE` is true (ADR-0016).

No credential: the only key that could be asked for is the read-only one, which is public.
"""

import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.demo import service
from app.demo.scenarios import SCENARIOS, DemoScenario
from app.demo.schemas import DemoWebhookAccepted, DemoWebhookCreate
from app.openapi import INTERNAL_ERROR, VALIDATION_ERROR, not_found, problem, service_unavailable

router = APIRouter(prefix="/demo", tags=["demo"])

Session = Annotated[AsyncSession, Depends(get_session)]

ATTEMPT_HEADER = "X-Webhook-Observatory-Attempt"
_ATTEMPT = re.compile(r"[0-9]{1,9}")


@router.post(
    "/webhooks",
    status_code=202,
    summary="Trigger a demo webhook",
    responses=VALIDATION_ERROR
    | INTERNAL_ERROR
    | service_unavailable("The demo data is not available.")
    | {429: problem("Too many requests from this client, or the hourly demo limit reached.")},
)
async def create_demo_webhook(body: DemoWebhookCreate, session: Session) -> DemoWebhookAccepted:
    try:
        event_id = await service.trigger(session, body.scenario)
    except service.HourlyCapReached as exc:
        raise HTTPException(
            429,
            "The demo has reached its hourly limit of webhooks.",
            headers={"Retry-After": str(exc.retry_after)},
        ) from None
    except service.DemoUnavailable:
        raise HTTPException(503, "The demo data is not available.") from None
    return DemoWebhookAccepted(event_id=event_id, scenario=body.scenario)


def _attempt_number(request: Request) -> int:
    value = request.headers.get(ATTEMPT_HEADER, "")
    return int(value) if _ATTEMPT.fullmatch(value) else 1


@router.post(
    "/receivers/{scenario}",
    response_class=Response,
    summary="Simulated destination of the demo",
    responses=INTERNAL_ERROR | not_found("Scenario") | service_unavailable("Simulated failure."),
)
async def receive(scenario: str, request: Request) -> Response:
    """Fails or succeeds as its scenario says. It reads no body and touches no database."""
    if scenario not in SCENARIOS:
        raise HTTPException(404, "Scenario not found.")
    # The attempt number comes from the worker, so no state is needed here.
    statuses = SCENARIOS[DemoScenario(scenario)].statuses
    status = statuses[min(max(_attempt_number(request), 1), len(statuses)) - 1]
    if status != 200:
        raise HTTPException(status, "Simulated failure of the demo destination.")
    return Response(status_code=200)

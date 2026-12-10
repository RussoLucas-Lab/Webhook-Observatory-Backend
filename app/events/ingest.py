"""The public ingest route. No admin key: the token in the path is the credential.

Mounted at the application root, apart from `router.py`, so that a public route is never added to
the admin API by accident (or the other way round).
"""

import logging
from ipaddress import ip_address
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.endpoints.tokens import hash_token
from app.events import service
from app.events.models import Event
from app.events.redaction import filter_headers, filter_query
from app.events.schemas import IngestAccepted, IngestDuplicate
from app.metrics.definitions import observe_ingest
from app.openapi import INTERNAL_ERROR, problem

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ingest"])

Session = Annotated[AsyncSession, Depends(get_session)]


def _log_rejected(reason: str, endpoint_id: UUID | None = None) -> None:
    # Ids and a reason code only: never the token, the path, a header or the body.
    logger.info("ingest.rejected", extra={"reason": reason, "endpoint_id": endpoint_id})


def _not_found() -> HTTPException:
    # One answer for unknown, disabled and revoked: a sender cannot tell them apart. The log line
    # does not tell them apart either, so it names no endpoint.
    _log_rejected("not_found")
    return HTTPException(404, "Not Found")


def _too_large() -> HTTPException:
    return HTTPException(413, "The request body exceeds the size limit.")


async def _read_body(request: Request, limit: int) -> bytes:
    """Read at most `limit` bytes of an untrusted body."""
    # Cheap early exit. The server has already rejected non-numeric values.
    declared = request.headers.get("content-length")
    if declared is not None and int(declared) > limit:
        raise _too_large()
    # The real guarantee: the header may be absent (chunked).
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise _too_large()
    return bytes(body)


def _source_ip(request: Request) -> str | None:
    """The TCP peer. Forwarding headers are client-controlled and are not used."""
    if request.client is None:
        return None
    # An IPv6 zone ("fe80::1%eth0") is not accepted by `inet`.
    host = request.client.host.partition("%")[0]
    try:
        return str(ip_address(host))
    except ValueError:
        return None


def _bad_signature() -> HTTPException:
    # One answer whatever failed. No `WWW-Authenticate`: no registered scheme describes this.
    return HTTPException(401, "Signature verification failed.")


@router.api_route(
    "/ingest/{token}/{rest:path}",
    methods=["DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT"],
    include_in_schema=False,
)
async def below_ingest_url() -> None:
    # Without this route a trailing slash gets a redirect, with the token in `Location`.
    with observe_ingest() as obs:
        obs.result = "not_found"
        raise _not_found()


@router.post(
    "/ingest/{token}",
    status_code=202,
    response_model=IngestAccepted,
    summary="Receive a webhook",
    responses={
        200: {"model": IngestDuplicate, "description": "Repeated event id: nothing was stored."},
        # Signature failure (no `WWW-Authenticate`: the credential is the token, not a key).
        401: problem("Missing or invalid signature."),
        404: problem("Unknown, disabled or revoked token."),
        405: problem("Only POST is accepted."),
        413: problem("Body over the size limit."),
        **INTERNAL_ERROR,
    },
    # The handler reads the raw stream, so the body has to be declared by hand.
    openapi_extra={
        "requestBody": {"content": {"*/*": {"schema": {"type": "string", "format": "binary"}}}}
    },
)
async def ingest(token: str, request: Request, session: Session) -> IngestAccepted | JSONResponse:
    # The order of the checks is fixed: token (404), size (413), signature (401), duplicate (200).
    # No body parameter: FastAPI would read it all, with no limit.
    with observe_ingest() as obs:
        endpoint_id = await service.lookup_active_endpoint(session, hash_token(token))
        if endpoint_id is None:
            obs.result = "not_found"
            raise _not_found()

        # No transaction is open while we wait for the sender.
        try:
            body = await _read_body(request, request.app.state.settings.max_ingest_body_bytes)
        except HTTPException:
            # The only one it raises: 413.
            obs.result = "too_large"
            _log_rejected("too_large", endpoint_id)
            raise

        event = Event(
            endpoint_id=endpoint_id,
            method=request.method,
            content_type=request.headers.get("content-type"),
            raw_body=body,
            body_size=len(body),
            headers=filter_headers(request.headers.raw),
            query_params=filter_query(request.query_params.multi_items()),
            source_ip=_source_ip(request),
        )
        # Also verifies the signature and detects duplicates, against the settings the endpoint has
        # right now.
        try:
            stored = await service.store_event(session, event, request.headers.raw)
        except service.SignatureRejected:
            obs.result = "signature_rejected"
            raise _bad_signature() from None
        except service.SignatureSecretUnreadable:
            # 500, not 401: the sender did nothing wrong and should retry. `obs` keeps its default
            # (`error`).
            raise HTTPException(500, "An unexpected error occurred.") from None
        if stored is None:
            obs.result = "not_found"
            raise _not_found()
        if stored.duplicate:
            obs.result = "duplicate"
            # A success status: we do have the event, and a 4xx would make the provider keep
            # retrying. Not 202: nothing was queued by this request.
            duplicate = IngestDuplicate(event_id=stored.id, received_at=stored.received_at)
            return JSONResponse(duplicate.model_dump(mode="json"), status_code=200)
        # Only reached after the commit: the log never claims an event the database does not hold.
        logger.info("ingest.accepted", extra={"endpoint_id": endpoint_id, "event_id": stored.id})
        obs.result = "accepted"
        return IngestAccepted(event_id=stored.id, received_at=stored.received_at)

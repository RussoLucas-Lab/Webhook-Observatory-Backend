"""FastAPI application factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api import api_router
from app.body_limit import BodyLimitMiddleware
from app.config import Settings, get_settings
from app.db import create_engine
from app.demo.limits import RateLimitMiddleware
from app.demo.router import router as demo_router
from app.errors import register_exception_handlers
from app.events.ingest import router as ingest_router
from app.health.router import router as health_router
from app.logging_config import configure_logging
from app.metrics.router import router as metrics_router
from app.openapi import install_openapi
from app.request_id import REQUEST_ID_HEADER, RequestIdMiddleware


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    engine = create_engine(app.state.settings)
    app.state.engine = engine
    # expire_on_commit=False: expired attributes would lazy-load outside an await.
    app.state.sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield
    finally:
        await engine.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    # Under Uvicorn this runs after it configured its own loggers, and so overrides them.
    configure_logging(settings, "api")

    app = FastAPI(title="Webhook Observatory", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    register_exception_handlers(app)
    install_openapi(app)
    app.include_router(health_router)
    # Admin key, declared on the route itself (it is outside `/api/v1`).
    app.include_router(metrics_router)
    # Public: outside `/api/v1`, so no admin key.
    app.include_router(ingest_router)
    app.include_router(api_router)
    if settings.demo_mode:
        app.include_router(demo_router)

    # Added first, so innermost: a `413` still gets the CORS headers and the request id.
    app.add_middleware(BodyLimitMiddleware, max_bytes=settings.max_request_body_bytes)
    # Without this a browser hides these headers from the frontend's JavaScript.
    exposed_headers = [REQUEST_ID_HEADER]
    if settings.demo_mode:
        # Inside CORS, so that a browser can read the `429`; outside the body limit, so that a
        # client over its limit is rejected before anything is read.
        app.add_middleware(RateLimitMiddleware, client_ip_header=settings.client_ip_header)
        exposed_headers.append("Retry-After")
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=exposed_headers,
        )
    # Added last, so outermost: preflight answers and CORS rejections get an id too.
    app.add_middleware(RequestIdMiddleware)

    return app


app = create_app()

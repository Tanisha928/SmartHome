"""FastAPI application factory — mounts auth + houses; ingest mounts later."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.alerts.api import router as alerts_router
from app.alerts.event_publisher import deliver
from app.alerts.ws import router as alerts_ws_router
from app.auth.api import router as auth_router
from app.core.config import get_settings
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.middleware import CorrelationIdMiddleware
from app.iot.api import router as iot_router
from app.persistence.api.admin_data import router as admin_data_router
from app.persistence.api.demo import router as demo_router
from app.persistence.api.houses import router as houses_router
from app.persistence.api.ingest import router as ingest_router
from app.persistence.events_bus import is_postgres, listen

log = get_logger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    if settings.env != "test":
        try:
            from app.persistence.mongo.client import ensure_indexes

            ensure_indexes()
        except Exception as exc:  # pragma: no cover - mongo may be down in unit tests
            log.warning("mongo_indexes_skipped", error=str(exc))

    # Fan out alert/device events published by any process (worker, sweepers, other API
    # instances) to this instance's WebSocket clients.
    listener: asyncio.Task[None] | None = None
    if settings.env != "test" and is_postgres():
        listener = asyncio.create_task(listen(deliver))
    yield
    if listener is not None:
        listener.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await listener


def create_app() -> FastAPI:
    configure_logging(json_logs=True)
    settings = get_settings()

    app = FastAPI(
        title="Smart Home Platform API",
        version="0.2.0",
        description="Intelligent Cloud Platform for Smart Homes",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Correlation-Id"],
    )
    app.add_middleware(CorrelationIdMiddleware)
    register_exception_handlers(app)

    app.include_router(auth_router)
    app.include_router(houses_router)
    app.include_router(ingest_router)
    app.include_router(admin_data_router)
    app.include_router(demo_router)
    app.include_router(iot_router)
    app.include_router(alerts_router)
    app.include_router(alerts_ws_router)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()

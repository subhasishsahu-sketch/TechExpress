"""FastAPI application entrypoint, CORS configuration, DB initialization, and health check."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.db import init_db
from app.engine import list_strategies
from app.routes import router as api_v1_router


def create_app(init_database: bool = True) -> FastAPI:
    """Create and configure the ChargeSync FastAPI application."""

    @asynccontextmanager
    async def managed_lifespan(_app: FastAPI):
        if init_database:
            init_db()
        yield

    application = FastAPI(
        title="ChargeSync Backend MVP",
        description=(
            "Smart EV Charging Load Coordination System (TX-ELE-03) featuring "
            "Trust-Aware, Fairness-Based Urgency Scheduling with Deadline Enforcement."
        ),
        version="0.1.0",
        lifespan=managed_lifespan,
    )

    cors_origins = list(settings.cors_origins)
    for local_origin in (
        "http://localhost:5173",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:3000",
    ):
        if local_origin not in cors_origins:
            cors_origins.append(local_origin)

    application.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    application.include_router(api_v1_router)

    @application.get("/health", tags=["Health"])
    def health_check() -> dict[str, object]:
        return {
            "status": "ok",
            "service": "chargesync-backend",
            "strategies": [s["name"] for s in list_strategies()],
        }

    return application


app = create_app()

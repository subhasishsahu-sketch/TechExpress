"""Thin FastAPI router layer under /api/v1. Zero scheduling math lives here."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app import service
from app.db import get_db
from app.engine import list_preset_scenarios, list_strategies
from app.schemas import (
    DashboardResponse,
    DeadlineReviseRequest,
    DepartSessionRequest,
    PresetScenarioInfoResponse,
    ScheduleTickRequest,
    SessionCreate,
    SessionResponse,
    SimulationComparisonResponse,
    SimulationRunRequest,
    SiteConfigResponse,
    SiteConfigUpdate,
    StrategyInfoResponse,
    TickLogResponse,
    TickResponse,
    UserCreate,
    UserResponse,
)

router = APIRouter(prefix="/api/v1", tags=["ChargeSync API v1"])


def _handle_domain_error(exc: service.DomainError) -> HTTPException:
    if isinstance(exc, service.NotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, service.ConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, service.ValidationError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        )
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


# ---------------------------------------------------------------------------
# Site & Strategies
# ---------------------------------------------------------------------------


@router.get("/strategies", response_model=list[StrategyInfoResponse])
def get_strategies() -> list[StrategyInfoResponse]:
    return [StrategyInfoResponse(**item) for item in list_strategies()]


@router.get("/site/config", response_model=SiteConfigResponse)
def get_site_config(db: Session = Depends(get_db)) -> SiteConfigResponse:
    cfg = service.get_or_create_site_config(db)
    return SiteConfigResponse.model_validate(cfg)


@router.put("/site/config", response_model=SiteConfigResponse)
def put_site_config(
    payload: SiteConfigUpdate, db: Session = Depends(get_db)
) -> SiteConfigResponse:
    try:
        cfg = service.update_site_config(db, payload)
        return SiteConfigResponse.model_validate(cfg)
    except service.DomainError as exc:
        raise _handle_domain_error(exc) from exc


# ---------------------------------------------------------------------------
# Users & Trust Profiles
# ---------------------------------------------------------------------------


@router.get("/users", response_model=list[UserResponse])
def list_users(db: Session = Depends(get_db)) -> list[UserResponse]:
    return [UserResponse.model_validate(u) for u in service.list_users(db)]


@router.post("/users", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
def create_user(
    payload: UserCreate, db: Session = Depends(get_db)
) -> UserResponse:
    try:
        user = service.create_user(db, payload)
        return UserResponse.model_validate(user)
    except service.DomainError as exc:
        raise _handle_domain_error(exc) from exc


@router.get("/users/{user_code}", response_model=UserResponse)
def get_user(user_code: str, db: Session = Depends(get_db)) -> UserResponse:
    try:
        user = service.get_user_by_code(db, user_code)
        return UserResponse.model_validate(user)
    except service.DomainError as exc:
        raise _handle_domain_error(exc) from exc


# ---------------------------------------------------------------------------
# Charging Sessions
# ---------------------------------------------------------------------------


@router.get("/sessions", response_model=list[SessionResponse])
def list_sessions(
    session_status: str | None = Query(default=None, alias="status"),
    db: Session = Depends(get_db),
) -> list[SessionResponse]:
    return service.list_sessions(db, status=session_status)


@router.post(
    "/sessions", response_model=SessionResponse, status_code=status.HTTP_201_CREATED
)
def create_session(
    payload: SessionCreate, db: Session = Depends(get_db)
) -> SessionResponse:
    try:
        return service.create_session(db, payload)
    except service.DomainError as exc:
        raise _handle_domain_error(exc) from exc


@router.get("/sessions/{session_id}", response_model=SessionResponse)
def get_session(session_id: int, db: Session = Depends(get_db)) -> SessionResponse:
    try:
        return service.get_session(db, session_id)
    except service.DomainError as exc:
        raise _handle_domain_error(exc) from exc


@router.patch("/sessions/{session_id}/deadline", response_model=SessionResponse)
def revise_session_deadline(
    session_id: int,
    payload: DeadlineReviseRequest,
    db: Session = Depends(get_db),
) -> SessionResponse:
    try:
        return service.revise_deadline(
            db, session_id, payload.new_deadline_at, now=payload.now
        )
    except service.DomainError as exc:
        raise _handle_domain_error(exc) from exc


@router.post("/sessions/{session_id}/depart", response_model=SessionResponse)
def depart_session(
    session_id: int,
    payload: DepartSessionRequest | None = None,
    db: Session = Depends(get_db),
) -> SessionResponse:
    req = payload or DepartSessionRequest()
    try:
        return service.depart_session(
            db, session_id, departed_at=req.departed_at, verified=req.verified
        )
    except service.DomainError as exc:
        raise _handle_domain_error(exc) from exc


@router.post("/sessions/{session_id}/cancel", response_model=SessionResponse)
def cancel_session(session_id: int, db: Session = Depends(get_db)) -> SessionResponse:
    try:
        return service.cancel_session(db, session_id)
    except service.DomainError as exc:
        raise _handle_domain_error(exc) from exc


# ---------------------------------------------------------------------------
# Scheduling Ticks & Dashboard
# ---------------------------------------------------------------------------


@router.post("/schedule/tick", response_model=TickResponse)
def trigger_schedule_tick(
    payload: ScheduleTickRequest | None = None,
    db: Session = Depends(get_db),
) -> TickResponse:
    try:
        return service.run_schedule_tick(db, payload=payload)
    except service.DomainError as exc:
        raise _handle_domain_error(exc) from exc


@router.get("/schedule/logs", response_model=list[TickLogResponse])
def get_schedule_logs(
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db),
) -> list[TickLogResponse]:
    return service.list_tick_logs(db, limit=limit)


@router.get("/dashboard", response_model=DashboardResponse)
def get_dashboard(db: Session = Depends(get_db)) -> DashboardResponse:
    return service.get_dashboard_summary(db)


# ---------------------------------------------------------------------------
# Multi-Interval Simulation & Benchmarking
# ---------------------------------------------------------------------------


@router.get("/simulations/presets", response_model=list[PresetScenarioInfoResponse])
def get_simulation_presets() -> list[PresetScenarioInfoResponse]:
    return [PresetScenarioInfoResponse(**p) for p in list_preset_scenarios()]


@router.post("/simulations/run", response_model=SimulationComparisonResponse)
def run_simulation_comparison(
    payload: SimulationRunRequest,
) -> SimulationComparisonResponse:
    try:
        return service.run_benchmark_simulation(payload)
    except service.DomainError as exc:
        raise _handle_domain_error(exc) from exc

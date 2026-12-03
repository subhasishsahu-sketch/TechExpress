"""State and lifecycle service layer bridging SQLite persistence and app/engine/."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import ChargingSession, ScheduleTickLog, SiteConfig, UserProfile
from app.engine import (
    EVSnapshot,
    HookBundle,
    SimulationComparisonResult,
    SimulationEVSpec,
    SimulationScenario,
    TickInput,
    compare_strategies,
    get_preset_scenario,
    get_strategy,
    list_strategies,
)
from app.engine.policies import (
    classify_departure_outcome,
    compute_available_ev_power_kw,
    compute_required_energy_kwh,
    compute_trust_score,
    ensure_utc,
)
from app.schemas import (
    DashboardResponse,
    EVTickAllocationResponse,
    ScheduleTickRequest,
    SessionCreate,
    SessionResponse,
    SimulationComparisonResponse,
    SimulationIntervalResponse,
    SimulationKPIResponse,
    SimulationRunRequest,
    SiteConfigResponse,
    SiteConfigUpdate,
    StrategyInfoResponse,
    StrategySimulationResponse,
    TickLogResponse,
    TickResponse,
    UserCreate,
)


class DomainError(Exception):
    """Base error raised by the service layer."""


class NotFoundError(DomainError):
    """Raised when a requested entity does not exist."""


class ValidationError(DomainError):
    """Raised when business/lifecycle validation fails."""


class ConflictError(DomainError):
    """Raised on conflicting state (e.g., charger occupied or duplicate user)."""


def _session_to_response(session: ChargingSession) -> SessionResponse:
    return SessionResponse(
        id=session.id,
        user_id=session.user_id,
        user_code=session.user.user_code,
        trust_score=session.user.trust_score,
        charger_id=session.charger_id,
        battery_capacity_kwh=session.battery_capacity_kwh,
        current_soc=session.current_soc,
        target_soc=session.target_soc,
        required_energy_kwh=session.required_energy_kwh,
        delivered_energy_kwh=session.delivered_energy_kwh,
        max_power_kw=session.max_power_kw,
        allocated_power_kw=session.allocated_power_kw,
        arrival_at=ensure_utc(session.arrival_at),
        deadline_at=ensure_utc(session.deadline_at),
        departed_at=ensure_utc(session.departed_at) if session.departed_at else None,
        deadline_expired=session.deadline_expired,
        deadline_revisions=session.deadline_revisions,
        waiting_intervals=session.waiting_intervals,
        status=session.status,
        departure_outcome=session.departure_outcome,
        created_at=ensure_utc(session.created_at),
        updated_at=ensure_utc(session.updated_at),
    )


def _tick_log_to_response(log: ScheduleTickLog) -> TickLogResponse:
    try:
        allocations = json.loads(log.allocations_json)
    except json.JSONDecodeError:
        allocations = []
    return TickLogResponse(
        id=log.id,
        tick_time=ensure_utc(log.tick_time),
        strategy_name=log.strategy_name,
        site_feeder_limit_kw=log.site_feeder_limit_kw,
        building_load_kw=log.building_load_kw,
        available_ev_power_kw=log.available_ev_power_kw,
        total_ev_load_kw=log.total_ev_load_kw,
        total_site_load_kw=log.total_site_load_kw,
        feeder_breach=log.feeder_breach,
        active_ev_count=log.active_ev_count,
        charging_ev_count=log.charging_ev_count,
        tariff_multiplier=log.tariff_multiplier,
        allocations=allocations,
        created_at=ensure_utc(log.created_at),
    )


# ---------------------------------------------------------------------------
# Site Config
# ---------------------------------------------------------------------------


def get_or_create_site_config(db: Session) -> SiteConfig:
    config = db.execute(select(SiteConfig).limit(1)).scalar_one_or_none()
    if config is None:
        config = SiteConfig(
            site_name=settings.site_name,
            feeder_limit_kw=settings.feeder_limit_kw,
            safety_margin_kw=settings.safety_margin_kw,
            default_building_load_kw=settings.default_building_load_kw,
            tick_interval_minutes=settings.tick_interval_minutes,
            active_strategy=settings.default_strategy,
        )
        db.add(config)
        db.commit()
        db.refresh(config)
    return config


def update_site_config(db: Session, payload: SiteConfigUpdate) -> SiteConfig:
    config = get_or_create_site_config(db)
    if payload.active_strategy is not None:
        try:
            get_strategy(payload.active_strategy)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        config.active_strategy = payload.active_strategy
    if payload.site_name is not None:
        config.site_name = payload.site_name
    if payload.feeder_limit_kw is not None:
        config.feeder_limit_kw = payload.feeder_limit_kw
    if payload.safety_margin_kw is not None:
        config.safety_margin_kw = payload.safety_margin_kw
    if payload.default_building_load_kw is not None:
        config.default_building_load_kw = payload.default_building_load_kw
    if payload.tick_interval_minutes is not None:
        config.tick_interval_minutes = payload.tick_interval_minutes

    db.commit()
    db.refresh(config)
    return config


# ---------------------------------------------------------------------------
# Users & Trust Profiles
# ---------------------------------------------------------------------------


def create_user(db: Session, payload: UserCreate) -> UserProfile:
    existing = db.execute(
        select(UserProfile).where(UserProfile.user_code == payload.user_code)
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError(f"User '{payload.user_code}' already exists.")
    initial_trust = compute_trust_score(0, 0, 0)
    user = UserProfile(
        user_code=payload.user_code,
        name=payload.name,
        vehicle_model=payload.vehicle_model,
        trust_score=initial_trust,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def list_users(db: Session) -> list[UserProfile]:
    return list(db.execute(select(UserProfile).order_by(UserProfile.user_code)).scalars())


def get_user_by_code(db: Session, user_code: str) -> UserProfile:
    user = db.execute(
        select(UserProfile).where(UserProfile.user_code == user_code)
    ).scalar_one_or_none()
    if user is None:
        raise NotFoundError(f"User '{user_code}' not found.")
    return user


# ---------------------------------------------------------------------------
# Charging Session Lifecycle
# ---------------------------------------------------------------------------


def create_session(db: Session, payload: SessionCreate) -> SessionResponse:
    arrival_at = ensure_utc(payload.arrival_at or datetime.now(timezone.utc))
    deadline_at = ensure_utc(payload.deadline_at)
    if deadline_at <= arrival_at:
        raise ValidationError("deadline_at must be strictly after arrival_at.")

    occupied = db.execute(
        select(ChargingSession).where(
            ChargingSession.charger_id == payload.charger_id,
            ChargingSession.status.in_(["active", "completed"]),
        )
    ).scalar_one_or_none()
    if occupied is not None:
        raise ConflictError(
            f"Charger '{payload.charger_id}' is already occupied by session #{occupied.id}."
        )

    user = db.execute(
        select(UserProfile).where(UserProfile.user_code == payload.user_code)
    ).scalar_one_or_none()
    if user is None:
        user = UserProfile(
            user_code=payload.user_code,
            name=payload.user_name or payload.user_code,
            vehicle_model=payload.vehicle_model,
            trust_score=compute_trust_score(0, 0, 0),
        )
        db.add(user)
        db.flush()

    req_kwh = compute_required_energy_kwh(
        payload.current_soc, payload.target_soc, payload.battery_capacity_kwh
    )
    initial_status = "completed" if req_kwh <= settings.energy_epsilon_kwh else "active"

    session = ChargingSession(
        user_id=user.id,
        charger_id=payload.charger_id,
        battery_capacity_kwh=payload.battery_capacity_kwh,
        current_soc=payload.current_soc,
        target_soc=payload.target_soc,
        required_energy_kwh=req_kwh,
        delivered_energy_kwh=0.0,
        max_power_kw=payload.max_power_kw,
        allocated_power_kw=0.0,
        arrival_at=arrival_at,
        deadline_at=deadline_at,
        deadline_expired=False,
        deadline_revisions=0,
        waiting_intervals=0,
        status=initial_status,
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    db.refresh(user)
    return _session_to_response(session)


def list_sessions(db: Session, status: str | None = None) -> list[SessionResponse]:
    stmt = select(ChargingSession).order_by(desc(ChargingSession.id))
    if status is not None:
        stmt = stmt.where(ChargingSession.status == status)
    rows = db.execute(stmt).scalars().all()
    return [_session_to_response(s) for s in rows]


def get_session(db: Session, session_id: int) -> SessionResponse:
    session = db.get(ChargingSession, session_id)
    if session is None:
        raise NotFoundError(f"Session #{session_id} not found.")
    return _session_to_response(session)


def revise_deadline(
    db: Session,
    session_id: int,
    new_deadline_at: datetime,
    now: datetime | None = None,
) -> SessionResponse:
    session = db.get(ChargingSession, session_id)
    if session is None:
        raise NotFoundError(f"Session #{session_id} not found.")
    if session.status in ("departed", "cancelled"):
        raise ValidationError(f"Cannot revise deadline for a {session.status} session.")

    ref_now = ensure_utc(now or datetime.now(timezone.utc))
    revised_dt = ensure_utc(new_deadline_at)
    if revised_dt <= ref_now:
        raise ValidationError("new_deadline_at must be strictly in the future.")

    session.deadline_at = revised_dt
    session.deadline_expired = False
    session.deadline_revisions += 1
    db.commit()
    db.refresh(session)
    return _session_to_response(session)


def depart_session(
    db: Session,
    session_id: int,
    departed_at: datetime | None = None,
    verified: bool = True,
) -> SessionResponse:
    session = db.get(ChargingSession, session_id)
    if session is None:
        raise NotFoundError(f"Session #{session_id} not found.")
    if session.status in ("departed", "cancelled"):
        raise ValidationError(f"Session #{session_id} is already {session.status}.")

    depart_time = ensure_utc(departed_at or datetime.now(timezone.utc))
    if depart_time < ensure_utc(session.arrival_at):
        raise ValidationError("departed_at cannot be earlier than arrival_at.")

    outcome = classify_departure_outcome(
        departed_at=depart_time,
        deadline_at=session.deadline_at,
        verified=verified,
        grace_minutes=settings.departure_grace_minutes,
    )

    user = session.user
    if outcome == "reliable":
        user.reliable_departures += 1
    elif outcome == "late":
        user.late_departures += 1
    else:
        user.unverified_departures += 1

    user.trust_score = compute_trust_score(
        user.reliable_departures,
        user.late_departures,
        user.unverified_departures,
    )

    session.departed_at = depart_time
    session.departure_outcome = outcome
    session.status = "departed"
    session.allocated_power_kw = 0.0

    db.commit()
    db.refresh(session)
    db.refresh(user)
    return _session_to_response(session)


def cancel_session(db: Session, session_id: int) -> SessionResponse:
    session = db.get(ChargingSession, session_id)
    if session is None:
        raise NotFoundError(f"Session #{session_id} not found.")
    if session.status in ("departed", "cancelled"):
        raise ValidationError(f"Session #{session_id} is already {session.status}.")
    session.status = "cancelled"
    session.allocated_power_kw = 0.0
    db.commit()
    db.refresh(session)
    return _session_to_response(session)


# ---------------------------------------------------------------------------
# Scheduling Tick Runner & Dashboard
# ---------------------------------------------------------------------------


def run_schedule_tick(
    db: Session,
    payload: ScheduleTickRequest | None = None,
    hooks: HookBundle | None = None,
) -> TickResponse:
    config = get_or_create_site_config(db)
    req = payload or ScheduleTickRequest()
    strategy_name = req.strategy_name or config.active_strategy
    try:
        strategy = get_strategy(strategy_name)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    tick_time = ensure_utc(req.now or datetime.now(timezone.utc))
    dt_minutes = req.dt_minutes or config.tick_interval_minutes
    building_load_kw = (
        req.building_load_kw
        if req.building_load_kw is not None
        else config.default_building_load_kw
    )

    active_sessions = (
        db.execute(
            select(ChargingSession)
            .where(ChargingSession.status == "active")
            .order_by(ChargingSession.id)
        )
        .scalars()
        .all()
    )

    snapshots = tuple(
        EVSnapshot(
            ev_id=str(s.id),
            user_id=s.user.user_code,
            charger_id=s.charger_id,
            battery_capacity_kwh=s.battery_capacity_kwh,
            current_soc=s.current_soc,
            target_soc=s.target_soc,
            required_energy_kwh=s.required_energy_kwh,
            max_power_kw=s.max_power_kw,
            arrival_at=ensure_utc(s.arrival_at),
            deadline_at=ensure_utc(s.deadline_at),
            trust_score=s.user.trust_score,
            waiting_intervals=s.waiting_intervals,
            deadline_expired=s.deadline_expired,
        )
        for s in active_sessions
    )

    tick_input = TickInput(
        now=tick_time,
        dt_minutes=dt_minutes,
        site_feeder_limit_kw=config.feeder_limit_kw,
        building_load_kw=building_load_kw,
        evs=snapshots,
        safety_margin_kw=config.safety_margin_kw,
        charging_efficiency=settings.charging_efficiency,
    )
    output = strategy.schedule(tick_input, hooks=hooks)

    session_map = {str(s.id): s for s in active_sessions}
    charging_count = 0
    for res in output.ev_results:
        sess = session_map[res.ev_id]
        sess.allocated_power_kw = res.allocated_power_kw
        sess.delivered_energy_kwh = round(
            sess.delivered_energy_kwh + res.delivered_energy_kwh, 6
        )
        sess.current_soc = res.new_soc
        sess.required_energy_kwh = res.remaining_energy_kwh
        sess.waiting_intervals = res.new_waiting_intervals
        sess.deadline_expired = res.deadline_expired
        if res.allocated_power_kw > settings.power_epsilon_kw:
            charging_count += 1
        if res.remaining_energy_kwh <= settings.energy_epsilon_kwh:
            sess.status = "completed"
            sess.allocated_power_kw = 0.0

    # Also mark any still-completed sessions past deadline as expired if not departed
    completed_waiting = (
        db.execute(
            select(ChargingSession).where(ChargingSession.status == "completed")
        )
        .scalars()
        .all()
    )
    for cs in completed_waiting:
        if tick_time >= ensure_utc(cs.deadline_at):
            cs.deadline_expired = True

    allocations_payload = [asdict(r) for r in output.ev_results]
    tick_log = ScheduleTickLog(
        tick_time=tick_time,
        strategy_name=output.strategy_name,
        site_feeder_limit_kw=output.site_feeder_limit_kw,
        building_load_kw=output.building_load_kw,
        available_ev_power_kw=output.available_ev_power_kw,
        total_ev_load_kw=output.total_ev_load_kw,
        total_site_load_kw=output.total_site_load_kw,
        feeder_breach=output.feeder_breach,
        active_ev_count=len(active_sessions),
        charging_ev_count=charging_count,
        tariff_multiplier=output.tariff_multiplier,
        allocations_json=json.dumps(allocations_payload),
    )
    db.add(tick_log)
    db.commit()

    return TickResponse(
        strategy_name=output.strategy_name,
        tick_time=output.tick_time,
        dt_minutes=output.dt_minutes,
        site_feeder_limit_kw=output.site_feeder_limit_kw,
        effective_feeder_limit_kw=output.effective_feeder_limit_kw,
        building_load_kw=output.building_load_kw,
        available_ev_power_kw=output.available_ev_power_kw,
        total_ev_load_kw=output.total_ev_load_kw,
        total_site_load_kw=output.total_site_load_kw,
        overload_kw=output.overload_kw,
        feeder_breach=output.feeder_breach,
        tariff_multiplier=output.tariff_multiplier,
        estimated_ev_cost=output.estimated_ev_cost,
        ev_results=[EVTickAllocationResponse(**asdict(r)) for r in output.ev_results],
    )


def list_tick_logs(db: Session, limit: int = 50) -> list[TickLogResponse]:
    logs = (
        db.execute(
            select(ScheduleTickLog).order_by(desc(ScheduleTickLog.id)).limit(limit)
        )
        .scalars()
        .all()
    )
    return [_tick_log_to_response(log) for log in logs]


def get_dashboard_summary(db: Session) -> DashboardResponse:
    config = get_or_create_site_config(db)
    all_sessions = db.execute(select(ChargingSession)).scalars().all()
    active = [s for s in all_sessions if s.status == "active"]
    completed = [s for s in all_sessions if s.status == "completed"]
    departed = [s for s in all_sessions if s.status == "departed"]

    total_alloc = round(sum(s.allocated_power_kw for s in active), 4)
    _, avail = compute_available_ev_power_kw(
        config.feeder_limit_kw,
        config.default_building_load_kw,
        config.safety_margin_kw,
    )
    headroom = round(max(0.0, avail - total_alloc), 4)

    return DashboardResponse(
        site_config=SiteConfigResponse.model_validate(config),
        active_sessions_count=len(active),
        completed_sessions_count=len(completed),
        departed_sessions_count=len(departed),
        total_allocated_ev_kw=total_alloc,
        available_headroom_kw=headroom,
        active_sessions=[_session_to_response(s) for s in active],
        recent_ticks=list_tick_logs(db, limit=20),
        strategies=[StrategyInfoResponse(**s) for s in list_strategies()],
    )


# ---------------------------------------------------------------------------
# Simulation Benchmarking
# ---------------------------------------------------------------------------


def run_benchmark_simulation(
    payload: SimulationRunRequest,
) -> SimulationComparisonResponse:
    if not payload.strategies:
        raise ValidationError("At least one strategy name must be provided.")
    for name in payload.strategies:
        try:
            get_strategy(name)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    if payload.preset_name is not None:
        scenario = get_preset_scenario(payload.preset_name)
    else:
        if not payload.building_load_kw_series or not payload.evs:
            raise ValidationError(
                "Custom simulation requires both 'building_load_kw_series' and 'evs'."
            )
        total_steps = len(payload.building_load_kw_series)
        for ev in payload.evs:
            if ev.departure_step > total_steps:
                raise ValidationError(
                    f"EV '{ev.ev_id}' departure_step ({ev.departure_step}) exceeds "
                    f"building_load_kw_series length ({total_steps})."
                )
        scenario = SimulationScenario(
            name=payload.scenario_name,
            description="Custom simulation scenario",
            start_time=datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc),
            dt_minutes=payload.dt_minutes,
            site_feeder_limit_kw=payload.site_feeder_limit_kw,
            building_load_kw_series=tuple(payload.building_load_kw_series),
            evs=tuple(
                SimulationEVSpec(
                    ev_id=ev.ev_id,
                    user_id=ev.user_id,
                    charger_id=ev.charger_id,
                    battery_capacity_kwh=ev.battery_capacity_kwh,
                    initial_soc=ev.initial_soc,
                    target_soc=ev.target_soc,
                    max_power_kw=ev.max_power_kw,
                    arrival_step=ev.arrival_step,
                    deadline_step=ev.deadline_step,
                    departure_step=ev.departure_step,
                    trust_score=ev.trust_score,
                )
                for ev in payload.evs
            ),
            safety_margin_kw=payload.safety_margin_kw,
        )

    comparison: SimulationComparisonResult = compare_strategies(
        scenario=scenario,
        strategy_names=payload.strategies,
    )

    serialized_results: dict[str, StrategySimulationResponse] = {}
    for s_name, s_res in comparison.results.items():
        serialized_results[s_name] = StrategySimulationResponse(
            strategy_name=s_res.strategy_name,
            kpis=SimulationKPIResponse(**asdict(s_res.kpis)),
            intervals=[
                SimulationIntervalResponse(
                    tick_time=t.tick_time,
                    building_load_kw=t.building_load_kw,
                    available_ev_power_kw=t.available_ev_power_kw,
                    total_ev_load_kw=t.total_ev_load_kw,
                    total_site_load_kw=t.total_site_load_kw,
                    overload_kw=t.overload_kw,
                    feeder_breach=t.feeder_breach,
                    tariff_multiplier=t.tariff_multiplier,
                )
                for t in s_res.intervals
            ],
        )

    return SimulationComparisonResponse(
        scenario_name=comparison.scenario_name,
        scenario_description=comparison.scenario_description,
        dt_minutes=comparison.dt_minutes,
        total_steps=comparison.total_steps,
        site_feeder_limit_kw=comparison.site_feeder_limit_kw,
        results=serialized_results,
    )

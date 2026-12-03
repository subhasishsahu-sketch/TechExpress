"""Pydantic v2 request and response schemas for the ChargeSync REST API."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class UserCreate(BaseModel):
    user_code: str = Field(..., min_length=2, max_length=64)
    name: str = Field(..., min_length=1, max_length=120)
    vehicle_model: str | None = Field(default=None, max_length=120)


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_code: str
    name: str
    vehicle_model: str | None
    reliable_departures: int
    late_departures: int
    unverified_departures: int
    trust_score: float
    created_at: datetime
    updated_at: datetime


class SiteConfigUpdate(BaseModel):
    site_name: str | None = Field(default=None, min_length=1, max_length=120)
    feeder_limit_kw: float | None = Field(default=None, gt=0.0, le=5000.0)
    safety_margin_kw: float | None = Field(default=None, ge=0.0, le=1000.0)
    default_building_load_kw: float | None = Field(default=None, ge=0.0, le=5000.0)
    tick_interval_minutes: int | None = Field(default=None, ge=1, le=120)
    active_strategy: str | None = Field(default=None, min_length=1, max_length=64)


class SiteConfigResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    site_name: str
    feeder_limit_kw: float
    safety_margin_kw: float
    default_building_load_kw: float
    tick_interval_minutes: int
    active_strategy: str
    updated_at: datetime


class SessionCreate(BaseModel):
    user_code: str = Field(..., min_length=2, max_length=64)
    user_name: str | None = Field(default=None, min_length=1, max_length=120)
    vehicle_model: str | None = Field(default=None, max_length=120)
    charger_id: str = Field(..., min_length=1, max_length=64)
    battery_capacity_kwh: float = Field(..., gt=0.0, le=300.0)
    current_soc: float = Field(..., ge=0.0, le=100.0)
    target_soc: float = Field(..., gt=0.0, le=100.0)
    max_power_kw: float = Field(..., gt=0.0, le=350.0)
    arrival_at: datetime | None = None
    deadline_at: datetime

    @model_validator(mode="after")
    def validate_soc_and_deadline(self) -> SessionCreate:
        if self.target_soc < self.current_soc:
            raise ValueError("target_soc must be greater than or equal to current_soc")
        if self.arrival_at is not None and self.deadline_at <= self.arrival_at:
            raise ValueError("deadline_at must be strictly after arrival_at")
        return self


class DeadlineReviseRequest(BaseModel):
    new_deadline_at: datetime
    now: datetime | None = None


class DepartSessionRequest(BaseModel):
    departed_at: datetime | None = None
    verified: bool = True


class SessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    user_code: str
    trust_score: float
    charger_id: str
    battery_capacity_kwh: float
    current_soc: float
    target_soc: float
    required_energy_kwh: float
    delivered_energy_kwh: float
    max_power_kw: float
    allocated_power_kw: float
    arrival_at: datetime
    deadline_at: datetime
    departed_at: datetime | None
    deadline_expired: bool
    deadline_revisions: int
    waiting_intervals: int
    status: str
    departure_outcome: str | None
    created_at: datetime
    updated_at: datetime


class ScheduleTickRequest(BaseModel):
    strategy_name: str | None = None
    building_load_kw: float | None = Field(default=None, ge=0.0, le=5000.0)
    now: datetime | None = None
    dt_minutes: int | None = Field(default=None, ge=1, le=120)


class EVTickAllocationResponse(BaseModel):
    ev_id: str
    user_id: str
    charger_id: str
    allocated_power_kw: float
    delivered_energy_kwh: float
    new_soc: float
    remaining_energy_kwh: float
    remaining_time_hours: float
    urgency: float
    fairness_bonus: float
    trust_score: float
    priority_score: float
    is_feasible: bool
    deadline_expired: bool
    new_waiting_intervals: int
    tier: int
    reason: str


class TickResponse(BaseModel):
    strategy_name: str
    tick_time: datetime
    dt_minutes: int
    site_feeder_limit_kw: float
    effective_feeder_limit_kw: float
    building_load_kw: float
    available_ev_power_kw: float
    total_ev_load_kw: float
    total_site_load_kw: float
    overload_kw: float
    feeder_breach: bool
    tariff_multiplier: float
    estimated_ev_cost: float
    ev_results: list[EVTickAllocationResponse]


class TickLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    tick_time: datetime
    strategy_name: str
    site_feeder_limit_kw: float
    building_load_kw: float
    available_ev_power_kw: float
    total_ev_load_kw: float
    total_site_load_kw: float
    feeder_breach: bool
    active_ev_count: int
    charging_ev_count: int
    tariff_multiplier: float
    allocations: list[dict[str, object]]
    created_at: datetime


class StrategyInfoResponse(BaseModel):
    name: str
    description: str


class DashboardResponse(BaseModel):
    site_config: SiteConfigResponse
    active_sessions_count: int
    completed_sessions_count: int
    departed_sessions_count: int
    total_allocated_ev_kw: float
    available_headroom_kw: float
    active_sessions: list[SessionResponse]
    recent_ticks: list[TickLogResponse]
    strategies: list[StrategyInfoResponse]


class SimulationEVSpecSchema(BaseModel):
    ev_id: str = Field(..., min_length=1, max_length=64)
    user_id: str = Field(..., min_length=1, max_length=64)
    charger_id: str = Field(..., min_length=1, max_length=64)
    battery_capacity_kwh: float = Field(..., gt=0.0, le=300.0)
    initial_soc: float = Field(..., ge=0.0, le=100.0)
    target_soc: float = Field(..., gt=0.0, le=100.0)
    max_power_kw: float = Field(..., gt=0.0, le=350.0)
    arrival_step: int = Field(..., ge=0)
    deadline_step: int = Field(..., gt=0)
    departure_step: int = Field(..., gt=0)
    trust_score: float = Field(default=0.80, ge=0.20, le=1.0)

    @model_validator(mode="after")
    def validate_steps_and_soc(self) -> SimulationEVSpecSchema:
        if self.target_soc < self.initial_soc:
            raise ValueError("target_soc must be >= initial_soc")
        if self.deadline_step <= self.arrival_step:
            raise ValueError("deadline_step must be > arrival_step")
        if self.departure_step <= self.arrival_step:
            raise ValueError("departure_step must be > arrival_step")
        return self


class SimulationRunRequest(BaseModel):
    preset_name: Literal["evening_peak", "trust_gaming", "tight_feeder"] | None = None
    strategies: list[str] = Field(
        default_factory=lambda: ["proposed", "edf", "basic_urgency", "uncoordinated"]
    )
    # Optional custom scenario fields (used if preset_name is None)
    scenario_name: str = Field(default="custom_scenario", min_length=1, max_length=120)
    dt_minutes: int = Field(default=15, ge=1, le=120)
    site_feeder_limit_kw: float = Field(default=100.0, gt=0.0, le=5000.0)
    safety_margin_kw: float = Field(default=0.0, ge=0.0, le=1000.0)
    building_load_kw_series: list[float] | None = None
    evs: list[SimulationEVSpecSchema] | None = None


class SimulationKPIResponse(BaseModel):
    strategy_name: str
    total_energy_requested_kwh: float
    total_energy_delivered_kwh: float
    demand_fulfillment_rate: float
    deadlines_met_count: int
    deadlines_total_count: int
    deadline_satisfaction_rate: float
    trusted_deadline_satisfaction_rate: float
    peak_site_load_kw: float
    feeder_limit_kw: float
    feeder_breach_count: int
    max_overload_kw: float
    total_overload_kwh: float
    max_waiting_intervals: int
    avg_waiting_intervals: float
    jain_fairness_index: float
    estimated_energy_cost: float


class SimulationIntervalResponse(BaseModel):
    tick_time: datetime
    building_load_kw: float
    available_ev_power_kw: float
    total_ev_load_kw: float
    total_site_load_kw: float
    overload_kw: float
    feeder_breach: bool
    tariff_multiplier: float


class StrategySimulationResponse(BaseModel):
    strategy_name: str
    kpis: SimulationKPIResponse
    intervals: list[SimulationIntervalResponse]


class SimulationComparisonResponse(BaseModel):
    scenario_name: str
    scenario_description: str
    dt_minutes: int
    total_steps: int
    site_feeder_limit_kw: float
    results: dict[str, StrategySimulationResponse]


class PresetScenarioInfoResponse(BaseModel):
    name: str
    description: str
    dt_minutes: int
    total_steps: int
    site_feeder_limit_kw: float
    ev_count: int

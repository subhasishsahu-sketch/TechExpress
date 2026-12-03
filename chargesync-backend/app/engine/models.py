"""Pure dataclass domain models for the ChargeSync scheduling engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class EVSnapshot:
    """Immutable snapshot of an EV session entering a scheduling tick."""

    ev_id: str
    user_id: str
    charger_id: str
    battery_capacity_kwh: float
    current_soc: float
    target_soc: float
    required_energy_kwh: float
    max_power_kw: float
    arrival_at: datetime
    deadline_at: datetime
    trust_score: float = 0.80
    waiting_intervals: int = 0
    deadline_expired: bool = False


@dataclass(frozen=True)
class TickInput:
    """Inputs required to execute a single scheduling tick."""

    now: datetime
    dt_minutes: int
    site_feeder_limit_kw: float
    building_load_kw: float
    evs: tuple[EVSnapshot, ...]
    safety_margin_kw: float = 0.0
    charging_efficiency: float = 1.0


@dataclass(frozen=True)
class EVResult:
    """Per-EV scheduling decision and updated state after a tick."""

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
    tier: int = 0
    reason: str = ""


@dataclass(frozen=True)
class TickOutput:
    """Complete output of a single scheduling tick."""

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
    ev_results: tuple[EVResult, ...] = field(default_factory=tuple)

"""Multi-interval simulation runner, preset scenarios, and KPI calculator."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.config import settings
from app.engine.hooks import HookBundle
from app.engine.models import EVSnapshot, TickInput, TickOutput
from app.engine.policies import compute_required_energy_kwh, ensure_utc
from app.engine.strategies import get_strategy


@dataclass(frozen=True)
class SimulationEVSpec:
    """Definition of an EV participating in a multi-interval simulation."""

    ev_id: str
    user_id: str
    charger_id: str
    battery_capacity_kwh: float
    initial_soc: float
    target_soc: float
    max_power_kw: float
    arrival_step: int
    deadline_step: int
    departure_step: int
    trust_score: float = 0.80


@dataclass(frozen=True)
class SimulationScenario:
    """Complete scenario specification for multi-interval benchmarking."""

    name: str
    description: str
    start_time: datetime
    dt_minutes: int
    site_feeder_limit_kw: float
    building_load_kw_series: tuple[float, ...]
    evs: tuple[SimulationEVSpec, ...]
    safety_margin_kw: float = 0.0
    charging_efficiency: float = 1.0


@dataclass(frozen=True)
class SimulationKPIs:
    """Summary KPIs computed over a single strategy's simulation run."""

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


@dataclass(frozen=True)
class StrategySimulationResult:
    """Full output of running one strategy on a scenario."""

    strategy_name: str
    kpis: SimulationKPIs
    intervals: tuple[TickOutput, ...]


@dataclass(frozen=True)
class SimulationComparisonResult:
    """Side-by-side comparison of multiple strategies on the same scenario."""

    scenario_name: str
    scenario_description: str
    dt_minutes: int
    total_steps: int
    site_feeder_limit_kw: float
    results: dict[str, StrategySimulationResult] = field(default_factory=dict)


def _compute_jain_index(values: list[float]) -> float:
    """Jain's Fairness Index in [0, 1] across per-EV fulfillment ratios."""
    n = len(values)
    if n == 0:
        return 1.0
    sum_sq = sum(v * v for v in values)
    if sum_sq <= 1e-12:
        return 1.0
    total = sum(values)
    return round((total * total) / (n * sum_sq), 6)


def run_simulation(
    scenario: SimulationScenario,
    strategy_name: str,
    hooks: HookBundle | None = None,
) -> StrategySimulationResult:
    """Simulate a single strategy across all intervals in `scenario`."""
    strategy = get_strategy(strategy_name)
    start_utc = ensure_utc(scenario.start_time)
    dt = timedelta(minutes=scenario.dt_minutes)
    dt_hours = scenario.dt_minutes / 60.0
    total_steps = len(scenario.building_load_kw_series)

    # Track live mutable state per EV during the simulation
    state: dict[str, dict[str, object]] = {}
    initial_requested: dict[str, float] = {}
    max_wait_seen: dict[str, int] = {}
    total_wait_seen: dict[str, int] = {}
    deadline_met_flag: dict[str, bool] = {}

    for spec in scenario.evs:
        req = compute_required_energy_kwh(
            spec.initial_soc, spec.target_soc, spec.battery_capacity_kwh
        )
        initial_requested[spec.ev_id] = req
        max_wait_seen[spec.ev_id] = 0
        total_wait_seen[spec.ev_id] = 0
        deadline_met_flag[spec.ev_id] = req <= settings.energy_epsilon_kwh
        state[spec.ev_id] = {
            "spec": spec,
            "current_soc": spec.initial_soc,
            "required_energy_kwh": req,
            "waiting_intervals": 0,
            "deadline_expired": False,
            "delivered_total_kwh": 0.0,
        }

    intervals: list[TickOutput] = []
    for step in range(total_steps):
        tick_time = start_utc + step * dt
        building_load = scenario.building_load_kw_series[step]

        active_snapshots: list[EVSnapshot] = []
        for spec in scenario.evs:
            if spec.arrival_step <= step < spec.departure_step:
                st = state[spec.ev_id]
                arrival_dt = start_utc + spec.arrival_step * dt
                deadline_dt = start_utc + spec.deadline_step * dt
                req_kwh = float(st["required_energy_kwh"])
                expired = bool(st["deadline_expired"]) or (
                    step >= spec.deadline_step and req_kwh > settings.energy_epsilon_kwh
                )
                active_snapshots.append(
                    EVSnapshot(
                        ev_id=spec.ev_id,
                        user_id=spec.user_id,
                        charger_id=spec.charger_id,
                        battery_capacity_kwh=spec.battery_capacity_kwh,
                        current_soc=float(st["current_soc"]),
                        target_soc=spec.target_soc,
                        required_energy_kwh=req_kwh,
                        max_power_kw=spec.max_power_kw,
                        arrival_at=arrival_dt,
                        deadline_at=deadline_dt,
                        trust_score=spec.trust_score,
                        waiting_intervals=int(st["waiting_intervals"]),
                        deadline_expired=expired,
                    )
                )

        tick_input = TickInput(
            now=tick_time,
            dt_minutes=scenario.dt_minutes,
            site_feeder_limit_kw=scenario.site_feeder_limit_kw,
            building_load_kw=building_load,
            evs=tuple(active_snapshots),
            safety_margin_kw=scenario.safety_margin_kw,
            charging_efficiency=scenario.charging_efficiency,
        )
        # Use fresh default HookBundle per tick unless caller passed custom hooks
        tick_hooks = hooks or HookBundle.default()
        tick_output = strategy.schedule(tick_input, hooks=tick_hooks)
        intervals.append(tick_output)

        for res in tick_output.ev_results:
            st = state[res.ev_id]
            spec = st["spec"]
            assert isinstance(spec, SimulationEVSpec)
            st["current_soc"] = res.new_soc
            st["required_energy_kwh"] = res.remaining_energy_kwh
            st["waiting_intervals"] = res.new_waiting_intervals
            st["deadline_expired"] = res.deadline_expired
            st["delivered_total_kwh"] = float(st["delivered_total_kwh"]) + res.delivered_energy_kwh

            if res.new_waiting_intervals > max_wait_seen[res.ev_id]:
                max_wait_seen[res.ev_id] = res.new_waiting_intervals
            if res.new_waiting_intervals > 0:
                total_wait_seen[res.ev_id] += 1

            # Check if target reached on or before deadline step
            # After executing step `k`, time advances to `k + 1`.
            if (step + 1) <= spec.deadline_step and res.remaining_energy_kwh <= settings.energy_epsilon_kwh:
                deadline_met_flag[res.ev_id] = True

    total_requested = round(sum(initial_requested.values()), 6)
    total_delivered = round(
        sum(float(state[s.ev_id]["delivered_total_kwh"]) for s in scenario.evs), 6
    )
    fulfillment_rate = (
        round(min(1.0, total_delivered / total_requested), 6)
        if total_requested > 0.0
        else 1.0
    )

    deadlines_total = len(scenario.evs)
    deadlines_met = sum(1 for met in deadline_met_flag.values() if met)
    deadline_sat_rate = round(deadlines_met / deadlines_total, 6) if deadlines_total else 1.0

    trusted_evs = [s for s in scenario.evs if s.trust_score >= 0.70]
    trusted_met = sum(1 for s in trusted_evs if deadline_met_flag[s.ev_id])
    trusted_sat_rate = (
        round(trusted_met / len(trusted_evs), 6) if trusted_evs else 1.0
    )

    peak_site_load = round(max((t.total_site_load_kw for t in intervals), default=0.0), 6)
    breach_count = sum(1 for t in intervals if t.feeder_breach)
    max_overload = round(max((t.overload_kw for t in intervals), default=0.0), 6)
    total_overload_kwh = round(sum(t.overload_kw * dt_hours for t in intervals), 6)

    per_ev_fulfillment = [
        (
            min(1.0, float(state[s.ev_id]["delivered_total_kwh"]) / initial_requested[s.ev_id])
            if initial_requested[s.ev_id] > 0.0
            else 1.0
        )
        for s in scenario.evs
    ]
    max_wait = max(max_wait_seen.values(), default=0)
    avg_wait = round(
        sum(total_wait_seen.values()) / len(scenario.evs), 4
    ) if scenario.evs else 0.0
    total_cost = round(sum(t.estimated_ev_cost for t in intervals), 6)

    kpis = SimulationKPIs(
        strategy_name=strategy_name,
        total_energy_requested_kwh=total_requested,
        total_energy_delivered_kwh=total_delivered,
        demand_fulfillment_rate=fulfillment_rate,
        deadlines_met_count=deadlines_met,
        deadlines_total_count=deadlines_total,
        deadline_satisfaction_rate=deadline_sat_rate,
        trusted_deadline_satisfaction_rate=trusted_sat_rate,
        peak_site_load_kw=peak_site_load,
        feeder_limit_kw=scenario.site_feeder_limit_kw,
        feeder_breach_count=breach_count,
        max_overload_kw=max_overload,
        total_overload_kwh=total_overload_kwh,
        max_waiting_intervals=max_wait,
        avg_waiting_intervals=avg_wait,
        jain_fairness_index=_compute_jain_index(per_ev_fulfillment),
        estimated_energy_cost=total_cost,
    )

    return StrategySimulationResult(
        strategy_name=strategy_name,
        kpis=kpis,
        intervals=tuple(intervals),
    )


def compare_strategies(
    scenario: SimulationScenario,
    strategy_names: tuple[str, ...] | list[str] = (
        "proposed",
        "edf",
        "basic_urgency",
        "uncoordinated",
    ),
    hooks: HookBundle | None = None,
) -> SimulationComparisonResult:
    """Benchmark multiple strategies over the exact same scenario."""
    results: dict[str, StrategySimulationResult] = {}
    for name in strategy_names:
        results[name] = run_simulation(scenario, name, hooks=hooks)
    return SimulationComparisonResult(
        scenario_name=scenario.name,
        scenario_description=scenario.description,
        dt_minutes=scenario.dt_minutes,
        total_steps=len(scenario.building_load_kw_series),
        site_feeder_limit_kw=scenario.site_feeder_limit_kw,
        results=results,
    )


def _build_preset_scenarios() -> dict[str, SimulationScenario]:
    base_start = datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc)

    # 1. Bhubaneswar Residential / IT Cluster Evening Peak (16 intervals = 4 hours, 6 PM - 10 PM)
    evening_peak = SimulationScenario(
        name="evening_peak",
        description=(
            "6:00 PM - 10:00 PM residential & IT campus evening peak (16 x 15-min intervals) "
            "with rising building load, 100 kW feeder cap, and mixed trust/urgency EVs."
        ),
        start_time=base_start,
        dt_minutes=15,
        site_feeder_limit_kw=100.0,
        building_load_kw_series=(
            52.0, 56.0, 62.0, 68.0,
            72.0, 74.0, 72.0, 70.0,
            66.0, 62.0, 58.0, 54.0,
            50.0, 46.0, 42.0, 40.0,
        ),
        evs=(
            SimulationEVSpec("EV-101", "DRV-01", "CH-01", 60.0, 25.0, 80.0, 11.0, 0, 10, 12, 0.92),
            SimulationEVSpec("EV-102", "DRV-02", "CH-02", 50.0, 30.0, 85.0, 11.0, 0, 8, 10, 0.88),
            SimulationEVSpec("EV-103", "DRV-03", "CH-03", 45.0, 20.0, 80.0, 7.4, 1, 6, 14, 0.30),
            SimulationEVSpec("EV-104", "DRV-04", "CH-04", 70.0, 40.0, 90.0, 11.0, 1, 14, 16, 0.85),
            SimulationEVSpec("EV-105", "DRV-05", "CH-05", 40.0, 15.0, 75.0, 7.4, 2, 9, 11, 0.90),
            SimulationEVSpec("EV-106", "DRV-06", "CH-06", 55.0, 35.0, 85.0, 11.0, 2, 12, 16, 0.78),
            SimulationEVSpec("EV-107", "DRV-07", "CH-07", 65.0, 20.0, 70.0, 11.0, 3, 7, 15, 0.25),
            SimulationEVSpec("EV-108", "DRV-08", "CH-08", 50.0, 50.0, 90.0, 7.4, 4, 15, 16, 0.95),
        ),
    )

    # 2. Trust-Gaming & Expired-Deadline Stress Test (12 intervals = 3 hours)
    trust_gaming = SimulationScenario(
        name="trust_gaming",
        description=(
            "Demonstrates deadline gaming & overstaying: low-trust EVs declare unrealistically "
            "early deadlines and stay plugged in past expiry while reliable EVs compete for power."
        ),
        start_time=base_start,
        dt_minutes=15,
        site_feeder_limit_kw=70.0,
        building_load_kw_series=(45.0,) * 12,  # Constant 25 kW available for EVs
        evs=(
            SimulationEVSpec("EV-GAMER-1", "GAMER-1", "CH-01", 60.0, 10.0, 90.0, 11.0, 0, 3, 12, 0.25),
            SimulationEVSpec("EV-GAMER-2", "GAMER-2", "CH-02", 60.0, 15.0, 90.0, 11.0, 0, 4, 12, 0.30),
            SimulationEVSpec("EV-TRUST-1", "TRUST-1", "CH-03", 40.0, 35.0, 85.0, 11.0, 0, 8, 9, 0.95),
            SimulationEVSpec("EV-TRUST-2", "TRUST-2", "CH-04", 50.0, 40.0, 85.0, 11.0, 1, 9, 10, 0.92),
            SimulationEVSpec("EV-TRUST-3", "TRUST-3", "CH-05", 45.0, 30.0, 80.0, 7.4, 2, 11, 12, 0.88),
        ),
    )

    # 3. Tight Feeder Safety Scenario (10 intervals = 2.5 hours)
    tight_feeder = SimulationScenario(
        name="tight_feeder",
        description=(
            "Severely constrained apartment feeder (60 kW limit) during dinner peak where "
            "uncoordinated charging trips protective relays while coordinated schedulers stay safe."
        ),
        start_time=base_start,
        dt_minutes=15,
        site_feeder_limit_kw=60.0,
        building_load_kw_series=(38.0, 40.0, 42.0, 44.0, 42.0, 40.0, 38.0, 36.0, 34.0, 32.0),
        evs=(
            SimulationEVSpec("EV-A", "U-A", "CH-01", 50.0, 30.0, 80.0, 11.0, 0, 8, 10, 0.90),
            SimulationEVSpec("EV-B", "U-B", "CH-02", 40.0, 20.0, 75.0, 11.0, 0, 6, 8, 0.85),
            SimulationEVSpec("EV-C", "U-C", "CH-03", 60.0, 45.0, 85.0, 11.0, 0, 9, 10, 0.80),
            SimulationEVSpec("EV-D", "U-D", "CH-04", 45.0, 25.0, 70.0, 7.4, 1, 7, 9, 0.65),
            SimulationEVSpec("EV-E", "U-E", "CH-05", 55.0, 35.0, 80.0, 7.4, 2, 10, 10, 0.92),
        ),
    )

    return {
        "evening_peak": evening_peak,
        "trust_gaming": trust_gaming,
        "tight_feeder": tight_feeder,
    }


PRESET_SCENARIOS: dict[str, SimulationScenario] = _build_preset_scenarios()


def get_preset_scenario(name: str) -> SimulationScenario:
    """Retrieve a built-in benchmark scenario by name."""
    if name not in PRESET_SCENARIOS:
        available = ", ".join(sorted(PRESET_SCENARIOS))
        raise ValueError(f"Unknown preset scenario '{name}'. Available: {available}")
    return PRESET_SCENARIOS[name]


def list_preset_scenarios() -> list[dict[str, object]]:
    """Return metadata for all built-in preset scenarios."""
    return [
        {
            "name": s.name,
            "description": s.description,
            "dt_minutes": s.dt_minutes,
            "total_steps": len(s.building_load_kw_series),
            "site_feeder_limit_kw": s.site_feeder_limit_kw,
            "ev_count": len(s.evs),
        }
        for s in PRESET_SCENARIOS.values()
    ]

"""Scheduling strategy protocol, registry, proposed algorithm, and 3 baselines."""

from __future__ import annotations

from typing import Callable, Protocol

from app.config import settings
from app.engine.hooks import HookBundle
from app.engine.models import EVResult, EVSnapshot, TickInput, TickOutput
from app.engine.policies import (
    compute_available_ev_power_kw,
    compute_energy_delivered_kwh,
    compute_ev_power_cap_kw,
    compute_fairness_bonus,
    compute_new_soc,
    compute_priority_score,
    compute_remaining_time_hours,
    compute_urgency,
    ensure_utc,
    is_deadline_expired,
    is_feasible,
    update_waiting_intervals,
)


class SchedulingStrategy(Protocol):
    """Common interface implemented by all ChargeSync scheduling strategies."""

    name: str
    description: str

    def schedule(
        self, tick_input: TickInput, hooks: HookBundle | None = None
    ) -> TickOutput: ...


STRATEGY_REGISTRY: dict[str, SchedulingStrategy] = {}


def register_strategy(name: str) -> Callable[[type], type]:
    """Class decorator registering an instance of a strategy under `name`."""

    def decorator(cls: type) -> type:
        instance = cls()
        instance.name = name
        STRATEGY_REGISTRY[name] = instance
        return cls

    return decorator


def get_strategy(name: str) -> SchedulingStrategy:
    """Look up a registered strategy by name."""
    if name not in STRATEGY_REGISTRY:
        available = ", ".join(sorted(STRATEGY_REGISTRY))
        raise ValueError(f"Unknown strategy '{name}'. Available strategies: {available}")
    return STRATEGY_REGISTRY[name]


def list_strategies() -> list[dict[str, str]]:
    """Return metadata for all registered strategies."""
    return [
        {"name": name, "description": strategy.description}
        for name, strategy in STRATEGY_REGISTRY.items()
    ]


def _finalize_tick_output(
    strategy_name: str,
    tick_input: TickInput,
    hooks: HookBundle,
    building_load_kw: float,
    effective_limit_kw: float,
    available_ev_power_kw: float,
    allocations: dict[str, float],
    metrics: dict[str, dict[str, object]],
) -> TickOutput:
    """Convert raw power allocations into a complete TickOutput and dispatch hooks."""
    dt_hours = tick_input.dt_minutes / 60.0
    ev_results: list[EVResult] = []
    total_ev_load_kw = 0.0

    for ev in tick_input.evs:
        alloc = round(max(0.0, allocations.get(ev.ev_id, 0.0)), 6)
        total_ev_load_kw += alloc
        delivered = compute_energy_delivered_kwh(
            allocated_power_kw=alloc,
            dt_hours=dt_hours,
            required_energy_kwh=ev.required_energy_kwh,
            charging_efficiency=tick_input.charging_efficiency,
        )
        remaining_after = round(max(0.0, ev.required_energy_kwh - delivered), 6)
        if remaining_after <= settings.energy_epsilon_kwh:
            remaining_after = 0.0
        new_soc = compute_new_soc(
            current_soc=ev.current_soc,
            delivered_kwh=delivered,
            battery_capacity_kwh=ev.battery_capacity_kwh,
            target_soc=ev.target_soc,
        )
        ev_meta = metrics[ev.ev_id]
        new_wait = update_waiting_intervals(
            prev_waiting_intervals=ev.waiting_intervals,
            allocated_power_kw=alloc,
            remaining_energy_after_kwh=remaining_after,
        )
        ev_results.append(
            EVResult(
                ev_id=ev.ev_id,
                user_id=ev.user_id,
                charger_id=ev.charger_id,
                allocated_power_kw=alloc,
                delivered_energy_kwh=delivered,
                new_soc=new_soc,
                remaining_energy_kwh=remaining_after,
                remaining_time_hours=float(ev_meta["remaining_time_hours"]),
                urgency=float(ev_meta["urgency"]),
                fairness_bonus=float(ev_meta["fairness_bonus"]),
                trust_score=ev.trust_score,
                priority_score=float(ev_meta["priority_score"]),
                is_feasible=bool(ev_meta["is_feasible"]),
                deadline_expired=bool(ev_meta["deadline_expired"]),
                new_waiting_intervals=new_wait,
                tier=int(ev_meta.get("tier", 0)),
                reason=str(ev_meta.get("reason", "")),
            )
        )

    total_ev_load_kw = round(total_ev_load_kw, 6)
    total_site_load_kw = round(building_load_kw + total_ev_load_kw, 6)
    overload_kw = round(max(0.0, total_site_load_kw - effective_limit_kw), 6)
    feeder_breach = overload_kw > 1e-5

    tariff_multiplier = hooks.tariff_hook.get_multiplier(tick_input, total_ev_load_kw)
    estimated_ev_cost = round(total_ev_load_kw * dt_hours * tariff_multiplier, 6)
    hooks.actuator.dispatch(tick_input, {r.ev_id: r.allocated_power_kw for r in ev_results})

    return TickOutput(
        strategy_name=strategy_name,
        tick_time=tick_input.now,
        dt_minutes=tick_input.dt_minutes,
        site_feeder_limit_kw=tick_input.site_feeder_limit_kw,
        effective_feeder_limit_kw=effective_limit_kw,
        building_load_kw=round(building_load_kw, 6),
        available_ev_power_kw=available_ev_power_kw,
        total_ev_load_kw=total_ev_load_kw,
        total_site_load_kw=total_site_load_kw,
        overload_kw=overload_kw,
        feeder_breach=feeder_breach,
        tariff_multiplier=tariff_multiplier,
        estimated_ev_cost=estimated_ev_cost,
        ev_results=tuple(ev_results),
    )


def _compute_common_ev_metrics(
    ev: EVSnapshot,
    tick_input: TickInput,
) -> dict[str, object]:
    """Compute common per-EV telemetry for a scheduling tick."""
    remaining_hours = compute_remaining_time_hours(tick_input.now, ev.deadline_at)
    expired = ev.deadline_expired or is_deadline_expired(
        tick_input.now, ev.deadline_at, ev.required_energy_kwh
    )
    urgency = compute_urgency(ev.required_energy_kwh, remaining_hours, ev.max_power_kw)
    fairness_bonus = compute_fairness_bonus(ev.waiting_intervals)
    feasible = is_feasible(ev.required_energy_kwh, remaining_hours, ev.max_power_kw)
    priority_score = compute_priority_score(
        urgency=urgency,
        trust_score=ev.trust_score,
        waiting_intervals=ev.waiting_intervals,
        deadline_expired=expired,
    )
    return {
        "remaining_time_hours": round(remaining_hours, 6),
        "deadline_expired": expired,
        "urgency": urgency,
        "fairness_bonus": fairness_bonus,
        "is_feasible": feasible,
        "priority_score": priority_score,
    }


def _greedy_allocate(
    ordered_evs: list[EVSnapshot],
    available_power_kw: float,
    dt_hours: float,
    charging_efficiency: float,
) -> dict[str, float]:
    """Allocate available power greedily in priority order up to each EV's cap."""
    allocations: dict[str, float] = {}
    remaining_budget = max(0.0, available_power_kw)

    for ev in ordered_evs:
        cap = compute_ev_power_cap_kw(
            max_power_kw=ev.max_power_kw,
            required_energy_kwh=ev.required_energy_kwh,
            dt_hours=dt_hours,
            charging_efficiency=charging_efficiency,
        )
        alloc = round(min(cap, remaining_budget), 6) if cap > 0.0 else 0.0
        allocations[ev.ev_id] = alloc
        remaining_budget = max(0.0, remaining_budget - alloc)
    return allocations


@register_strategy("proposed")
class ProposedTrustFairnessScheduler:
    """Trust-Aware, Fairness-Based Urgency Scheduling with Deadline Enforcement."""

    name: str = "proposed"
    description: str = (
        "Trust-aware, fairness-weighted urgency scheduling with two-tier deadline "
        "enforcement and hard feeder capacity protection."
    )

    def schedule(
        self, tick_input: TickInput, hooks: HookBundle | None = None
    ) -> TickOutput:
        active_hooks = hooks or HookBundle.default()
        building_load_kw = active_hooks.load_provider.get_building_load_kw(tick_input)
        effective_limit_kw, available_ev_power_kw = compute_available_ev_power_kw(
            tick_input.site_feeder_limit_kw,
            building_load_kw,
            tick_input.safety_margin_kw,
        )
        dt_hours = tick_input.dt_minutes / 60.0

        metrics: dict[str, dict[str, object]] = {}
        active_evs: list[EVSnapshot] = []

        for ev in tick_input.evs:
            m = _compute_common_ev_metrics(ev, tick_input)
            expired = bool(m["deadline_expired"])
            needs_energy = ev.required_energy_kwh > settings.energy_epsilon_kwh
            if not needs_energy:
                m["tier"] = 2
                m["reason"] = "target_soc_reached"
            elif expired:
                m["tier"] = 1
                m["reason"] = "deadline_expired_demoted"
                active_evs.append(ev)
            else:
                m["tier"] = 0
                m["reason"] = "active_trust_fairness_urgency"
                active_evs.append(ev)
            metrics[ev.ev_id] = m

        # Sort: Tier 0 (valid deadlines) before Tier 1 (expired), then by composite
        # priority score DESC, trust DESC, urgency DESC, ev_id ASC.
        ordered = sorted(
            active_evs,
            key=lambda ev: (
                int(metrics[ev.ev_id]["tier"]),
                -float(metrics[ev.ev_id]["priority_score"]),
                -ev.trust_score,
                -float(metrics[ev.ev_id]["urgency"]),
                ev.ev_id,
            ),
        )

        raw_allocs = _greedy_allocate(
            ordered,
            available_ev_power_kw,
            dt_hours,
            tick_input.charging_efficiency,
        )
        safe_allocs = active_hooks.safety_guard.enforce(
            raw_allocs,
            available_ev_power_kw,
            tick_input.evs,
            order=[ev.ev_id for ev in ordered],
        )

        return _finalize_tick_output(
            strategy_name=self.name,
            tick_input=tick_input,
            hooks=active_hooks,
            building_load_kw=building_load_kw,
            effective_limit_kw=effective_limit_kw,
            available_ev_power_kw=available_ev_power_kw,
            allocations=safe_allocs,
            metrics=metrics,
        )


@register_strategy("edf")
class EarliestDeadlineFirstScheduler:
    """Earliest Deadline First (EDF) baseline within feeder capacity."""

    name: str = "edf"
    description: str = (
        "Earliest Deadline First baseline sorting active EVs by departure deadline "
        "within available feeder capacity."
    )

    def schedule(
        self, tick_input: TickInput, hooks: HookBundle | None = None
    ) -> TickOutput:
        active_hooks = hooks or HookBundle.default()
        building_load_kw = active_hooks.load_provider.get_building_load_kw(tick_input)
        effective_limit_kw, available_ev_power_kw = compute_available_ev_power_kw(
            tick_input.site_feeder_limit_kw,
            building_load_kw,
            tick_input.safety_margin_kw,
        )
        dt_hours = tick_input.dt_minutes / 60.0

        metrics: dict[str, dict[str, object]] = {}
        active_evs: list[EVSnapshot] = []
        for ev in tick_input.evs:
            m = _compute_common_ev_metrics(ev, tick_input)
            m["tier"] = 0
            if ev.required_energy_kwh > settings.energy_epsilon_kwh:
                m["reason"] = "edf_deadline_order"
                active_evs.append(ev)
            else:
                m["reason"] = "target_soc_reached"
            metrics[ev.ev_id] = m

        ordered = sorted(
            active_evs,
            key=lambda ev: (
                ensure_utc(ev.deadline_at),
                -ev.required_energy_kwh,
                ev.ev_id,
            ),
        )
        raw_allocs = _greedy_allocate(
            ordered,
            available_ev_power_kw,
            dt_hours,
            tick_input.charging_efficiency,
        )
        safe_allocs = active_hooks.safety_guard.enforce(
            raw_allocs,
            available_ev_power_kw,
            tick_input.evs,
            order=[ev.ev_id for ev in ordered],
        )

        return _finalize_tick_output(
            strategy_name=self.name,
            tick_input=tick_input,
            hooks=active_hooks,
            building_load_kw=building_load_kw,
            effective_limit_kw=effective_limit_kw,
            available_ev_power_kw=available_ev_power_kw,
            allocations=safe_allocs,
            metrics=metrics,
        )


@register_strategy("basic_urgency")
class BasicUrgencyScheduler:
    """Pure urgency baseline (ignores trust, fairness waiting boost, and expiry)."""

    name: str = "basic_urgency"
    description: str = (
        "Basic Urgency baseline sorting active EVs solely by required_power/max_power "
        "without trust weighting, fairness boost, or deadline enforcement."
    )

    def schedule(
        self, tick_input: TickInput, hooks: HookBundle | None = None
    ) -> TickOutput:
        active_hooks = hooks or HookBundle.default()
        building_load_kw = active_hooks.load_provider.get_building_load_kw(tick_input)
        effective_limit_kw, available_ev_power_kw = compute_available_ev_power_kw(
            tick_input.site_feeder_limit_kw,
            building_load_kw,
            tick_input.safety_margin_kw,
        )
        dt_hours = tick_input.dt_minutes / 60.0

        metrics: dict[str, dict[str, object]] = {}
        active_evs: list[EVSnapshot] = []
        for ev in tick_input.evs:
            m = _compute_common_ev_metrics(ev, tick_input)
            m["tier"] = 0
            # Basic urgency exposes raw urgency as its priority score
            m["priority_score"] = float(m["urgency"])
            if ev.required_energy_kwh > settings.energy_epsilon_kwh:
                m["reason"] = "basic_urgency_order"
                active_evs.append(ev)
            else:
                m["reason"] = "target_soc_reached"
            metrics[ev.ev_id] = m

        ordered = sorted(
            active_evs,
            key=lambda ev: (
                -float(metrics[ev.ev_id]["urgency"]),
                ev.ev_id,
            ),
        )
        raw_allocs = _greedy_allocate(
            ordered,
            available_ev_power_kw,
            dt_hours,
            tick_input.charging_efficiency,
        )
        safe_allocs = active_hooks.safety_guard.enforce(
            raw_allocs,
            available_ev_power_kw,
            tick_input.evs,
            order=[ev.ev_id for ev in ordered],
        )

        return _finalize_tick_output(
            strategy_name=self.name,
            tick_input=tick_input,
            hooks=active_hooks,
            building_load_kw=building_load_kw,
            effective_limit_kw=effective_limit_kw,
            available_ev_power_kw=available_ev_power_kw,
            allocations=safe_allocs,
            metrics=metrics,
        )


@register_strategy("uncoordinated")
class UncoordinatedScheduler:
    """Uncoordinated baseline: every EV charges immediately at full charger rate."""

    name: str = "uncoordinated"
    description: str = (
        "Uncoordinated baseline where every plugged-in EV draws full charger power "
        "immediately without feeder load coordination."
    )

    def schedule(
        self, tick_input: TickInput, hooks: HookBundle | None = None
    ) -> TickOutput:
        active_hooks = hooks or HookBundle.default()
        building_load_kw = active_hooks.load_provider.get_building_load_kw(tick_input)
        effective_limit_kw, available_ev_power_kw = compute_available_ev_power_kw(
            tick_input.site_feeder_limit_kw,
            building_load_kw,
            tick_input.safety_margin_kw,
        )
        dt_hours = tick_input.dt_minutes / 60.0

        metrics: dict[str, dict[str, object]] = {}
        allocations: dict[str, float] = {}
        for ev in tick_input.evs:
            m = _compute_common_ev_metrics(ev, tick_input)
            m["tier"] = 0
            cap = compute_ev_power_cap_kw(
                max_power_kw=ev.max_power_kw,
                required_energy_kwh=ev.required_energy_kwh,
                dt_hours=dt_hours,
                charging_efficiency=tick_input.charging_efficiency,
            )
            allocations[ev.ev_id] = round(cap, 6)
            m["reason"] = (
                "uncoordinated_full_rate"
                if cap > 0.0
                else "target_soc_reached"
            )
            metrics[ev.ev_id] = m

        # Note: SafetyGuardHook is intentionally NOT enforced in the uncoordinated
        # baseline so simulations quantify real-world feeder overload breaches.
        return _finalize_tick_output(
            strategy_name=self.name,
            tick_input=tick_input,
            hooks=active_hooks,
            building_load_kw=building_load_kw,
            effective_limit_kw=effective_limit_kw,
            available_ev_power_kw=available_ev_power_kw,
            allocations=allocations,
            metrics=metrics,
        )

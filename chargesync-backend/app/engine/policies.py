"""Pure domain rules for energy, urgency, trust, fairness, and deadline enforcement."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.config import settings


def ensure_utc(dt: datetime) -> datetime:
    """Normalize naive datetimes to UTC and convert aware datetimes to UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def clamp(value: float, low: float, high: float) -> float:
    """Clamp value into the closed interval [low, high]."""
    return max(low, min(high, value))


def compute_required_energy_kwh(
    current_soc: float,
    target_soc: float,
    battery_capacity_kwh: float,
) -> float:
    """Compute remaining kWh needed to reach target SoC from current SoC."""
    if battery_capacity_kwh <= 0.0:
        return 0.0
    delta_soc = max(0.0, target_soc - current_soc)
    energy = (delta_soc / 100.0) * battery_capacity_kwh
    return 0.0 if energy <= settings.energy_epsilon_kwh else round(energy, 6)


def compute_remaining_time_hours(now: datetime, deadline_at: datetime) -> float:
    """Compute non-negative hours remaining until the declared deadline."""
    delta_seconds = (ensure_utc(deadline_at) - ensure_utc(now)).total_seconds()
    return max(0.0, delta_seconds / 3600.0)


def is_deadline_expired(
    now: datetime,
    deadline_at: datetime,
    required_energy_kwh: float,
) -> bool:
    """Return True if deadline has passed while EV still requires energy."""
    if required_energy_kwh <= settings.energy_epsilon_kwh:
        return False
    return ensure_utc(now) >= ensure_utc(deadline_at)


def compute_min_required_power_kw(
    required_energy_kwh: float,
    remaining_time_hours: float,
) -> float:
    """Average power (kW) required from now until deadline to fulfill energy demand."""
    if required_energy_kwh <= settings.energy_epsilon_kwh:
        return 0.0
    if remaining_time_hours <= 0.0:
        return float("inf")
    return required_energy_kwh / remaining_time_hours


def is_feasible(
    required_energy_kwh: float,
    remaining_time_hours: float,
    max_power_kw: float,
) -> bool:
    """Check whether required energy can physically be delivered before deadline."""
    if required_energy_kwh <= settings.energy_epsilon_kwh:
        return True
    if remaining_time_hours <= 0.0 or max_power_kw <= 0.0:
        return False
    max_deliverable = max_power_kw * remaining_time_hours
    return (max_deliverable + settings.energy_epsilon_kwh) >= required_energy_kwh


def compute_trust_score(
    reliable_departures: int,
    late_departures: int,
    unverified_departures: int,
) -> float:
    """Compute bounded user trust score in [trust_min_score, trust_max_score].

    Uses a Laplace/Bayesian prior so new users start at 0.80, reliable departures
    increase trust toward 1.0, late departures penalize trust strongly, and
    unverified departures apply a milder penalty.
    """
    reliable = max(0, reliable_departures)
    late = max(0, late_departures)
    unverified = max(0, unverified_departures)

    numerator = reliable + settings.trust_prior_reliable
    denominator = (
        reliable
        + settings.trust_late_penalty_weight * late
        + settings.trust_unverified_penalty_weight * unverified
        + settings.trust_prior_total
    )
    if denominator <= 0.0:
        return settings.trust_min_score
    raw = numerator / denominator
    return round(clamp(raw, settings.trust_min_score, settings.trust_max_score), 6)


def classify_departure_outcome(
    departed_at: datetime,
    deadline_at: datetime,
    verified: bool = True,
    grace_minutes: int | None = None,
) -> str:
    """Classify a session departure as 'reliable', 'late', or 'unverified'."""
    if not verified:
        return "unverified"
    grace = settings.departure_grace_minutes if grace_minutes is None else grace_minutes
    grace_cutoff = ensure_utc(deadline_at) + timedelta(minutes=max(0, grace))
    if ensure_utc(departed_at) <= grace_cutoff:
        return "reliable"
    return "late"


def compute_urgency(
    required_energy_kwh: float,
    remaining_time_hours: float,
    max_power_kw: float,
) -> float:
    """Compute dimensionless urgency ratio: min_required_power / max_power_kw.

    Returns 0.0 when no energy is needed, or urgency_infeasible_cap when
    energy is needed at/after deadline expiry.
    """
    if required_energy_kwh <= settings.energy_epsilon_kwh:
        return 0.0
    if remaining_time_hours <= 0.0 or max_power_kw <= 0.0:
        return settings.urgency_infeasible_cap
    min_req_kw = compute_min_required_power_kw(required_energy_kwh, remaining_time_hours)
    ratio = min_req_kw / max_power_kw
    return round(min(ratio, settings.urgency_infeasible_cap), 6)


def compute_fairness_bonus(waiting_intervals: int) -> float:
    """Compute anti-starvation fairness bonus from consecutive waited ticks."""
    capped_wait = min(max(0, waiting_intervals), settings.fairness_max_waiting_intervals)
    return round(capped_wait * settings.fairness_bonus_per_interval, 6)


def compute_priority_score(
    urgency: float,
    trust_score: float,
    waiting_intervals: int,
    deadline_expired: bool,
) -> float:
    """Compute composite priority score for the proposed scheduler.

    - Valid-deadline EVs: (urgency + fairness_bonus) * trust_score
    - Expired-deadline EVs: penalized by expired_priority_factor and placed in Tier 1
    """
    if urgency <= 0.0:
        return 0.0
    fairness_bonus = compute_fairness_bonus(waiting_intervals)
    bounded_trust = clamp(trust_score, settings.trust_min_score, settings.trust_max_score)
    score = (urgency + fairness_bonus) * bounded_trust
    if deadline_expired:
        score *= settings.expired_priority_factor
    return round(score, 6)


def compute_available_ev_power_kw(
    site_feeder_limit_kw: float,
    building_load_kw: float,
    safety_margin_kw: float = 0.0,
) -> tuple[float, float]:
    """Return (effective_feeder_limit_kw, available_ev_power_kw)."""
    effective_limit = max(0.0, site_feeder_limit_kw - max(0.0, safety_margin_kw))
    available = max(0.0, effective_limit - max(0.0, building_load_kw))
    return round(effective_limit, 6), round(available, 6)


def compute_ev_power_cap_kw(
    max_power_kw: float,
    required_energy_kwh: float,
    dt_hours: float,
    charging_efficiency: float = 1.0,
) -> float:
    """Maximum power (kW) an EV can usefully draw in the current interval."""
    if required_energy_kwh <= settings.energy_epsilon_kwh or dt_hours <= 0.0:
        return 0.0
    eff = max(charging_efficiency, 1e-6)
    energy_bound_kw = required_energy_kwh / (dt_hours * eff)
    return max(0.0, min(max_power_kw, energy_bound_kw))


def compute_energy_delivered_kwh(
    allocated_power_kw: float,
    dt_hours: float,
    required_energy_kwh: float,
    charging_efficiency: float = 1.0,
) -> float:
    """Energy added to battery (kWh) during this tick, capped by required energy."""
    if allocated_power_kw <= settings.power_epsilon_kw or dt_hours <= 0.0:
        return 0.0
    raw_kwh = allocated_power_kw * dt_hours * max(0.0, charging_efficiency)
    delivered = min(required_energy_kwh, raw_kwh)
    return round(max(0.0, delivered), 6)


def compute_new_soc(
    current_soc: float,
    delivered_kwh: float,
    battery_capacity_kwh: float,
    target_soc: float = 100.0,
) -> float:
    """Compute updated SoC (%) after delivering energy, bounded by target_soc and 100."""
    if battery_capacity_kwh <= 0.0 or delivered_kwh <= 0.0:
        return round(current_soc, 4)
    gain = (delivered_kwh / battery_capacity_kwh) * 100.0
    new_soc = min(100.0, max(current_soc, min(target_soc, current_soc + gain)))
    return round(new_soc, 4)


def update_waiting_intervals(
    prev_waiting_intervals: int,
    allocated_power_kw: float,
    remaining_energy_after_kwh: float,
) -> int:
    """Update anti-starvation wait counter after a scheduling tick."""
    if remaining_energy_after_kwh <= settings.energy_epsilon_kwh:
        return 0
    if allocated_power_kw < settings.min_meaningful_power_kw:
        return max(0, prev_waiting_intervals) + 1
    return 0

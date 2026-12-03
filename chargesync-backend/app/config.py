"""Centralized configuration and tunable policy constants for ChargeSync."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    """Application and scheduling policy constants."""

    # Runtime / Persistence
    env: str = os.getenv("CHARGESYNC_ENV", "development")
    database_url: str = os.getenv("CHARGESYNC_DATABASE_URL", "sqlite:///./chargesync.db")
    cors_origins: tuple[str, ...] = tuple(
        origin.strip()
        for origin in os.getenv(
            "CHARGESYNC_CORS_ORIGINS", "http://localhost:5173,http://localhost:3000"
        ).split(",")
        if origin.strip()
    )

    # Site Defaults
    site_name: str = os.getenv("CHARGESYNC_SITE_NAME", "Bhubaneswar IT Park Cluster A")
    feeder_limit_kw: float = float(os.getenv("CHARGESYNC_FEEDER_LIMIT_KW", "100.0"))
    safety_margin_kw: float = float(os.getenv("CHARGESYNC_SAFETY_MARGIN_KW", "0.0"))
    default_building_load_kw: float = float(
        os.getenv("CHARGESYNC_DEFAULT_BUILDING_LOAD_KW", "45.0")
    )
    tick_interval_minutes: int = int(os.getenv("CHARGESYNC_TICK_INTERVAL_MINUTES", "15"))
    default_strategy: str = os.getenv("CHARGESYNC_DEFAULT_STRATEGY", "proposed")

    # Energy & Charging Constants
    charging_efficiency: float = 1.0
    energy_epsilon_kwh: float = 1e-4
    power_epsilon_kw: float = 1e-4
    min_meaningful_power_kw: float = 0.5

    # Trust Score Constants (Bayesian / Laplace smoothed)
    trust_prior_reliable: float = 4.0
    trust_prior_total: float = 5.0
    trust_late_penalty_weight: float = 1.5
    trust_unverified_penalty_weight: float = 0.5
    trust_min_score: float = 0.20
    trust_max_score: float = 1.00
    departure_grace_minutes: int = 10

    # Urgency & Fairness Constants
    urgency_infeasible_cap: float = 2.0
    fairness_bonus_per_interval: float = 0.08
    fairness_max_waiting_intervals: int = 10
    expired_priority_factor: float = 0.05


settings = Settings()

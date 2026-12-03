"""Extension hook interfaces and default pass-through implementations.

Future integrations (ML load forecasters, ToD tariffs, 3-phase hardware safety
relays, and ESP32/OCPP charger actuators) plug in here without altering the core
scheduling engine.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from app.engine.models import EVSnapshot, TickInput


class LoadProvider(Protocol):
    """Provides site building load (kW) for a scheduling tick."""

    def get_building_load_kw(self, tick_input: TickInput) -> float: ...


class TariffHook(Protocol):
    """Provides tariff multiplier for the current tick."""

    def get_multiplier(self, tick_input: TickInput, total_ev_load_kw: float) -> float: ...


class SafetyGuardHook(Protocol):
    """Enforces electrical safety invariants over proposed EV allocations."""

    def enforce(
        self,
        allocations: dict[str, float],
        available_power_kw: float,
        evs: tuple[EVSnapshot, ...],
        order: list[str] | None = None,
    ) -> dict[str, float]: ...


class ChargerActuator(Protocol):
    """Dispatches final setpoints to physical or virtual EV chargers."""

    def dispatch(self, tick_input: TickInput, allocations: dict[str, float]) -> None: ...


class DefaultLoadProvider:
    """Default pass-through load provider returning the configured building load."""

    def get_building_load_kw(self, tick_input: TickInput) -> float:
        return max(0.0, tick_input.building_load_kw)


class DefaultTariffHook:
    """Default flat-rate tariff hook returning 1.0x multiplier."""

    def get_multiplier(self, tick_input: TickInput, total_ev_load_kw: float) -> float:
        return 1.0


class DefaultSafetyGuardHook:
    """Default safety guard enforcing per-EV caps and sum(allocated) <= available_power."""

    def enforce(
        self,
        allocations: dict[str, float],
        available_power_kw: float,
        evs: tuple[EVSnapshot, ...],
        order: list[str] | None = None,
    ) -> dict[str, float]:
        ev_map = {ev.ev_id: ev for ev in evs}
        sanitized: dict[str, float] = {}
        for ev in evs:
            raw = max(0.0, allocations.get(ev.ev_id, 0.0))
            sanitized[ev.ev_id] = round(min(raw, ev.max_power_kw), 6)

        budget = max(0.0, available_power_kw)
        total = sum(sanitized.values())
        if total <= budget + 1e-6:
            return sanitized

        # Trim excess starting from lowest-priority EVs (reverse of dispatch order)
        trim_order = list(reversed(order)) if order else sorted(sanitized.keys(), reverse=True)
        excess = total - budget
        for ev_id in trim_order:
            if excess <= 1e-9:
                break
            current = sanitized.get(ev_id, 0.0)
            if current <= 0.0:
                continue
            reduction = min(current, excess)
            sanitized[ev_id] = round(max(0.0, current - reduction), 6)
            excess -= reduction

        # Final guard against floating-point overshoot
        if sum(sanitized.values()) > budget + 1e-6 and sum(sanitized.values()) > 0.0:
            scale = budget / sum(sanitized.values())
            for ev_id in sanitized:
                ev_cap = ev_map[ev_id].max_power_kw
                sanitized[ev_id] = round(min(ev_cap, sanitized[ev_id] * scale), 6)
        return sanitized


class VirtualChargerActuator:
    """Default in-memory logger simulating charger setpoint dispatch."""

    def __init__(self) -> None:
        self.history: list[dict[str, object]] = []

    def dispatch(self, tick_input: TickInput, allocations: dict[str, float]) -> None:
        self.history.append(
            {
                "tick_time": tick_input.now.isoformat(),
                "allocations": dict(allocations),
            }
        )


@dataclass
class HookBundle:
    """Container bundling the four ChargeSync extension hooks."""

    load_provider: LoadProvider = field(default_factory=DefaultLoadProvider)
    tariff_hook: TariffHook = field(default_factory=DefaultTariffHook)
    safety_guard: SafetyGuardHook = field(default_factory=DefaultSafetyGuardHook)
    actuator: ChargerActuator = field(default_factory=VirtualChargerActuator)

    @classmethod
    def default(cls) -> HookBundle:
        return cls()

"""Pure Python domain models, policies, hooks, strategies, and simulator for ChargeSync.

This package contains ZERO FastAPI or SQLAlchemy imports.
"""

from app.engine.hooks import (
    ChargerActuator,
    DefaultLoadProvider,
    DefaultSafetyGuardHook,
    DefaultTariffHook,
    HookBundle,
    LoadProvider,
    SafetyGuardHook,
    TariffHook,
    VirtualChargerActuator,
)
from app.engine.models import EVResult, EVSnapshot, TickInput, TickOutput
from app.engine.simulator import (
    PRESET_SCENARIOS,
    SimulationComparisonResult,
    SimulationEVSpec,
    SimulationKPIs,
    SimulationScenario,
    StrategySimulationResult,
    compare_strategies,
    get_preset_scenario,
    list_preset_scenarios,
    run_simulation,
)
from app.engine.strategies import (
    STRATEGY_REGISTRY,
    SchedulingStrategy,
    get_strategy,
    list_strategies,
    register_strategy,
)

__all__ = [
    "ChargerActuator",
    "DefaultLoadProvider",
    "DefaultSafetyGuardHook",
    "DefaultTariffHook",
    "EVResult",
    "EVSnapshot",
    "HookBundle",
    "LoadProvider",
    "PRESET_SCENARIOS",
    "SafetyGuardHook",
    "STRATEGY_REGISTRY",
    "SchedulingStrategy",
    "SimulationComparisonResult",
    "SimulationEVSpec",
    "SimulationKPIs",
    "SimulationScenario",
    "StrategySimulationResult",
    "TariffHook",
    "TickInput",
    "TickOutput",
    "VirtualChargerActuator",
    "compare_strategies",
    "get_preset_scenario",
    "get_strategy",
    "list_preset_scenarios",
    "list_strategies",
    "register_strategy",
    "run_simulation",
]

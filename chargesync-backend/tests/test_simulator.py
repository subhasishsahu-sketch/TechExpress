"""Multi-interval simulation comparison and feeder safety invariant tests."""

from __future__ import annotations

import pytest

from app.engine import (
    HookBundle,
    compare_strategies,
    get_preset_scenario,
    list_preset_scenarios,
)


@pytest.mark.parametrize("preset_name", ["evening_peak", "trust_gaming", "tight_feeder"])
def test_coordinated_strategies_never_breach_feeder_limit(preset_name: str) -> None:
    scenario = get_preset_scenario(preset_name)
    comparison = compare_strategies(scenario)

    assert set(comparison.results.keys()) == {
        "proposed",
        "edf",
        "basic_urgency",
        "uncoordinated",
    }

    for name in ("proposed", "edf", "basic_urgency"):
        kpis = comparison.results[name].kpis
        assert kpis.feeder_breach_count == 0, f"{name} breached feeder in {preset_name}"
        assert kpis.max_overload_kw == pytest.approx(0.0)
        assert kpis.total_overload_kwh == pytest.approx(0.0)
        assert kpis.peak_site_load_kw <= scenario.site_feeder_limit_kw + 1e-6


def test_uncoordinated_breaches_feeder_while_proposed_stays_safe() -> None:
    scenario = get_preset_scenario("tight_feeder")
    comparison = compare_strategies(scenario)

    unc_kpis = comparison.results["uncoordinated"].kpis
    prop_kpis = comparison.results["proposed"].kpis

    assert unc_kpis.feeder_breach_count > 0
    assert unc_kpis.max_overload_kw > 0.0
    assert prop_kpis.feeder_breach_count == 0
    assert 0.0 <= prop_kpis.jain_fairness_index <= 1.0


def test_trust_gaming_protects_reliable_users() -> None:
    scenario = get_preset_scenario("trust_gaming")
    comparison = compare_strategies(scenario)

    prop_kpis = comparison.results["proposed"].kpis
    basic_kpis = comparison.results["basic_urgency"].kpis

    assert prop_kpis.feeder_breach_count == 0
    assert prop_kpis.trusted_deadline_satisfaction_rate >= basic_kpis.trusted_deadline_satisfaction_rate


def test_custom_hooks_plug_into_simulator() -> None:
    class PeakTariffHook:
        def get_multiplier(self, tick_input, total_ev_load_kw: float) -> float:
            return 1.5

    scenario = get_preset_scenario("tight_feeder")
    flat_res = compare_strategies(scenario, strategy_names=["proposed"])
    tod_res = compare_strategies(
        scenario,
        strategy_names=["proposed"],
        hooks=HookBundle(tariff_hook=PeakTariffHook()),
    )

    flat_cost = flat_res.results["proposed"].kpis.estimated_energy_cost
    tod_cost = tod_res.results["proposed"].kpis.estimated_energy_cost
    assert tod_cost == pytest.approx(flat_cost * 1.5, rel=1e-4)
    assert len(list_preset_scenarios()) == 3

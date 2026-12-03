"""Golden 4-EV textbook verification test and pure-engine isolation check."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.engine import EVSnapshot, TickInput, get_strategy


def _golden_tick_input() -> TickInput:
    now = datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc)
    # 4 EVs, 40 kW feeder limit, 20 kW building load => 20 kW available EV budget
    return TickInput(
        now=now,
        dt_minutes=15,
        site_feeder_limit_kw=40.0,
        building_load_kw=20.0,
        evs=(
            # EV-A: Urgent + High Trust (need 15 kWh in 2h => U=0.75, priority=0.675)
            EVSnapshot(
                ev_id="EV-A",
                user_id="DRV-A",
                charger_id="CH-01",
                battery_capacity_kwh=50.0,
                current_soc=50.0,
                target_soc=80.0,
                required_energy_kwh=15.0,
                max_power_kw=10.0,
                arrival_at=now - timedelta(hours=1),
                deadline_at=now + timedelta(hours=2),
                trust_score=0.90,
                waiting_intervals=0,
                deadline_expired=False,
            ),
            # EV-B: Same urgency as A, Low Trust gamer (U=0.75, priority=0.225)
            EVSnapshot(
                ev_id="EV-B",
                user_id="DRV-B",
                charger_id="CH-02",
                battery_capacity_kwh=50.0,
                current_soc=50.0,
                target_soc=80.0,
                required_energy_kwh=15.0,
                max_power_kw=10.0,
                arrival_at=now - timedelta(hours=1),
                deadline_at=now + timedelta(hours=2),
                trust_score=0.30,
                waiting_intervals=0,
                deadline_expired=False,
            ),
            # EV-C: Moderate urgency + 6 waited ticks + good trust (U=0.40, F=0.48, priority=0.748)
            EVSnapshot(
                ev_id="EV-C",
                user_id="DRV-C",
                charger_id="CH-03",
                battery_capacity_kwh=40.0,
                current_soc=60.0,
                target_soc=80.0,
                required_energy_kwh=8.0,
                max_power_kw=10.0,
                arrival_at=now - timedelta(hours=2),
                deadline_at=now + timedelta(hours=2),
                trust_score=0.85,
                waiting_intervals=6,
                deadline_expired=False,
            ),
            # EV-D: Expired deadline overstaying (Tier 1, penalized priority=0.080)
            EVSnapshot(
                ev_id="EV-D",
                user_id="DRV-D",
                charger_id="CH-04",
                battery_capacity_kwh=50.0,
                current_soc=60.0,
                target_soc=80.0,
                required_energy_kwh=10.0,
                max_power_kw=10.0,
                arrival_at=now - timedelta(hours=3),
                deadline_at=now,
                trust_score=0.80,
                waiting_intervals=0,
                deadline_expired=True,
            ),
        ),
    )


def test_engine_has_zero_fastapi_or_sqlalchemy_imports() -> None:
    engine_dir = Path(__file__).resolve().parent.parent / "app" / "engine"
    forbidden = {"fastapi", "sqlalchemy"}
    for py_file in engine_dir.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root not in forbidden, f"{py_file.name} imports {root}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0]
                assert root not in forbidden, f"{py_file.name} imports {root}"


def test_golden_4_ev_worked_example_proposed() -> None:
    tick_input = _golden_tick_input()
    out = get_strategy("proposed").schedule(tick_input)

    assert out.available_ev_power_kw == pytest.approx(20.0)
    assert out.total_ev_load_kw == pytest.approx(20.0)
    assert out.total_site_load_kw == pytest.approx(40.0)
    assert out.feeder_breach is False
    assert out.overload_kw == pytest.approx(0.0)

    by_id = {r.ev_id: r for r in out.ev_results}

    # Exact priority scores from spec
    assert by_id["EV-C"].urgency == pytest.approx(0.40)
    assert by_id["EV-C"].fairness_bonus == pytest.approx(0.48)
    assert by_id["EV-C"].priority_score == pytest.approx(0.748)

    assert by_id["EV-A"].urgency == pytest.approx(0.75)
    assert by_id["EV-A"].priority_score == pytest.approx(0.675)

    assert by_id["EV-B"].urgency == pytest.approx(0.75)
    assert by_id["EV-B"].priority_score == pytest.approx(0.225)

    assert by_id["EV-D"].deadline_expired is True
    assert by_id["EV-D"].tier == 1
    assert by_id["EV-D"].priority_score == pytest.approx(0.080)

    # EV-C (rank 1) and EV-A (rank 2) receive 10 kW each; EV-B and EV-D receive 0 kW
    assert by_id["EV-C"].allocated_power_kw == pytest.approx(10.0)
    assert by_id["EV-A"].allocated_power_kw == pytest.approx(10.0)
    assert by_id["EV-B"].allocated_power_kw == pytest.approx(0.0)
    assert by_id["EV-D"].allocated_power_kw == pytest.approx(0.0)

    # Energy and SoC math for 15-min tick (0.25 h): 10 kW * 0.25 h = 2.5 kWh
    assert by_id["EV-C"].delivered_energy_kwh == pytest.approx(2.5)
    assert by_id["EV-C"].new_soc == pytest.approx(66.25)  # 60 + (2.5/40)*100
    assert by_id["EV-C"].new_waiting_intervals == 0  # Reset after charging

    assert by_id["EV-A"].delivered_energy_kwh == pytest.approx(2.5)
    assert by_id["EV-A"].new_soc == pytest.approx(55.0)  # 50 + (2.5/50)*100

    # EV-B waited this tick => waiting_intervals increments from 0 to 1
    assert by_id["EV-B"].new_waiting_intervals == 1


def test_golden_4_ev_baselines_contrast() -> None:
    tick_input = _golden_tick_input()

    # Basic urgency ignores deadline expiry, trust, and fairness: EV-D (U=2.0) + EV-A (U=0.75)
    basic_out = get_strategy("basic_urgency").schedule(tick_input)
    basic_by_id = {r.ev_id: r for r in basic_out.ev_results}
    assert basic_out.feeder_breach is False
    assert basic_by_id["EV-D"].allocated_power_kw == pytest.approx(10.0)
    assert basic_by_id["EV-C"].allocated_power_kw == pytest.approx(0.0)

    # EDF picks earliest deadline: EV-D (deadline=now) then EV-A (tiebreak req=15, id=EV-A)
    edf_out = get_strategy("edf").schedule(tick_input)
    edf_by_id = {r.ev_id: r for r in edf_out.ev_results}
    assert edf_out.feeder_breach is False
    assert edf_by_id["EV-D"].allocated_power_kw == pytest.approx(10.0)
    assert edf_by_id["EV-A"].allocated_power_kw == pytest.approx(10.0)

    # Uncoordinated pulls 40 kW EV + 20 kW building = 60 kW => 20 kW overload!
    unc_out = get_strategy("uncoordinated").schedule(tick_input)
    assert unc_out.total_ev_load_kw == pytest.approx(40.0)
    assert unc_out.total_site_load_kw == pytest.approx(60.0)
    assert unc_out.feeder_breach is True
    assert unc_out.overload_kw == pytest.approx(20.0)

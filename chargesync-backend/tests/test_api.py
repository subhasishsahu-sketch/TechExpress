"""End-to-end FastAPI TestClient lifecycle tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base, get_db
from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    db_file = tmp_path / "test_api.db"
    engine = create_engine(
        f"sqlite:///{db_file}", connect_args={"check_same_thread": False}, future=True
    )
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(
        bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
    )

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app = create_app(init_database=False)
    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()
    engine.dispose()


def test_health_and_strategies(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert set(body["strategies"]) >= {"proposed", "edf", "basic_urgency", "uncoordinated"}

    strat_resp = client.get("/api/v1/strategies")
    assert strat_resp.status_code == 200
    assert len(strat_resp.json()) >= 4


def test_site_config_and_user_crud(client: TestClient) -> None:
    cfg = client.get("/api/v1/site/config")
    assert cfg.status_code == 200
    assert cfg.json()["active_strategy"] == "proposed"

    upd = client.put(
        "/api/v1/site/config",
        json={"feeder_limit_kw": 80.0, "default_building_load_kw": 30.0},
    )
    assert upd.status_code == 200
    assert upd.json()["feeder_limit_kw"] == pytest.approx(80.0)

    u1 = client.post(
        "/api/v1/users",
        json={"user_code": "DRV-101", "name": "Aarav", "vehicle_model": "Tata Nexon EV"},
    )
    assert u1.status_code == 201
    assert u1.json()["trust_score"] == pytest.approx(0.80)

    dup = client.post(
        "/api/v1/users",
        json={"user_code": "DRV-101", "name": "Duplicate"},
    )
    assert dup.status_code == 409


def test_full_session_tick_deadline_departure_and_dashboard_flow(client: TestClient) -> None:
    # Configure 50 kW feeder, 30 kW building load => 20 kW EV budget
    client.put(
        "/api/v1/site/config",
        json={"feeder_limit_kw": 50.0, "default_building_load_kw": 30.0},
    )

    arrival = datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc)
    deadline = arrival + timedelta(hours=2)

    s1 = client.post(
        "/api/v1/sessions",
        json={
            "user_code": "DRV-1",
            "charger_id": "CH-01",
            "battery_capacity_kwh": 40.0,
            "current_soc": 30.0,
            "target_soc": 80.0,
            "max_power_kw": 10.0,
            "arrival_at": arrival.isoformat(),
            "deadline_at": deadline.isoformat(),
        },
    )
    assert s1.status_code == 201
    sess_id = s1.json()["id"]
    assert s1.json()["required_energy_kwh"] == pytest.approx(20.0)

    # Occupied charger returns 409 Conflict
    occupied = client.post(
        "/api/v1/sessions",
        json={
            "user_code": "DRV-2",
            "charger_id": "CH-01",
            "battery_capacity_kwh": 40.0,
            "current_soc": 20.0,
            "target_soc": 80.0,
            "max_power_kw": 10.0,
            "arrival_at": arrival.isoformat(),
            "deadline_at": deadline.isoformat(),
        },
    )
    assert occupied.status_code == 409

    # Invalid SoC returns 422
    bad_soc = client.post(
        "/api/v1/sessions",
        json={
            "user_code": "DRV-2",
            "charger_id": "CH-02",
            "battery_capacity_kwh": 40.0,
            "current_soc": 80.0,
            "target_soc": 40.0,
            "max_power_kw": 10.0,
            "arrival_at": arrival.isoformat(),
            "deadline_at": deadline.isoformat(),
        },
    )
    assert bad_soc.status_code == 422

    # Run 1st tick (15 mins => 10 kW * 0.25h = 2.5 kWh delivered)
    tick1 = client.post(
        "/api/v1/schedule/tick",
        json={"now": (arrival + timedelta(minutes=15)).isoformat(), "dt_minutes": 15},
    )
    assert tick1.status_code == 200
    t1_body = tick1.json()
    assert t1_body["feeder_breach"] is False
    assert t1_body["total_ev_load_kw"] == pytest.approx(10.0)
    assert t1_body["ev_results"][0]["delivered_energy_kwh"] == pytest.approx(2.5)

    # Revise deadline forward by 1 hour
    rev = client.patch(
        f"/api/v1/sessions/{sess_id}/deadline",
        json={
            "new_deadline_at": (deadline + timedelta(hours=1)).isoformat(),
            "now": (arrival + timedelta(minutes=20)).isoformat(),
        },
    )
    assert rev.status_code == 200
    assert rev.json()["deadline_revisions"] == 1

    # Depart on time => reliable departure increments trust
    dep = client.post(
        f"/api/v1/sessions/{sess_id}/depart",
        json={"departed_at": (deadline + timedelta(minutes=30)).isoformat(), "verified": True},
    )
    assert dep.status_code == 200
    assert dep.json()["status"] == "departed"
    assert dep.json()["departure_outcome"] == "reliable"
    assert dep.json()["trust_score"] > 0.80

    # Dashboard & logs check
    dash = client.get("/api/v1/dashboard")
    assert dash.status_code == 200
    dash_body = dash.json()
    assert dash_body["departed_sessions_count"] == 1
    assert len(dash_body["recent_ticks"]) == 1


def test_simulation_endpoints(client: TestClient) -> None:
    presets = client.get("/api/v1/simulations/presets")
    assert presets.status_code == 200
    assert len(presets.json()) == 3

    sim_resp = client.post(
        "/api/v1/simulations/run",
        json={"preset_name": "evening_peak"},
    )
    assert sim_resp.status_code == 200
    body = sim_resp.json()
    assert body["scenario_name"] == "evening_peak"
    assert body["results"]["proposed"]["kpis"]["feeder_breach_count"] == 0
    assert len(body["results"]["proposed"]["intervals"]) == 16

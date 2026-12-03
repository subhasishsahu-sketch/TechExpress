"""Tests for deadline expiry, revised deadlines, and trust departure outcomes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import service
from app.db import Base
from app.engine.policies import (
    classify_departure_outcome,
    compute_trust_score,
    is_deadline_expired,
)
from app.schemas import ScheduleTickRequest, SessionCreate


@pytest.fixture()
def db_session(tmp_path):
    db_file = tmp_path / "test_trust.db"
    engine = create_engine(
        f"sqlite:///{db_file}", connect_args={"check_same_thread": False}, future=True
    )
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(
        bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
    )
    session = TestingSession()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def test_trust_score_formula_properties() -> None:
    new_user_trust = compute_trust_score(0, 0, 0)
    assert new_user_trust == pytest.approx(0.80)

    reliable_trust = compute_trust_score(5, 0, 0)
    assert reliable_trust > new_user_trust
    assert reliable_trust <= 1.0

    late_trust = compute_trust_score(0, 3, 0)
    unverified_trust = compute_trust_score(0, 3, 0)
    mild_unverified = compute_trust_score(0, 0, 3)
    assert late_trust < mild_unverified < new_user_trust
    assert unverified_trust == late_trust

    # Lower bound clamp check
    assert compute_trust_score(0, 100, 0) == pytest.approx(0.20)


def test_departure_classification() -> None:
    deadline = datetime(2026, 12, 3, 20, 0, tzinfo=timezone.utc)
    # Within 10-min grace window => reliable
    assert (
        classify_departure_outcome(
            deadline + timedelta(minutes=8), deadline, verified=True, grace_minutes=10
        )
        == "reliable"
    )
    # Past grace window => late
    assert (
        classify_departure_outcome(
            deadline + timedelta(minutes=15), deadline, verified=True, grace_minutes=10
        )
        == "late"
    )
    # Unverified unplug => unverified regardless of time
    assert (
        classify_departure_outcome(
            deadline - timedelta(minutes=5), deadline, verified=False, grace_minutes=10
        )
        == "unverified"
    )


def test_deadline_expiry_and_revision_lifecycle(db_session) -> None:
    arrival = datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc)
    deadline = datetime(2026, 12, 3, 19, 0, tzinfo=timezone.utc)

    assert is_deadline_expired(deadline, deadline, required_energy_kwh=5.0) is True
    assert is_deadline_expired(deadline, deadline, required_energy_kwh=0.0) is False

    sess = service.create_session(
        db_session,
        SessionCreate(
            user_code="DRV-EXP",
            charger_id="CH-01",
            battery_capacity_kwh=50.0,
            current_soc=20.0,
            target_soc=80.0,
            max_power_kw=7.4,
            arrival_at=arrival,
            deadline_at=deadline,
        ),
    )
    assert sess.deadline_expired is False

    # Run a tick at deadline => session still needs energy, so it becomes expired
    tick_res = service.run_schedule_tick(
        db_session,
        ScheduleTickRequest(strategy_name="proposed", now=deadline, dt_minutes=15),
    )
    assert tick_res.ev_results[0].deadline_expired is True

    updated = service.get_session(db_session, sess.id)
    assert updated.deadline_expired is True

    # Revising deadline past current time clears deadline_expired
    new_deadline = deadline + timedelta(hours=2)
    revised = service.revise_deadline(
        db_session, sess.id, new_deadline_at=new_deadline, now=deadline + timedelta(minutes=5)
    )
    assert revised.deadline_expired is False
    assert revised.deadline_revisions == 1
    assert revised.deadline_at == new_deadline


def test_reliable_late_and_unverified_departures_update_user_trust(db_session) -> None:
    arrival = datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc)
    deadline = datetime(2026, 12, 3, 20, 0, tzinfo=timezone.utc)

    # 1. Reliable departure raises trust above 0.80
    s1 = service.create_session(
        db_session,
        SessionCreate(
            user_code="DRV-TEST",
            charger_id="CH-01",
            battery_capacity_kwh=40.0,
            current_soc=40.0,
            target_soc=80.0,
            max_power_kw=7.4,
            arrival_at=arrival,
            deadline_at=deadline,
        ),
    )
    d1 = service.depart_session(
        db_session, s1.id, departed_at=deadline + timedelta(minutes=5), verified=True
    )
    assert d1.departure_outcome == "reliable"
    u = service.get_user_by_code(db_session, "DRV-TEST")
    assert u.reliable_departures == 1
    assert u.trust_score > 0.80

    # 2. Late departure lowers trust
    prev_trust = u.trust_score
    s2 = service.create_session(
        db_session,
        SessionCreate(
            user_code="DRV-TEST",
            charger_id="CH-01",
            battery_capacity_kwh=40.0,
            current_soc=40.0,
            target_soc=80.0,
            max_power_kw=7.4,
            arrival_at=arrival + timedelta(days=1),
            deadline_at=deadline + timedelta(days=1),
        ),
    )
    d2 = service.depart_session(
        db_session,
        s2.id,
        departed_at=deadline + timedelta(days=1, minutes=45),
        verified=True,
    )
    assert d2.departure_outcome == "late"
    u = service.get_user_by_code(db_session, "DRV-TEST")
    assert u.late_departures == 1
    assert u.trust_score < prev_trust

    # 3. Unverified departure increments unverified counter and adjusts trust
    prev_trust_2 = u.trust_score
    s3 = service.create_session(
        db_session,
        SessionCreate(
            user_code="DRV-TEST",
            charger_id="CH-01",
            battery_capacity_kwh=40.0,
            current_soc=40.0,
            target_soc=80.0,
            max_power_kw=7.4,
            arrival_at=arrival + timedelta(days=2),
            deadline_at=deadline + timedelta(days=2),
        ),
    )
    d3 = service.depart_session(
        db_session,
        s3.id,
        departed_at=deadline + timedelta(days=2),
        verified=False,
    )
    assert d3.departure_outcome == "unverified"
    u = service.get_user_by_code(db_session, "DRV-TEST")
    assert u.unverified_departures == 1
    assert u.trust_score < prev_trust_2

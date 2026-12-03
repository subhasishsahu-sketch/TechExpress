"""SQLite database engine, session dependency, and 4 SQLAlchemy ORM models."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Generator

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker

from app.config import settings


def utc_now() -> datetime:
    """Return current timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def _create_sqlite_engine(database_url: str):
    connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
    return create_engine(database_url, connect_args=connect_args, future=True)


engine = _create_sqlite_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    """Declarative base for ChargeSync ORM models."""


class UserProfile(Base):
    """EV driver profile storing historical departure reliability and trust score."""

    __tablename__ = "user_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_code: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    vehicle_model: Mapped[str | None] = mapped_column(String(120), nullable=True)

    reliable_departures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    late_departures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    unverified_departures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    trust_score: Mapped[float] = mapped_column(Float, default=0.80, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    sessions: Mapped[list[ChargingSession]] = relationship(
        "ChargingSession", back_populates="user", cascade="all, delete-orphan"
    )


class ChargingSession(Base):
    """Active or historical EV charging session."""

    __tablename__ = "charging_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user_profiles.id"), index=True, nullable=False)
    charger_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)

    battery_capacity_kwh: Mapped[float] = mapped_column(Float, nullable=False)
    current_soc: Mapped[float] = mapped_column(Float, nullable=False)
    target_soc: Mapped[float] = mapped_column(Float, nullable=False)
    required_energy_kwh: Mapped[float] = mapped_column(Float, nullable=False)
    delivered_energy_kwh: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    max_power_kw: Mapped[float] = mapped_column(Float, nullable=False)
    allocated_power_kw: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)

    arrival_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    departed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    deadline_expired: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    deadline_revisions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    waiting_intervals: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    status: Mapped[str] = mapped_column(String(32), default="active", index=True, nullable=False)
    departure_outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    user: Mapped[UserProfile] = relationship("UserProfile", back_populates="sessions")


class ScheduleTickLog(Base):
    """Persisted telemetry and allocation record for each executed scheduling tick."""

    __tablename__ = "schedule_tick_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tick_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
    strategy_name: Mapped[str] = mapped_column(String(64), index=True, nullable=False)

    site_feeder_limit_kw: Mapped[float] = mapped_column(Float, nullable=False)
    building_load_kw: Mapped[float] = mapped_column(Float, nullable=False)
    available_ev_power_kw: Mapped[float] = mapped_column(Float, nullable=False)
    total_ev_load_kw: Mapped[float] = mapped_column(Float, nullable=False)
    total_site_load_kw: Mapped[float] = mapped_column(Float, nullable=False)

    feeder_breach: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    active_ev_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    charging_ev_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tariff_multiplier: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    allocations_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class SiteConfig(Base):
    """Persisted site electrical and scheduler configuration."""

    __tablename__ = "site_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    site_name: Mapped[str] = mapped_column(String(120), nullable=False)
    feeder_limit_kw: Mapped[float] = mapped_column(Float, nullable=False)
    safety_margin_kw: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    default_building_load_kw: Mapped[float] = mapped_column(Float, nullable=False)
    tick_interval_minutes: Mapped[int] = mapped_column(Integer, default=15, nullable=False)
    active_strategy: Mapped[str] = mapped_column(String(64), default="proposed", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )


def init_db(target_engine=None) -> None:
    """Create all database tables if they do not exist."""
    Base.metadata.create_all(bind=target_engine or engine)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped SQLAlchemy session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

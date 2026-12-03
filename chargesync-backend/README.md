# ChargeSync Backend MVP (`TX-ELE-03`)

**ChargeSync** is a Smart EV Charging Load Coordination System designed for residential apartment complexes and IT park campuses (such as Bhubaneswar urban clusters). It prevents transformer and feeder overloads during the 6:00 PM – 10:00 PM evening peak by dynamically scheduling EV charging power within real-time site electrical headroom (`building_load + ev_load <= feeder_limit`).

The core scheduling algorithm is **Trust-Aware, Fairness-Based Urgency Scheduling with Deadline Enforcement** (`proposed`), benchmarked against three baselines: **EDF** (`edf`), **Basic Urgency** (`basic_urgency`), and **Uncoordinated** (`uncoordinated`).

---

## Architecture (3-Layer Separation)

1. **Pure Domain & Scheduling Engine (`app/engine/`):**
   - Zero FastAPI or SQLAlchemy imports — pure Python + `@dataclass` models.
   - `models.py`: Immutable `EVSnapshot`, `TickInput`, `EVResult`, `TickOutput`.
   - `policies.py`: Pure rules for energy math, urgency, Bayesian trust scoring, anti-starvation fairness, deadline expiry, and feasibility.
   - `hooks.py`: 4 extension interfaces (`LoadProvider`, `TariffHook`, `SafetyGuardHook`, `ChargerActuator`) with default pass-through implementations.
   - `strategies.py`: `SchedulingStrategy` protocol + `STRATEGY_REGISTRY` populated via `@register_strategy("name")`.
   - `simulator.py`: Multi-interval comparison runner, 3 preset scenarios (`evening_peak`, `trust_gaming`, `tight_feeder`), and KPI calculator.
2. **State & Lifecycle Layer (`app/db.py` + `app/service.py`):**
   - SQLite + SQLAlchemy 2.0 ORM (`UserProfile`, `ChargingSession`, `ScheduleTickLog`, `SiteConfig`).
   - Session CRUD, strict lifecycle validation, deadline revision & expiry handling, trust updates on departure, tick runner, and dashboard aggregation.
3. **Thin HTTP Layer (`app/routes.py` + `app/main.py`):**
   - Pydantic v2 schemas (`app/schemas.py`), `/api/v1` APIRouter, CORS enabled for `localhost:5173` (Vite) and `localhost:3000`. Zero scheduling math in routes.

---

## Quick Setup & Run

```bash
cd chargesync-backend
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt

# Start API server
uvicorn app.main:app --reload --port 8000

# Run test suite
pytest -v
```

Interactive OpenAPI docs are available at `http://localhost:8000/docs` and health check at `GET /health`.

---

## Key REST Endpoints (`/api/v1`)

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Service health & registered strategies |
| `GET` | `/api/v1/strategies` | List available scheduling strategies |
| `GET` / `PUT` | `/api/v1/site/config` | Read or update feeder limit, building load, active strategy |
| `GET` / `POST` | `/api/v1/users` | List or register driver trust profiles |
| `GET` | `/api/v1/users/{user_code}` | Inspect driver trust score & departure counters |
| `GET` / `POST` | `/api/v1/sessions` | List or create (plug-in) EV charging sessions |
| `PATCH` | `/api/v1/sessions/{id}/deadline` | Revise departure deadline (clears expiry flag) |
| `POST` | `/api/v1/sessions/{id}/depart` | Record verified/unverified departure & update trust |
| `POST` | `/api/v1/schedule/tick` | Execute one scheduling tick and persist allocations |
| `GET` | `/api/v1/schedule/logs` | Fetch recent tick telemetry logs |
| `GET` | `/api/v1/dashboard` | Aggregated site state for React + Vite dashboard |
| `GET` | `/api/v1/simulations/presets` | List built-in benchmark scenarios |
| `POST` | `/api/v1/simulations/run` | Compare strategies across preset or custom scenarios |

---

## Adding a New Scheduling Strategy

Add a class in `app/engine/strategies.py` (or import it at startup) decorated with `@register_strategy("my_strategy")`:

```python
from app.engine.hooks import HookBundle
from app.engine.models import TickInput, TickOutput
from app.engine.strategies import register_strategy

@register_strategy("my_strategy")
class MyCustomStrategy:
    description = "Custom research scheduler."

    def schedule(
        self, tick_input: TickInput, hooks: HookBundle | None = None
    ) -> TickOutput:
        ...
```

Once registered, `"my_strategy"` is automatically available in `GET /api/v1/strategies`, `POST /api/v1/schedule/tick`, and `POST /api/v1/simulations/run`.

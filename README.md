# LedgerMind AI

> **An Autonomous Financial Agent that watches your spending while you live your life.**

Built for **Agentware 2026** around **Google Antigravity SDK** primitives, LedgerMind AI is an event-driven financial watchdog—not a passive budget tracker or reactive chatbot. When a transaction arrives, the agent wakes autonomously, interprets the merchant safely, computes deterministic budget/trend/forecast metrics, verifies its numbers, generates an explainable recommendation, writes an immutable SHA-256 audit trace, and notifies the user only when action is warranted.

---

## Key Capabilities

- **Zero-Touch Autonomous Loop:** Triggered automatically on `TransactionReceived` (`POST /api/v1/transactions` or demo stream).
- **Proactive Risk & Drift Insights:**
  - Mid-cycle pacing (*"82% of Food budget spent with 12 days remaining"*)
  - Month-over-month category drift (*"Transportation up +43% compared to last month"*)
  - Dormant subscription detection (*"No recorded activity for 95 days"*)
  - Statistical behavioral outlier detection (*> 2.5 std dev / median multiplier*)
  - End-of-month trajectory forecasting (*"Likely to exceed budget by ~15%"*)
- **Neuro-Symbolic Accuracy:** Deterministic Python/SQL tools perform 100% of financial math (`amount_cents` / `Decimal`); a Verification Gate cross-checks recommendation numbers before persistence.
- **Safety by Architecture:** 4-tier Policy Engine, 6 Lifecycle Hooks, `< 1s` Emergency Kill Switch, prompt-injection fencing, and zero money-transfer/payment/deletion tools.
- **Glass-Box Observability:** Live SSE `Agent Monitor` (11-state stepper, active tool, tokens, duration, success rate, risk gauge) and append-only `Audit Trail` + `traces/{run_id}.json`.
- **Provider-Agnostic LLM Adapter:** Gemini primary (`LLM_PROVIDER=gemini`), swappable to `openai`, `anthropic`, or deterministic offline `mock`.

---

## Quickstart (Local Evaluation)

### 1. Setup Virtual Environment & Dependencies
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

### 2. Configure Environment
```powershell
Copy-Item .env.example .env
# Optional: set LLM_PROVIDER=gemini and GEMINI_API_KEY=... in .env
# Default LLM_PROVIDER=mock runs deterministically offline with zero API keys!
```

### 3. Launch LedgerMind AI
```powershell
uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```
Open **http://127.0.0.1:8000** in your browser. Use **Demo Scenarios ▾** in the header to replay all 5 Agentware 2026 scenarios or test the **⛔ Kill Switch**.

### 4. Run Automated Tests
```powershell
pytest
```

---

## Project Structure

- `app/agents/` — Antigravity runtime, session/memory adapter, and swappable LLM provider factory
- `app/tools/` — 11 independent typed tools (`Transaction Reader` $\rightarrow$ `Dashboard Updater`)
- `app/policies/` — 4-tier Policy Engine (`SAFE`, `SENSITIVE`, `APPROVAL_REQUIRED`, `BLOCKED`) + injection/secret guards
- `app/hooks/` — 6 deterministic Lifecycle Hooks (`Before/After Tool`, `Retry`, `Failure`, `Completion`, `Cancellation`)
- `app/workflows/` — Formal 11-state machine & autonomous transaction pipeline
- `app/services/` — `LedgerMindCoordinator` (event queue, Kill Switch, startup recovery) & `DemoScenarioService`
- `app/repositories/` — Dialect-neutral SQLAlchemy 2.0 repositories (append-only `AuditRepository` & `TransactionRepository`)
- `app/models/` & `app/schemas/` — 10 normalized ORM tables & Pydantic v2 DTOs
- `app/database/` — Async SQLite WAL engine + Alembic migrations (`PostgreSQL`-ready)
- `app/monitoring/` — Real-time `MonitorCollector` & bounded SSE broadcaster
- `app/api/` & `app/frontend/` — FastAPI v1 REST/SSE API & minimalist 8-page dashboard
- `tests/`, `traces/`, `docs/` — Deterministic test suites, SHA-256 run trace JSONs, and architecture deliverables

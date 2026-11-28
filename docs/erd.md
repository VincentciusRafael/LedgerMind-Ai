# Entity-Relationship Diagram & Database Specification

LedgerMind AI uses 10 normalized relational tables in SQLite (WAL mode, `foreign_keys=ON`, `amount_cents` `BIGINT` minor units) designed for drop-in PostgreSQL migration via Alembic.

```mermaid
erDiagram
    users ||--o{ categories : owns
    users ||--o{ budgets : configures
    users ||--o{ transactions : records
    users ||--o{ agent_runs : triggers
    categories ||--o{ budgets : constrains
    categories ||--o{ transactions : classifies
    transactions ||--o{ agent_runs : initiates
    agent_runs ||--o{ analysis_results : produces
    agent_runs ||--o{ recommendations : generates
    agent_runs ||--o{ audit_logs : records
    agent_runs ||--o{ system_events : emits
    analysis_results ||--o{ recommendations : justifies
    recommendations ||--o{ notifications : dispatches
```

## Migration Strategy
1. Run `alembic revision --autogenerate -m "..."` (configured with `render_as_batch=True` for SQLite compatibility).
2. Switch `DATABASE_URL` to `postgresql+asyncpg://...` and run `alembic upgrade head` for PostgreSQL cutover (`Uuid` $\rightarrow$ `UUID`, `JSONVariant` $\rightarrow$ `JSONB`).

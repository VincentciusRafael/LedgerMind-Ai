# Architecture & Workflow Diagrams — LedgerMind AI

## System Architecture

```mermaid
flowchart TB
    UI["Lightweight 8-Page Dashboard (app/frontend)"] --> API["FastAPI REST + SSE (app/api)"]
    API --> SVC["Services: Coordinator & Demo Scenarios (app/services)"]
    SVC --> AG["Antigravity Runtime + Sessions + Memory (app/agents)"]
    AG --> HOOKS["6 Lifecycle Hooks (app/hooks)"]
    HOOKS --> POL["4-Tier Policy Engine (app/policies)"]
    HOOKS --> TOOLS["11 Typed Tools (app/tools)"]
    HOOKS --> MON["Live Monitor & SSE Broadcaster (app/monitoring)"]
    TOOLS --> REPO["SQLAlchemy 2.0 Repositories (app/repositories)"]
    REPO --> DB[("SQLite WAL / PostgreSQL-Ready (app/database)")]
    TOOLS --> TRACES[("SHA-256 Run Traces (traces/*.json)")]
```

## Autonomous State Machine

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Triggered : TransactionReceived
    Triggered --> Observing
    Observing --> Reasoning
    Reasoning --> ToolSelection
    ToolSelection --> ToolExecution : Policy ALLOWED
    ToolSelection --> Reasoning : Policy DENIED (Audited)
    ToolExecution --> Verification
    Verification --> Reasoning : Next Tool / Retry
    Verification --> Recommendation
    Recommendation --> Reporting
    Reporting --> Completed
    Completed --> Archived
    Triggered --> Cancelled : Kill Switch
    Observing --> Cancelled : Kill Switch
    Reasoning --> Cancelled : Kill Switch
    ToolSelection --> Cancelled : Kill Switch
    ToolExecution --> Cancelled : Kill Switch
    Verification --> Cancelled : Kill Switch
    Recommendation --> Cancelled : Kill Switch
    Reporting --> Cancelled : Kill Switch
    Observing --> Failed : Fatal Error
    ToolExecution --> Failed : Max Retries Exceeded
```

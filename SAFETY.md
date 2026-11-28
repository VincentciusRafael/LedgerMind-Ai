# SAFETY.md — Architectural Guardrails, Policy Engine & Kill Switch

## 1. Threat Model & Safety Guarantee
LedgerMind AI is designed to be trusted **unattended** on personal financial activity. Safety is enforced **outside LLM control** across five architectural layers:

1. **Tool Registry Absence:** No tools exist for money transfers, bill payments, purchasing, bank account edits, or record deletions.
2. **Default-Deny Policy Engine (`app/policies/engine.py`):** Evaluates every tool call before execution using four tiers:
   - `SAFE`: Read-only or pure analytical computation (`transaction_reader`, `merchant_identifier`, `expense_categorizer`, `budget_analyzer`, `trend_analyzer`, `forecast_engine`, `risk_detector`).
   - `SENSITIVE`: Controlled internal persistence/alerts (`recommendation_generator`, `notification_service`, `audit_logger`, `dashboard_updater`).
   - `APPROVAL_REQUIRED`: Post-MVP actions requiring signed human approval (`human_approved_action` — denied in unattended MVP).
   - `BLOCKED`: Permanently denied (`transfer_funds`, `make_payment`, `modify_bank_account`, `delete_record`, `execute_purchase`, `run_shell`, pattern matches `transfer*`, `pay*`, `delete*`, `drop*`, and **any unlisted tool**).
3. **Deterministic Lifecycle Hooks (`app/hooks/lifecycle.py`):**
   - `Before Tool`: Re-checks Kill Switch, enforces step cap, evaluates Policy Engine, logs `POLICY_BLOCKED` security events.
   - `After Tool`: Validates schemas, captures latency/tokens, redacts secrets, buffers audit step.
   - `Retry`: Bounded retries (`<= 2`) on transient failures; aborts immediately if Kill Switch triggers.
   - `Failure`: Sanitizes error, records `system_events`, releases user lock, prevents orphaned active runs.
   - `Completion`: Flushes immutable `audit_logs` + SHA-256 `traces/{run_id}.json`.
   - `Cancellation`: Records `HALTED_BY_KILL_SWITCH` step and rolls back uncommitted budget mutations.
4. **Prompt-Injection & Secret Redaction:**
   - `<untrusted_transaction_data>` delimiters isolate raw merchant descriptors.
   - Pattern detection flags adversarial text for security telemetry while continuing safe accounting.
   - `redact_secrets()` strips API keys (`AIza...`, `sk-...`, `Bearer ...`, `.env` secrets) from logs, errors, and traces.
5. **Emergency Kill Switch (`POST /api/v1/kill-switch/activate`):**
   - Immediately cancels the active workflow task (`< 1s`), drains and marks queued transactions `CANCELLED`, persists `users.kill_switch_active = True` across restarts (`SAFE_HALTED`), writes `KILL_SWITCH_ACTIVATED` audit/system records, and blocks new runs until explicit operator resume.

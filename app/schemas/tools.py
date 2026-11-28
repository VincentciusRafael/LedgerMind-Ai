"""Strict Pydantic v2 input/output contracts for all 11 LedgerMind tools."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.common import RiskLevel, Severity


class TransactionContextDTO(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    external_tx_id: str
    amount_cents: int
    currency: str
    merchant_raw: str
    merchant_canonical: str | None = None
    category_id: uuid.UUID | None = None
    is_recurring: bool = False
    occurred_at: datetime
    last_engagement_at: datetime | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class CycleBounds(BaseModel):
    cycle_start: date
    cycle_end: date
    total_days: int
    days_elapsed: int
    days_remaining: int


class CategoryOption(BaseModel):
    id: uuid.UUID
    name: str
    slug: str


class MerchantPrior(BaseModel):
    merchant_raw_pattern: str
    canonical_merchant: str
    category_id: uuid.UUID | None = None
    is_multi_category: bool = False


# --- Tool 1: Transaction Reader ---
class TransactionReaderInput(BaseModel):
    user_id: uuid.UUID
    transaction_id: uuid.UUID
    include_recent_count: int = Field(default=10, ge=1, le=50)


class TransactionReaderOutput(BaseModel):
    transaction: TransactionContextDTO
    sensitivity_profile: str
    currency: str
    cycle_bounds: CycleBounds
    available_categories: list[CategoryOption]
    recent_transactions: list[TransactionContextDTO]


# --- Tool 2: Merchant Identifier ---
class MerchantIdentifierInput(BaseModel):
    merchant_raw: str
    amount_cents: int
    occurred_at: datetime
    known_merchant_priors: list[MerchantPrior] = Field(default_factory=list)


class MerchantIdentifierOutput(BaseModel):
    canonical_merchant: str
    merchant_type: str
    is_recurring_candidate: bool
    is_multi_category: bool = False
    confidence: float = Field(ge=0.0, le=1.0)
    resolution_source: Literal["MEMORY_EXACT", "RULE_PATTERN", "LLM_INFERRED", "FALLBACK_SANITIZED"]
    injection_flagged: bool = False


# --- Tool 3: Expense Categorizer ---
class ExpenseCategorizerInput(BaseModel):
    canonical_merchant: str
    merchant_raw: str
    amount_cents: int
    available_categories: list[CategoryOption]
    prior_category_hint: uuid.UUID | None = None
    is_multi_category: bool = False


class ExpenseCategorizerOutput(BaseModel):
    category_id: uuid.UUID
    category_name: str
    category_slug: str
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str
    needs_review: bool


# --- Tool 4: Budget Analyzer ---
class BudgetAnalyzerInput(BaseModel):
    user_id: uuid.UUID
    category_id: uuid.UUID
    cycle_start: date
    cycle_end: date
    as_of_date: date
    pending_tx_amount_cents: int = 0
    pending_tx_included_in_db: bool = True


class BudgetAnalyzerOutput(BaseModel):
    budget_id: uuid.UUID | None = None
    has_budget: bool
    budget_limit_cents: int
    spent_cents: int
    remaining_cents: int
    pct_consumed: Decimal
    pct_cycle_elapsed: Decimal
    days_elapsed: int
    days_remaining: int
    total_cycle_days: int
    pace_ratio: Decimal


# --- Tool 5: Trend Analyzer ---
class TrendAnalyzerInput(BaseModel):
    user_id: uuid.UUID
    category_id: uuid.UUID
    as_of_date: date
    cycle_start: date
    lookback_months: int = Field(default=3, ge=1, le=12)


class TrendAnalyzerOutput(BaseModel):
    current_period_cents: int
    prior_month_same_day_cents: int
    prior_month_full_cents: int
    rolling_3m_avg_cents: int
    mom_delta_pct: Decimal | None = None
    baseline_status: Literal["VALID", "NO_PRIOR_BASELINE", "INSUFFICIENT_HISTORY"]


# --- Tool 6: Forecast Engine ---
class ForecastEngineInput(BaseModel):
    spent_cents: int
    budget_limit_cents: int | None
    days_elapsed: int
    total_cycle_days: int
    rolling_3m_avg_cents: int | None = None


class ForecastEngineOutput(BaseModel):
    projected_total_cents: int
    projected_delta_cents: int | None = None
    projected_overrun_pct: Decimal | None = None
    forecast_confidence: float = Field(ge=0.0, le=1.0)
    forecast_method: Literal["WEIGHTED_RUN_RATE", "LINEAR_RUN_RATE"]


# --- Tool 7: Risk Detector ---
class RiskSignal(BaseModel):
    signal_code: Literal[
        "BUDGET_BURN_PACE",
        "PROJECTED_OVERRUN",
        "CATEGORY_DRIFT_MOM",
        "BEHAVIORAL_OUTLIER",
        "DORMANT_SUBSCRIPTION",
        "LOW_CONFIDENCE_REVIEW",
    ]
    severity: Severity
    metric_summary: str
    evidence: dict[str, Any] = Field(default_factory=dict)


class RiskDetectorInput(BaseModel):
    transaction: TransactionContextDTO
    canonical_merchant: str
    category_name: str
    budget_analysis: BudgetAnalyzerOutput
    trend_analysis: TrendAnalyzerOutput
    forecast: ForecastEngineOutput
    category_tx_amounts_cents: list[int] = Field(default_factory=list)
    seen_merchant_before: bool = True
    sensitivity_profile: str = "BALANCED"


class RiskDetectorOutput(BaseModel):
    risk_level: RiskLevel
    risk_score: float = Field(ge=0.0, le=100.0)
    triggered_signals: list[RiskSignal] = Field(default_factory=list)
    should_recommend: bool


# --- Tool 8: Recommendation Generator ---
class RecommendationGeneratorInput(BaseModel):
    run_id: uuid.UUID
    transaction: TransactionContextDTO
    canonical_merchant: str
    category_name: str
    budget_analysis: BudgetAnalyzerOutput
    trend_analysis: TrendAnalyzerOutput
    forecast: ForecastEngineOutput
    risk_assessment: RiskDetectorOutput


class RecommendationPayload(BaseModel):
    title: str
    summary_message: str
    reasoning_why: str
    suggested_action: str
    confidence_score: float = Field(ge=0.0, le=1.0)
    severity: Severity
    evidence_json: dict[str, Any] = Field(default_factory=dict)
    verification_passed: bool = True
    used_deterministic_fallback: bool = False


# --- Tool 9: Notification Service ---
class NotificationServiceInput(BaseModel):
    user_id: uuid.UUID
    recommendation_id: uuid.UUID
    risk_level: RiskLevel
    signal_codes: list[str]
    title: str
    message: str
    occurred_at: datetime
    bypass_quiet_hours: bool = False


class NotificationServiceOutput(BaseModel):
    notification_id: uuid.UUID | None = None
    delivery_status: Literal[
        "DELIVERED",
        "SUPPRESSED_COOLDOWN",
        "DEFERRED_QUIET_HOURS",
        "SKIPPED_LOW_RISK",
        "FAILED",
    ]
    suppression_reason: str | None = None


# --- Tool 10: Audit Logger ---
class AuditStepRecord(BaseModel):
    step_index: int
    timestamp: datetime
    trigger_event: str
    workflow_state: str
    reasoning_summary: str
    selected_tool: str
    policy_tier: str
    policy_decision: str
    tool_input_json: dict[str, Any] = Field(default_factory=dict)
    tool_output_json: dict[str, Any] = Field(default_factory=dict)
    execution_time_ms: int = 0
    decision: str
    confidence_score: float | None = None
    final_recommendation_id: uuid.UUID | None = None
    status: str


class AuditLoggerInput(BaseModel):
    run_id: uuid.UUID
    agent_id: str
    trigger_event: str
    step_records: list[AuditStepRecord]
    final_recommendation_id: uuid.UUID | None = None
    run_status: str
    trace_payload: dict[str, Any] = Field(default_factory=dict)


class AuditLoggerOutput(BaseModel):
    audit_entry_ids: list[uuid.UUID]
    trace_file_path: str | None = None
    committed: bool


# --- Tool 11: Dashboard Updater ---
class DashboardUpdaterInput(BaseModel):
    user_id: uuid.UUID
    run_id: uuid.UUID
    overall_risk_level: RiskLevel
    budget_analysis: BudgetAnalyzerOutput | None = None
    latest_recommendation_title: str | None = None


class DashboardUpdaterOutput(BaseModel):
    updated_at: datetime
    sse_clients_notified: int

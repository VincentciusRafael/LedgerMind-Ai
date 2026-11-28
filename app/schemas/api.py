"""Pydantic v2 REST API and SSE request/response DTOs."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.common import ProcessingStatus, RiskLevel, Severity


# --- Transactions ---
class TransactionCreateRequest(BaseModel):
    external_tx_id: str = Field(min_length=1, max_length=128)
    amount_cents: int = Field(gt=0)
    currency: str = Field(default="USD", min_length=3, max_length=3)
    merchant_raw: str = Field(min_length=1, max_length=255)
    occurred_at: datetime
    is_recurring: bool = False
    last_engagement_at: datetime | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class TransactionIngestResponse(BaseModel):
    tx_id: uuid.UUID
    external_tx_id: str
    processing_status: ProcessingStatus
    run_queued: bool
    idempotent_replay: bool = False
    halted: bool = False


class TransactionOut(BaseModel):
    id: uuid.UUID
    external_tx_id: str
    amount_cents: int
    amount_display: str
    currency: str
    merchant_raw: str
    merchant_canonical: str | None = None
    category_id: uuid.UUID | None = None
    category_name: str | None = None
    categorization_confidence: float | None = None
    is_recurring: bool
    needs_review: bool
    processing_status: ProcessingStatus
    occurred_at: datetime
    last_engagement_at: datetime | None = None
    linked_run_id: uuid.UUID | None = None
    risk_level: RiskLevel | None = None


class CategoryOverrideRequest(BaseModel):
    category_id: uuid.UUID
    remember_merchant_mapping: bool = True


# --- Budgets & Categories ---
class CategoryOut(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    is_system_default: bool


class BudgetUpsertRequest(BaseModel):
    limit_cents: int = Field(gt=0)
    cycle_start: date | None = None
    cycle_end: date | None = None


class BudgetOut(BaseModel):
    id: uuid.UUID
    category_id: uuid.UUID
    category_name: str
    category_slug: str
    period_type: str
    cycle_start: date
    cycle_end: date
    limit_cents: int
    spent_cents: int
    remaining_cents: int
    pct_consumed: Decimal
    pct_cycle_elapsed: Decimal
    pace_ratio: Decimal
    projected_total_cents: int
    projected_overrun_pct: Decimal | None = None
    risk_level: RiskLevel


# --- Dashboard & Insights ---
class RecommendationOut(BaseModel):
    id: uuid.UUID
    run_id: uuid.UUID
    analysis_result_id: uuid.UUID
    category_tag: str
    severity: Severity
    title: str
    summary_message: str
    reasoning_why: str
    suggested_action: str
    confidence_score: float
    evidence_json: dict[str, Any]
    user_feedback_status: str
    created_at: datetime


class RecommendationFeedbackRequest(BaseModel):
    feedback_status: Literal["ACKNOWLEDGED", "DISMISSED", "ACTED"]


class NotificationOut(BaseModel):
    id: uuid.UUID
    recommendation_id: uuid.UUID
    channel: str
    delivery_status: str
    suppression_reason: str | None = None
    title: str
    body: str
    is_read: bool
    sent_at: datetime | None = None
    created_at: datetime


class TrendInsightOut(BaseModel):
    category_id: uuid.UUID
    category_name: str
    current_period_cents: int
    prior_month_same_day_cents: int
    prior_month_full_cents: int
    rolling_3m_avg_cents: int
    mom_delta_pct: Decimal | None = None
    baseline_status: str


class ForecastInsightOut(BaseModel):
    category_id: uuid.UUID
    category_name: str
    limit_cents: int
    spent_cents: int
    projected_total_cents: int
    projected_overrun_pct: Decimal | None = None
    forecast_confidence: float
    forecast_method: str


class SubscriptionWatchItem(BaseModel):
    tx_id: uuid.UUID
    merchant_canonical: str
    amount_cents: int
    last_billed_at: datetime
    last_engagement_at: datetime | None = None
    days_inactive: int | None = None
    dormant_flagged: bool


class InsightsBundleOut(BaseModel):
    trends: list[TrendInsightOut]
    forecasts: list[ForecastInsightOut]
    subscriptions: list[SubscriptionWatchItem]
    anomalies: list[RecommendationOut]


class DashboardSummaryOut(BaseModel):
    operational_mode: str
    overall_risk_level: RiskLevel
    cycle_start: date
    cycle_end: date
    cycle_days_elapsed: int
    cycle_days_remaining: int
    pct_cycle_elapsed: Decimal
    total_budget_cents: int
    total_spent_cents: int
    total_projected_cents: int
    unread_notifications_count: int
    active_recommendations_count: int
    budgets: list[BudgetOut]
    latest_recommendations: list[RecommendationOut]
    recent_transactions: list[TransactionOut]


# --- Live Agent Monitor ---
class AgentRunOut(BaseModel):
    id: uuid.UUID
    trigger_tx_id: uuid.UUID
    attempt_no: int
    agent_id: str
    llm_provider: str
    llm_model: str
    current_state: str
    current_tool: str | None = None
    risk_level: str
    step_count: int
    input_tokens: int
    output_tokens: int
    duration_ms: int
    error_summary: str | None = None
    started_at: datetime
    completed_at: datetime | None = None


class MonitorTimelineEvent(BaseModel):
    event_id: str
    timestamp: datetime
    event_type: str
    run_id: str | None = None
    workflow_state: str | None = None
    tool_name: str | None = None
    message: str
    severity: str = "INFO"


class MonitorAggregateMetrics(BaseModel):
    total_runs: int
    completed_runs: int
    failed_runs: int
    cancelled_runs: int
    policy_blocked_count: int
    success_rate_pct: float
    avg_duration_ms: float
    total_input_tokens: int
    total_output_tokens: int
    queue_depth: int


class MonitorSnapshotOut(BaseModel):
    operational_mode: str
    active_run: AgentRunOut | None = None
    aggregate_metrics: MonitorAggregateMetrics
    current_budget_pct: Decimal
    overall_risk_level: RiskLevel
    recent_timeline: list[MonitorTimelineEvent]
    recent_runs: list[AgentRunOut]


# --- Audit Trail ---
class AuditStepOut(BaseModel):
    id: uuid.UUID
    run_id: uuid.UUID
    agent_id: str
    step_index: int
    trigger_event: str
    workflow_state: str
    reasoning_summary: str
    selected_tool: str
    policy_tier: str
    policy_decision: str
    tool_input_json: dict[str, Any]
    tool_output_json: dict[str, Any]
    execution_time_ms: int
    decision: str
    confidence_score: float | None = None
    final_recommendation_id: uuid.UUID | None = None
    status: str
    created_at: datetime


class AuditRunDetailOut(BaseModel):
    run: AgentRunOut
    steps: list[AuditStepOut]
    recommendation: RecommendationOut | None = None


class SystemEventOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    event_type: str
    severity: str
    source_component: str
    message: str
    details_json: dict[str, Any]
    created_at: datetime


# --- Safety, Kill Switch, Settings & Demo ---
class PolicyRuleOut(BaseModel):
    tool_or_pattern: str
    tier: str
    description: str


class KillSwitchActivateRequest(BaseModel):
    reason: str = Field(default="Operator emergency stop triggered", min_length=1, max_length=300)


class KillSwitchResumeRequest(BaseModel):
    operator_note: str = Field(default="Operator verified system state and resumed", max_length=300)
    requeue_cancelled_txs: bool = False


class KillSwitchStatusResponse(BaseModel):
    operational_mode: str
    kill_switch_active: bool
    cancelled_run_ids: list[uuid.UUID] = Field(default_factory=list)
    cancelled_queue_count: int = 0
    requeued_count: int = 0
    message: str


class SettingsOut(BaseModel):
    display_name: str
    currency: str
    timezone: str
    sensitivity_profile: Literal["CONSERVATIVE", "BALANCED", "STRICT"]
    quiet_hours_enabled: bool
    quiet_hours_start: int
    quiet_hours_end: int
    bypass_quiet_hours_in_demo: bool
    llm_provider: str
    llm_model: str
    kill_switch_active: bool


class SettingsUpdateRequest(BaseModel):
    sensitivity_profile: Literal["CONSERVATIVE", "BALANCED", "STRICT"] | None = None
    quiet_hours_enabled: bool | None = None
    quiet_hours_start: int | None = Field(default=None, ge=0, le=23)
    quiet_hours_end: int | None = Field(default=None, ge=0, le=23)
    bypass_quiet_hours_in_demo: bool | None = None


class DemoScenarioInfo(BaseModel):
    scenario_id: str
    title: str
    description: str
    expected_outcome: str


class DemoScenarioRunResponse(BaseModel):
    scenario_id: str
    queued_transactions: int
    tx_ids: list[uuid.UUID]
    message: str

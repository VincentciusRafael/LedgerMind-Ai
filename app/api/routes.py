"""FastAPI v1 REST + SSE routes for LedgerMind AI."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.database.session import get_db_session
from app.repositories import (
    AgentRunRepository,
    AnalysisRepository,
    AuditRepository,
    BudgetRepository,
    CategoryRepository,
    NotificationRepository,
    RecommendationRepository,
    SystemEventRepository,
    TransactionRepository,
    UserRepository,
)
from app.schemas.api import (
    AgentRunOut,
    AuditRunDetailOut,
    AuditStepOut,
    BudgetOut,
    BudgetUpsertRequest,
    CategoryOut,
    CategoryOverrideRequest,
    DashboardSummaryOut,
    DemoScenarioInfo,
    DemoScenarioRunResponse,
    ForecastInsightOut,
    InsightsBundleOut,
    KillSwitchActivateRequest,
    KillSwitchResumeRequest,
    KillSwitchStatusResponse,
    MonitorAggregateMetrics,
    MonitorSnapshotOut,
    NotificationOut,
    PolicyRuleOut,
    RecommendationFeedbackRequest,
    RecommendationOut,
    SettingsOut,
    SettingsUpdateRequest,
    SubscriptionWatchItem,
    SystemEventOut,
    TransactionCreateRequest,
    TransactionIngestResponse,
    TransactionOut,
    TrendInsightOut,
)
from app.schemas.common import (
    HealthResponse,
    ProcessingStatus,
    RiskLevel,
    Severity,
    cents_to_display,
)
from app.schemas.tools import (
    BudgetAnalyzerInput,
    ForecastEngineInput,
    TrendAnalyzerInput,
)
from app.services import DemoScenarioService, LedgerMindCoordinator
from app.tools import (
    BudgetAnalyzerTool,
    ForecastEngineTool,
    TrendAnalyzerTool,
    compute_monthly_cycle,
)

router = APIRouter()


def get_coordinator(request: Request) -> LedgerMindCoordinator:
    return request.app.state.coordinator


CoordinatorDep = Annotated[LedgerMindCoordinator, Depends(get_coordinator)]
DbSessionDep = Annotated[AsyncSession, Depends(get_db_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]

_SENSITIVITY_PROFILES: dict[str, Literal["CONSERVATIVE", "BALANCED", "STRICT"]] = {
    "CONSERVATIVE": "CONSERVATIVE",
    "BALANCED": "BALANCED",
    "STRICT": "STRICT",
}


async def _resolve_watermark_date(session: AsyncSession, user_id: uuid.UUID) -> date:
    latest = await TransactionRepository(session).get_latest_ledger_date(user_id)
    if latest is not None:
        return latest.astimezone(UTC).date()
    return datetime.now(UTC).date()


def _to_run_out(run) -> AgentRunOut:
    return AgentRunOut(
        id=run.id,
        trigger_tx_id=run.trigger_tx_id,
        attempt_no=run.attempt_no,
        agent_id=run.agent_id,
        llm_provider=run.llm_provider,
        llm_model=run.llm_model,
        current_state=run.current_state,
        current_tool=run.current_tool,
        risk_level=run.risk_level,
        step_count=run.step_count,
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        duration_ms=run.duration_ms,
        error_summary=run.error_summary,
        started_at=run.started_at,
        completed_at=run.completed_at,
    )


def _to_rec_out(rec) -> RecommendationOut:
    return RecommendationOut(
        id=rec.id,
        run_id=rec.run_id,
        analysis_result_id=rec.analysis_result_id,
        category_tag=rec.category_tag,
        severity=Severity(rec.severity),
        title=rec.title,
        summary_message=rec.summary_message,
        reasoning_why=rec.reasoning_why,
        suggested_action=rec.suggested_action,
        confidence_score=rec.confidence_score,
        evidence_json=rec.evidence_json or {},
        user_feedback_status=rec.user_feedback_status,
        created_at=rec.created_at,
    )


# ---------------------------------------------------------------------------
# Health & System Status
# ---------------------------------------------------------------------------
@router.get("/health", response_model=HealthResponse, tags=["System"])
async def health_check(
    coord: CoordinatorDep,
    _settings: SettingsDep,
) -> HealthResponse:
    db_ok = await coord.db_manager.health_check()
    return HealthResponse(
        status="ok" if db_ok else "degraded",
        database_ok=db_ok,
        operational_mode=coord.operational_mode,
        llm_provider=coord.llm_adapter.provider_name,
        llm_model=coord.llm_adapter.model_name,
    )


@router.get("/api/v1/system/status", tags=["System"])
async def system_status(coord: CoordinatorDep) -> dict[str, Any]:
    return {
        "operational_mode": coord.operational_mode,
        "kill_switch_active": coord.kill_switch_active,
        "llm_provider": coord.llm_adapter.provider_name,
        "llm_model": coord.llm_adapter.model_name,
        "queue_depth": coord.monitor.queue_depth,
        "active_run_id": str(coord.monitor.active_run_id) if coord.monitor.active_run_id else None,
        "native_antigravity_sdk": coord.runtime.native_sdk_detected,
    }


# ---------------------------------------------------------------------------
# Transactions (Ingestion & Ledger — Zero Delete Endpoints)
# ---------------------------------------------------------------------------
@router.post(
    "/api/v1/transactions",
    response_model=TransactionIngestResponse,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["Transactions"],
)
async def ingest_transaction(
    payload: TransactionCreateRequest,
    response: Response,
    coord: CoordinatorDep,
) -> TransactionIngestResponse:
    result = await coord.ingest_transaction(payload)
    if result.idempotent_replay:
        response.status_code = status.HTTP_200_OK
    return result


@router.get("/api/v1/transactions", response_model=list[TransactionOut], tags=["Transactions"])
async def list_transactions(
    session: DbSessionDep,
    coord: CoordinatorDep,
    category_id: uuid.UUID | None = None,
    processing_status: str | None = None,
    needs_review: bool | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[TransactionOut]:
    uid = await coord.get_default_user_id()
    txs = await TransactionRepository(session).list_for_user(
        uid,
        category_id=category_id,
        processing_status=processing_status,
        needs_review=needs_review,
        limit=limit,
        offset=offset,
    )
    cats = {c.id: c.name for c in await CategoryRepository(session).list_for_user(uid)}
    run_repo = AgentRunRepository(session)

    out: list[TransactionOut] = []
    for tx in txs:
        run = await run_repo.get_latest_for_tx(tx.id)
        out.append(
            TransactionOut(
                id=tx.id,
                external_tx_id=tx.external_tx_id,
                amount_cents=tx.amount_cents,
                amount_display=cents_to_display(tx.amount_cents, tx.currency),
                currency=tx.currency,
                merchant_raw=tx.merchant_raw,
                merchant_canonical=tx.merchant_canonical,
                category_id=tx.category_id,
                category_name=cats.get(tx.category_id) if tx.category_id else None,
                categorization_confidence=tx.categorization_confidence,
                is_recurring=tx.is_recurring,
                needs_review=tx.needs_review,
                processing_status=ProcessingStatus(tx.processing_status),
                occurred_at=tx.occurred_at,
                last_engagement_at=tx.last_engagement_at,
                linked_run_id=run.id if run else None,
                risk_level=RiskLevel(run.risk_level) if run else None,
            )
        )
    return out


@router.get("/api/v1/transactions/{tx_id}", response_model=TransactionOut, tags=["Transactions"])
async def get_transaction(
    tx_id: uuid.UUID,
    session: DbSessionDep,
    coord: CoordinatorDep,
) -> TransactionOut:
    uid = await coord.get_default_user_id()
    tx = await TransactionRepository(session).get_by_id(tx_id)
    if tx is None or tx.user_id != uid:
        raise HTTPException(status_code=404, detail="Transaction not found.")
    cats = {c.id: c.name for c in await CategoryRepository(session).list_for_user(uid)}
    run = await AgentRunRepository(session).get_latest_for_tx(tx.id)
    return TransactionOut(
        id=tx.id,
        external_tx_id=tx.external_tx_id,
        amount_cents=tx.amount_cents,
        amount_display=cents_to_display(tx.amount_cents, tx.currency),
        currency=tx.currency,
        merchant_raw=tx.merchant_raw,
        merchant_canonical=tx.merchant_canonical,
        category_id=tx.category_id,
        category_name=cats.get(tx.category_id) if tx.category_id else None,
        categorization_confidence=tx.categorization_confidence,
        is_recurring=tx.is_recurring,
        needs_review=tx.needs_review,
        processing_status=ProcessingStatus(tx.processing_status),
        occurred_at=tx.occurred_at,
        last_engagement_at=tx.last_engagement_at,
        linked_run_id=run.id if run else None,
        risk_level=RiskLevel(run.risk_level) if run else None,
    )


@router.patch("/api/v1/transactions/{tx_id}/category", response_model=TransactionOut, tags=["Transactions"])
async def override_transaction_category(
    tx_id: uuid.UUID,
    body: CategoryOverrideRequest,
    session: DbSessionDep,
    coord: CoordinatorDep,
) -> TransactionOut:
    uid = await coord.get_default_user_id()
    tx_repo = TransactionRepository(session)
    cat_repo = CategoryRepository(session)

    tx = await tx_repo.get_by_id(tx_id)
    cat = await cat_repo.get_by_id(body.category_id)
    if tx is None or tx.user_id != uid:
        raise HTTPException(status_code=404, detail="Transaction not found.")
    if cat is None or cat.user_id != uid:
        raise HTTPException(status_code=404, detail="Category not found.")

    tx.category_id = cat.id
    tx.needs_review = False
    tx.categorization_confidence = 1.0

    if body.remember_merchant_mapping and tx.merchant_canonical:
        coord.runtime.memory.remember_merchant(
            uid,
            raw_pattern=tx.merchant_raw,
            canonical_merchant=tx.merchant_canonical,
            category_id=cat.id,
            is_multi_category=False,
        )

    await SystemEventRepository(session).append(
        event_type="CATEGORY_OVERRIDDEN",
        severity="INFO",
        source_component="api",
        user_id=uid,
        message=f"User reassigned '{tx.merchant_canonical or tx.merchant_raw}' to '{cat.name}'.",
    )
    await session.commit()
    return await get_transaction(tx_id, session, coord)


# ---------------------------------------------------------------------------
# Budgets, Categories, Dashboard & Insights
# ---------------------------------------------------------------------------
async def _compute_budget_cards(session: AsyncSession, user_id: uuid.UUID, as_of: date) -> list[BudgetOut]:
    budgets = await BudgetRepository(session).list_for_cycle(user_id, as_of)
    cats = {c.id: c for c in await CategoryRepository(session).list_for_user(user_id)}
    budget_tool = BudgetAnalyzerTool(session)
    trend_tool = TrendAnalyzerTool(session)
    forecast_tool = ForecastEngineTool()

    cards: list[BudgetOut] = []
    for b in budgets:
        cat = cats.get(b.category_id)
        if cat is None:
            continue
        b_out = await budget_tool.run(
            BudgetAnalyzerInput(
                user_id=user_id,
                category_id=b.category_id,
                cycle_start=b.cycle_start,
                cycle_end=b.cycle_end,
                as_of_date=as_of,
                pending_tx_included_in_db=True,
            )
        )
        t_out = await trend_tool.run(
            TrendAnalyzerInput(
                user_id=user_id,
                category_id=b.category_id,
                as_of_date=as_of,
                cycle_start=b.cycle_start,
            )
        )
        f_out = forecast_tool.run(
            ForecastEngineInput(
                spent_cents=b_out.spent_cents,
                budget_limit_cents=b_out.budget_limit_cents,
                days_elapsed=b_out.days_elapsed,
                total_cycle_days=b_out.total_cycle_days,
                rolling_3m_avg_cents=t_out.rolling_3m_avg_cents,
            )
        )
        if float(b_out.pct_consumed) >= 90 or (f_out.projected_overrun_pct and f_out.projected_overrun_pct >= 12):
            r_lvl = RiskLevel.HIGH
        elif float(b_out.pct_consumed) >= 75 or float(b_out.pace_ratio) >= 1.25:
            r_lvl = RiskLevel.MEDIUM
        else:
            r_lvl = RiskLevel.LOW

        cards.append(
            BudgetOut(
                id=b.id,
                category_id=b.category_id,
                category_name=cat.name,
                category_slug=cat.slug,
                period_type=b.period_type,
                cycle_start=b.cycle_start,
                cycle_end=b.cycle_end,
                limit_cents=b.limit_cents,
                spent_cents=b_out.spent_cents,
                remaining_cents=b_out.remaining_cents,
                pct_consumed=b_out.pct_consumed,
                pct_cycle_elapsed=b_out.pct_cycle_elapsed,
                pace_ratio=b_out.pace_ratio,
                projected_total_cents=f_out.projected_total_cents,
                projected_overrun_pct=f_out.projected_overrun_pct,
                risk_level=r_lvl,
            )
        )
    return cards


@router.get("/api/v1/categories", response_model=list[CategoryOut], tags=["Budgets"])
async def list_categories(
    session: DbSessionDep,
    coord: CoordinatorDep,
) -> list[CategoryOut]:
    uid = await coord.get_default_user_id()
    cats = await CategoryRepository(session).list_for_user(uid)
    return [
        CategoryOut(id=c.id, name=c.name, slug=c.slug, is_system_default=c.is_system_default)
        for c in cats
    ]


@router.get("/api/v1/budgets", response_model=list[BudgetOut], tags=["Budgets"])
async def list_budgets(
    session: DbSessionDep,
    coord: CoordinatorDep,
) -> list[BudgetOut]:
    uid = await coord.get_default_user_id()
    as_of = await _resolve_watermark_date(session, uid)
    return await _compute_budget_cards(session, uid, as_of)


@router.put("/api/v1/budgets/{category_id}", response_model=BudgetOut, tags=["Budgets"])
async def upsert_budget(
    category_id: uuid.UUID,
    body: BudgetUpsertRequest,
    session: DbSessionDep,
    coord: CoordinatorDep,
) -> BudgetOut:
    uid = await coord.get_default_user_id()
    cat = await CategoryRepository(session).get_by_id(category_id)
    if cat is None or cat.user_id != uid:
        raise HTTPException(status_code=404, detail="Category not found.")

    as_of = await _resolve_watermark_date(session, uid)
    bounds = compute_monthly_cycle(as_of)
    c_start = body.cycle_start or bounds.cycle_start
    c_end = body.cycle_end or bounds.cycle_end
    await BudgetRepository(session).upsert(uid, category_id, c_start, c_end, body.limit_cents)
    await session.commit()

    cards = await _compute_budget_cards(session, uid, as_of)
    for card in cards:
        if card.category_id == category_id:
            return card
    raise HTTPException(status_code=404, detail="Budget card could not be computed.")


@router.get("/api/v1/dashboard/summary", response_model=DashboardSummaryOut, tags=["Dashboard"])
async def dashboard_summary(
    session: DbSessionDep,
    coord: CoordinatorDep,
) -> DashboardSummaryOut:
    uid = await coord.get_default_user_id()
    as_of = await _resolve_watermark_date(session, uid)
    bounds = compute_monthly_cycle(as_of)
    budgets = await _compute_budget_cards(session, uid, as_of)

    total_budget = sum(b.limit_cents for b in budgets)
    total_spent = sum(b.spent_cents for b in budgets)
    total_proj = sum(b.projected_total_cents for b in budgets)

    latest_analysis = await AnalysisRepository(session).get_latest_for_user(uid)
    overall_risk = RiskLevel(latest_analysis.risk_level) if latest_analysis else RiskLevel.LOW
    for b in budgets:
        if b.risk_level == RiskLevel.HIGH and overall_risk == RiskLevel.LOW:
            overall_risk = RiskLevel.HIGH

    recs = await RecommendationRepository(session).list_for_user(uid, limit=5)
    unread = await NotificationRepository(session).count_unread(uid)
    recent_txs = await list_transactions(limit=6, offset=0, session=session, coord=coord)

    pct_elapsed = Decimal(bounds.days_elapsed * 100) / Decimal(bounds.total_days)
    pct_elapsed = pct_elapsed.quantize(Decimal("0.01"))

    return DashboardSummaryOut(
        operational_mode=coord.operational_mode,
        overall_risk_level=overall_risk,
        cycle_start=bounds.cycle_start,
        cycle_end=bounds.cycle_end,
        cycle_days_elapsed=bounds.days_elapsed,
        cycle_days_remaining=bounds.days_remaining,
        pct_cycle_elapsed=pct_elapsed,
        total_budget_cents=total_budget,
        total_spent_cents=total_spent,
        total_projected_cents=total_proj,
        unread_notifications_count=unread,
        active_recommendations_count=len([r for r in recs if r.user_feedback_status == "NEW"]),
        budgets=budgets,
        latest_recommendations=[_to_rec_out(r) for r in recs[:3]],
        recent_transactions=recent_txs,
    )


@router.get("/api/v1/insights/trends", response_model=list[TrendInsightOut], tags=["Insights"])
async def get_trends(
    session: DbSessionDep,
    coord: CoordinatorDep,
) -> list[TrendInsightOut]:
    uid = await coord.get_default_user_id()
    as_of = await _resolve_watermark_date(session, uid)
    bounds = compute_monthly_cycle(as_of)
    cats = await CategoryRepository(session).list_for_user(uid)
    tool = TrendAnalyzerTool(session)

    items: list[TrendInsightOut] = []
    for c in cats:
        if c.is_system_default:
            continue
        res = await tool.run(
            TrendAnalyzerInput(
                user_id=uid,
                category_id=c.id,
                as_of_date=as_of,
                cycle_start=bounds.cycle_start,
            )
        )
        items.append(
            TrendInsightOut(
                category_id=c.id,
                category_name=c.name,
                current_period_cents=res.current_period_cents,
                prior_month_same_day_cents=res.prior_month_same_day_cents,
                prior_month_full_cents=res.prior_month_full_cents,
                rolling_3m_avg_cents=res.rolling_3m_avg_cents,
                mom_delta_pct=res.mom_delta_pct,
                baseline_status=res.baseline_status,
            )
        )
    return items


@router.get("/api/v1/insights/forecast", response_model=list[ForecastInsightOut], tags=["Insights"])
async def get_forecasts(
    session: DbSessionDep,
    coord: CoordinatorDep,
) -> list[ForecastInsightOut]:
    uid = await coord.get_default_user_id()
    as_of = await _resolve_watermark_date(session, uid)
    cards = await _compute_budget_cards(session, uid, as_of)
    bounds = compute_monthly_cycle(as_of)
    return [
        ForecastInsightOut(
            category_id=c.category_id,
            category_name=c.category_name,
            limit_cents=c.limit_cents,
            spent_cents=c.spent_cents,
            projected_total_cents=c.projected_total_cents,
            projected_overrun_pct=c.projected_overrun_pct,
            forecast_confidence=0.88 if bounds.days_elapsed >= 12 else 0.72,
            forecast_method="LINEAR_RUN_RATE" if bounds.days_elapsed >= 10 else "WEIGHTED_RUN_RATE",
        )
        for c in cards
    ]


@router.get("/api/v1/insights", response_model=InsightsBundleOut, tags=["Insights"])
async def get_insights_bundle(
    session: DbSessionDep,
    coord: CoordinatorDep,
) -> InsightsBundleOut:
    uid = await coord.get_default_user_id()
    trends = await get_trends(session, coord)
    forecasts = await get_forecasts(session, coord)
    recurring = await TransactionRepository(session).list_recurring(uid)

    subs: list[SubscriptionWatchItem] = []
    seen_merchants: set[str] = set()
    for tx in recurring:
        name = tx.merchant_canonical or tx.merchant_raw
        if name in seen_merchants:
            continue
        seen_merchants.add(name)
        days_inactive = (
            (tx.occurred_at - tx.last_engagement_at).days if tx.last_engagement_at else None
        )
        subs.append(
            SubscriptionWatchItem(
                tx_id=tx.id,
                merchant_canonical=name,
                amount_cents=tx.amount_cents,
                last_billed_at=tx.occurred_at,
                last_engagement_at=tx.last_engagement_at,
                days_inactive=days_inactive,
                dormant_flagged=bool(days_inactive is not None and days_inactive >= 90),
            )
        )

    recs = await RecommendationRepository(session).list_for_user(uid, limit=25)
    anomalies = [_to_rec_out(r) for r in recs if r.severity in {"HIGH", "CRITICAL"}]
    return InsightsBundleOut(
        trends=trends,
        forecasts=forecasts,
        subscriptions=subs,
        anomalies=anomalies,
    )


# ---------------------------------------------------------------------------
# Recommendations & Notifications
# ---------------------------------------------------------------------------
@router.get("/api/v1/recommendations", response_model=list[RecommendationOut], tags=["Recommendations"])
async def list_recommendations(
    session: DbSessionDep,
    coord: CoordinatorDep,
    severity: str | None = None,
    feedback_status: str | None = None,
) -> list[RecommendationOut]:
    uid = await coord.get_default_user_id()
    recs = await RecommendationRepository(session).list_for_user(
        uid, severity=severity, feedback_status=feedback_status
    )
    return [_to_rec_out(r) for r in recs]


@router.get("/api/v1/recommendations/{rec_id}", response_model=RecommendationOut, tags=["Recommendations"])
async def get_recommendation(
    rec_id: uuid.UUID,
    session: DbSessionDep,
    coord: CoordinatorDep,
) -> RecommendationOut:
    uid = await coord.get_default_user_id()
    rec = await RecommendationRepository(session).get_by_id(rec_id)
    if rec is None or rec.user_id != uid:
        raise HTTPException(status_code=404, detail="Recommendation not found.")
    return _to_rec_out(rec)


@router.post("/api/v1/recommendations/{rec_id}/feedback", response_model=RecommendationOut, tags=["Recommendations"])
async def update_recommendation_feedback(
    rec_id: uuid.UUID,
    body: RecommendationFeedbackRequest,
    session: DbSessionDep,
    coord: CoordinatorDep,
) -> RecommendationOut:
    uid = await coord.get_default_user_id()
    rec = await RecommendationRepository(session).get_by_id(rec_id)
    if rec is None or rec.user_id != uid:
        raise HTTPException(status_code=404, detail="Recommendation not found.")
    rec.user_feedback_status = body.feedback_status
    await session.commit()
    return _to_rec_out(rec)


@router.get("/api/v1/notifications", response_model=list[NotificationOut], tags=["Notifications"])
async def list_notifications(
    session: DbSessionDep,
    coord: CoordinatorDep,
) -> list[NotificationOut]:
    uid = await coord.get_default_user_id()
    items = await NotificationRepository(session).list_for_user(uid)
    return [
        NotificationOut(
            id=n.id,
            recommendation_id=n.recommendation_id,
            channel=n.channel,
            delivery_status=n.delivery_status,
            suppression_reason=n.suppression_reason,
            title=n.title,
            body=n.body,
            is_read=n.is_read,
            sent_at=n.sent_at,
            created_at=n.created_at,
        )
        for n in items
    ]


@router.post("/api/v1/notifications/{notif_id}/read", tags=["Notifications"])
async def mark_notification_read(
    notif_id: uuid.UUID,
    session: DbSessionDep,
    coord: CoordinatorDep,
) -> dict[str, Any]:
    uid = await coord.get_default_user_id()
    notif = await NotificationRepository(session).get_by_id(notif_id)
    if notif is None or notif.user_id != uid:
        raise HTTPException(status_code=404, detail="Notification not found.")
    notif.is_read = True
    await session.commit()
    return {"id": str(notif.id), "is_read": True}


# ---------------------------------------------------------------------------
# Live Agent Monitor (Snapshot + Runs + SSE Stream)
# ---------------------------------------------------------------------------
@router.get("/api/v1/monitor/snapshot", response_model=MonitorSnapshotOut, tags=["Monitoring"])
async def monitor_snapshot(
    session: DbSessionDep,
    coord: CoordinatorDep,
) -> MonitorSnapshotOut:
    uid = await coord.get_default_user_id()
    runs = await AgentRunRepository(session).list_recent(uid, limit=50)
    blocked_count = await AuditRepository(session).count_policy_blocks()

    completed = [r for r in runs if r.current_state in {"Completed", "Archived"}]
    failed = [r for r in runs if r.current_state == "Failed"]
    cancelled = [r for r in runs if r.current_state == "Cancelled"]
    active = next(
        (r for r in runs if r.current_state not in {"Completed", "Archived", "Cancelled", "Failed"}),
        None,
    )

    denom = len(completed) + len(failed)
    success_rate = round((len(completed) / denom) * 100.0, 1) if denom > 0 else 100.0
    avg_dur = (
        round(sum(r.duration_ms for r in completed) / len(completed), 1)
        if completed
        else 0.0
    )

    as_of = await _resolve_watermark_date(session, uid)
    cards = await _compute_budget_cards(session, uid, as_of)
    total_lim = sum(c.limit_cents for c in cards)
    total_spent = sum(c.spent_cents for c in cards)
    budget_pct = (
        ((Decimal(total_spent) * Decimal(100)) / Decimal(total_lim)).quantize(Decimal("0.01"))
        if total_lim > 0
        else Decimal("0.00")
    )

    latest_analysis = await AnalysisRepository(session).get_latest_for_user(uid)
    risk_lvl = RiskLevel(latest_analysis.risk_level) if latest_analysis else RiskLevel.LOW

    return MonitorSnapshotOut(
        operational_mode=coord.operational_mode,
        active_run=_to_run_out(active) if active else None,
        aggregate_metrics=MonitorAggregateMetrics(
            total_runs=len(runs),
            completed_runs=len(completed),
            failed_runs=len(failed),
            cancelled_runs=len(cancelled),
            policy_blocked_count=blocked_count,
            success_rate_pct=success_rate,
            avg_duration_ms=avg_dur,
            total_input_tokens=sum(r.input_tokens for r in runs),
            total_output_tokens=sum(r.output_tokens for r in runs),
            queue_depth=coord.monitor.queue_depth,
        ),
        current_budget_pct=budget_pct,
        overall_risk_level=risk_lvl,
        recent_timeline=coord.monitor.get_recent_timeline(50),
        recent_runs=[_to_run_out(r) for r in runs[:15]],
    )


@router.get("/api/v1/monitor/runs", response_model=list[AgentRunOut], tags=["Monitoring"])
async def monitor_runs(
    session: DbSessionDep,
    coord: CoordinatorDep,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
) -> list[AgentRunOut]:
    uid = await coord.get_default_user_id()
    runs = await AgentRunRepository(session).list_recent(uid, status=status_filter, limit=50)
    return [_to_run_out(r) for r in runs]


@router.get("/api/v1/monitor/stream", tags=["Monitoring"])
async def monitor_sse_stream(
    request: Request,
    coord: CoordinatorDep,
) -> StreamingResponse:
    subscriber = coord.monitor.subscribe()

    async def event_generator():
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    frame = await asyncio.wait_for(subscriber.get(), timeout=15.0)
                    yield f"id: {frame['id']}\nevent: {frame['event']}\ndata: {json.dumps(frame['data'])}\n\n"
                except TimeoutError:
                    yield f"event: heartbeat\ndata: {json.dumps({'ts': datetime.now(UTC).isoformat()})}\n\n"
        finally:
            coord.monitor.unsubscribe(subscriber)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


# ---------------------------------------------------------------------------
# Audit Trail (Read-Only Reproducible Traces)
# ---------------------------------------------------------------------------
@router.get("/api/v1/audit/runs", response_model=list[AgentRunOut], tags=["Audit"])
async def list_audit_runs(
    session: DbSessionDep,
    coord: CoordinatorDep,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
) -> list[AgentRunOut]:
    uid = await coord.get_default_user_id()
    runs = await AgentRunRepository(session).list_recent(uid, status=status_filter, limit=100)
    return [_to_run_out(r) for r in runs]


@router.get("/api/v1/audit/runs/{run_id}", response_model=AuditRunDetailOut, tags=["Audit"])
async def get_audit_run_detail(
    run_id: uuid.UUID,
    session: DbSessionDep,
    coord: CoordinatorDep,
) -> AuditRunDetailOut:
    uid = await coord.get_default_user_id()
    run = await AgentRunRepository(session).get_by_id(run_id)
    if run is None or run.user_id != uid:
        raise HTTPException(status_code=404, detail="Agent run not found.")

    steps = await AuditRepository(session).list_for_run(run_id)
    rec = await RecommendationRepository(session).get_for_run(run_id)

    return AuditRunDetailOut(
        run=_to_run_out(run),
        steps=[
            AuditStepOut(
                id=s.id,
                run_id=s.run_id,
                agent_id=s.agent_id,
                step_index=s.step_index,
                trigger_event=s.trigger_event,
                workflow_state=s.workflow_state,
                reasoning_summary=s.reasoning_summary,
                selected_tool=s.selected_tool,
                policy_tier=s.policy_tier,
                policy_decision=s.policy_decision,
                tool_input_json=s.tool_input_json,
                tool_output_json=s.tool_output_json,
                execution_time_ms=s.execution_time_ms,
                decision=s.decision,
                confidence_score=s.confidence_score,
                final_recommendation_id=s.final_recommendation_id,
                status=s.status,
                created_at=s.created_at,
            )
            for s in steps
        ],
        recommendation=_to_rec_out(rec) if rec else None,
    )


@router.get("/api/v1/audit/runs/{run_id}/export", tags=["Audit"])
async def export_audit_run_trace(
    run_id: uuid.UUID,
    session: DbSessionDep,
    coord: CoordinatorDep,
) -> JSONResponse:
    detail = await get_audit_run_detail(run_id, session, coord)
    trace_file = coord.settings.traces_dir / f"{run_id}.json"
    if trace_file.exists():
        content = json.loads(trace_file.read_text(encoding="utf-8"))
    else:
        content = detail.model_dump(mode="json")
        canonical = json.dumps(content, sort_keys=True, default=str).encode("utf-8")
        content["integrity"] = {"trace_sha256": f"sha256:{hashlib.sha256(canonical).hexdigest()}"}
    return JSONResponse(
        content=content,
        headers={"Content-Disposition": f'attachment; filename="trace-{run_id}.json"'},
    )


@router.get("/api/v1/audit/system-events", response_model=list[SystemEventOut], tags=["Audit"])
async def list_system_events(
    session: DbSessionDep,
    severity: str | None = None,
) -> list[SystemEventOut]:
    events = await SystemEventRepository(session).list_recent(severity=severity, limit=100)
    return [
        SystemEventOut(
            id=e.id,
            user_id=e.user_id,
            run_id=e.run_id,
            event_type=e.event_type,
            severity=e.severity,
            source_component=e.source_component,
            message=e.message,
            details_json=e.details_json,
            created_at=e.created_at,
        )
        for e in events
    ]


# ---------------------------------------------------------------------------
# Safety, Kill Switch, Settings & Demo Scenarios
# ---------------------------------------------------------------------------
@router.get("/api/v1/safety/policies", response_model=list[PolicyRuleOut], tags=["Safety"])
async def list_safety_policies(coord: CoordinatorDep) -> list[PolicyRuleOut]:
    return coord.policy_engine.list_rules()


@router.post("/api/v1/kill-switch/activate", response_model=KillSwitchStatusResponse, tags=["Safety"])
async def activate_kill_switch(
    body: KillSwitchActivateRequest,
    coord: CoordinatorDep,
) -> KillSwitchStatusResponse:
    return await coord.activate_kill_switch(body.reason)


@router.post("/api/v1/kill-switch/resume", response_model=KillSwitchStatusResponse, tags=["Safety"])
async def resume_kill_switch(
    body: KillSwitchResumeRequest,
    coord: CoordinatorDep,
) -> KillSwitchStatusResponse:
    if not coord.kill_switch_active:
        raise HTTPException(status_code=409, detail="Kill Switch is not currently active.")
    return await coord.resume_from_kill_switch(
        operator_note=body.operator_note,
        requeue_cancelled_txs=body.requeue_cancelled_txs,
    )


@router.get("/api/v1/settings", response_model=SettingsOut, tags=["Settings"])
async def get_user_settings(
    session: DbSessionDep,
    coord: CoordinatorDep,
    settings: SettingsDep,
) -> SettingsOut:
    uid = await coord.get_default_user_id()
    user = await UserRepository(session).get_by_id(uid)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found.")
    prefs = user.notification_prefs_json or {}
    sensitivity = _SENSITIVITY_PROFILES.get(user.sensitivity_profile, "BALANCED")
    return SettingsOut(
        display_name=user.display_name,
        currency=user.currency,
        timezone=user.timezone,
        sensitivity_profile=sensitivity,
        quiet_hours_enabled=bool(prefs.get("quiet_hours_enabled", False)),
        quiet_hours_start=int(prefs.get("quiet_hours_start", 22)),
        quiet_hours_end=int(prefs.get("quiet_hours_end", 8)),
        bypass_quiet_hours_in_demo=bool(
            prefs.get("bypass_quiet_hours_demo", settings.bypass_quiet_hours_in_demo)
        ),
        llm_provider=coord.llm_adapter.provider_name,
        llm_model=coord.llm_adapter.model_name,
        kill_switch_active=user.kill_switch_active,
    )


@router.put("/api/v1/settings", response_model=SettingsOut, tags=["Settings"])
async def update_user_settings(
    body: SettingsUpdateRequest,
    session: DbSessionDep,
    coord: CoordinatorDep,
    settings: SettingsDep,
) -> SettingsOut:
    uid = await coord.get_default_user_id()
    user = await UserRepository(session).get_by_id(uid)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found.")

    if body.sensitivity_profile is not None:
        user.sensitivity_profile = body.sensitivity_profile

    prefs = dict(user.notification_prefs_json or {})
    if body.quiet_hours_enabled is not None:
        prefs["quiet_hours_enabled"] = body.quiet_hours_enabled
    if body.quiet_hours_start is not None:
        prefs["quiet_hours_start"] = body.quiet_hours_start
    if body.quiet_hours_end is not None:
        prefs["quiet_hours_end"] = body.quiet_hours_end
    if body.bypass_quiet_hours_in_demo is not None:
        prefs["bypass_quiet_hours_demo"] = body.bypass_quiet_hours_in_demo
    user.notification_prefs_json = prefs
    user.updated_at = datetime.now(UTC)
    await session.commit()
    return await get_user_settings(session, coord, settings)


@router.get("/api/v1/demo/scenarios", response_model=list[DemoScenarioInfo], tags=["Demo"])
async def list_demo_scenarios(coord: CoordinatorDep) -> list[DemoScenarioInfo]:
    return DemoScenarioService(coord).list_scenarios()


@router.post(
    "/api/v1/demo/scenarios/{scenario_id}/run",
    response_model=DemoScenarioRunResponse,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["Demo"],
)
async def run_demo_scenario(
    scenario_id: str,
    coord: CoordinatorDep,
) -> DemoScenarioRunResponse:
    try:
        return await DemoScenarioService(coord).run_scenario(scenario_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

"""Unit tests for deterministic financial tools and Numerical Verification Gate."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.schemas.common import RiskLevel
from app.schemas.tools import (
    BudgetAnalyzerOutput,
    ForecastEngineInput,
    RiskDetectorInput,
    TransactionContextDTO,
    TrendAnalyzerOutput,
)
from app.tools import ForecastEngineTool, RiskDetectorTool, verify_recommendation_numbers


def test_forecast_engine_linear_overrun_15pct() -> None:
    tool = ForecastEngineTool()
    # Day 18 of 30: $414 spent -> $690 projected vs $600 limit = +15.00%
    out = tool.run(
        ForecastEngineInput(
            spent_cents=41400,
            budget_limit_cents=60000,
            days_elapsed=18,
            total_cycle_days=30,
            rolling_3m_avg_cents=None,
        )
    )
    assert out.projected_total_cents == 69000
    assert out.projected_overrun_pct == Decimal("15.00")
    assert out.forecast_method == "LINEAR_RUN_RATE"
    assert out.forecast_confidence == 0.88


def test_forecast_engine_early_cycle_confidence_clamping() -> None:
    tool = ForecastEngineTool()
    out = tool.run(
        ForecastEngineInput(
            spent_cents=5000,
            budget_limit_cents=60000,
            days_elapsed=2,
            total_cycle_days=30,
            rolling_3m_avg_cents=55000,
        )
    )
    assert out.forecast_confidence <= 0.45
    assert out.forecast_method == "WEIGHTED_RUN_RATE"


def test_risk_detector_burn_pace_and_dormant_subscription() -> None:
    tool = RiskDetectorTool()
    now = datetime(2026, 11, 18, 13, 15, tzinfo=UTC)
    tx = TransactionContextDTO(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        external_tx_id="sub_1",
        amount_cents=4900,
        currency="USD",
        merchant_raw="CLOUDSTUDIO PRO",
        is_recurring=True,
        occurred_at=now,
        last_engagement_at=now - timedelta(days=95),
    )
    out = tool.run(
        RiskDetectorInput(
            transaction=tx,
            canonical_merchant="CloudStudio Pro",
            category_name="Subscriptions",
            budget_analysis=BudgetAnalyzerOutput(
                budget_id=uuid.uuid4(),
                has_budget=True,
                budget_limit_cents=60000,
                spent_cents=49200,
                remaining_cents=10800,
                pct_consumed=Decimal("82.00"),
                pct_cycle_elapsed=Decimal("60.00"),
                days_elapsed=18,
                days_remaining=12,
                total_cycle_days=30,
                pace_ratio=Decimal("1.37"),
            ),
            trend_analysis=TrendAnalyzerOutput(
                current_period_cents=20020,
                prior_month_same_day_cents=14000,
                prior_month_full_cents=22000,
                rolling_3m_avg_cents=16000,
                mom_delta_pct=Decimal("43.00"),
                baseline_status="VALID",
            ),
            forecast=ForecastEngineTool().run(
                ForecastEngineInput(
                    spent_cents=41400,
                    budget_limit_cents=60000,
                    days_elapsed=18,
                    total_cycle_days=30,
                )
            ),
            category_tx_amounts_cents=[4500, 4800, 5000, 4700, 4900],
            seen_merchant_before=True,
        )
    )
    codes = {s.signal_code for s in out.triggered_signals}
    assert "BUDGET_BURN_PACE" in codes
    assert "PROJECTED_OVERRUN" in codes
    assert "CATEGORY_DRIFT_MOM" in codes
    assert "DORMANT_SUBSCRIPTION" in codes
    assert out.risk_level in {RiskLevel.HIGH, RiskLevel.CRITICAL}
    assert out.should_recommend is True


def test_verification_gate_rejects_hallucinated_percentages() -> None:
    evidence = {
        "pct_consumed": "82.00",
        "mom_delta_pct": "43.00",
        "projected_overrun_pct": "15.00",
    }
    assert verify_recommendation_numbers("You spent 82% of your food budget (+15% projected).", evidence) is True
    assert verify_recommendation_numbers("You spent 99% of your food budget!", evidence) is False

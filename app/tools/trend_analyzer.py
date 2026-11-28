"""Tool 5: Trend Analyzer — deterministic MoM and rolling baseline comparison."""

from __future__ import annotations

import calendar
from datetime import UTC, date, datetime, time
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import TransactionRepository
from app.schemas.tools import TrendAnalyzerInput, TrendAnalyzerOutput


def _shift_month(ref: date, months_back: int) -> tuple[date, date]:
    total_months = ref.year * 12 + (ref.month - 1) - months_back
    year = total_months // 12
    month = total_months % 12 + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


class TrendAnalyzerTool:
    name = "trend_analyzer"

    def __init__(self, session: AsyncSession) -> None:
        self.tx_repo = TransactionRepository(session)

    async def run(self, params: TrendAnalyzerInput) -> TrendAnalyzerOutput:
        cur_start_dt = datetime.combine(params.cycle_start, time.min, tzinfo=UTC)
        cur_end_dt = datetime.combine(params.as_of_date, time.max, tzinfo=UTC)
        current_period_cents = await self.tx_repo.sum_category_spend(
            params.user_id, params.category_id, cur_start_dt, cur_end_dt
        )

        prev_start, prev_end = _shift_month(params.cycle_start, 1)
        same_day = min(params.as_of_date.day, prev_end.day)
        prev_same_day_date = date(prev_start.year, prev_start.month, same_day)

        prev_same_day_cents = await self.tx_repo.sum_category_spend(
            params.user_id,
            params.category_id,
            datetime.combine(prev_start, time.min, tzinfo=UTC),
            datetime.combine(prev_same_day_date, time.max, tzinfo=UTC),
        )
        prev_full_cents = await self.tx_repo.sum_category_spend(
            params.user_id,
            params.category_id,
            datetime.combine(prev_start, time.min, tzinfo=UTC),
            datetime.combine(prev_end, time.max, tzinfo=UTC),
        )

        # Rolling lookback average across months with spend > 0
        monthly_totals: list[int] = []
        for idx in range(1, params.lookback_months + 1):
            m_start, m_end = _shift_month(params.cycle_start, idx)
            m_sum = await self.tx_repo.sum_category_spend(
                params.user_id,
                params.category_id,
                datetime.combine(m_start, time.min, tzinfo=UTC),
                datetime.combine(m_end, time.max, tzinfo=UTC),
            )
            if m_sum > 0:
                monthly_totals.append(m_sum)

        rolling_avg = (
            int(sum(monthly_totals) // len(monthly_totals)) if monthly_totals else 0
        )

        # Prefer apples-to-apples same-day comparison; fall back to full prior month if needed.
        baseline = prev_same_day_cents if prev_same_day_cents > 0 else prev_full_cents
        if baseline <= 0:
            return TrendAnalyzerOutput(
                current_period_cents=current_period_cents,
                prior_month_same_day_cents=prev_same_day_cents,
                prior_month_full_cents=prev_full_cents,
                rolling_3m_avg_cents=rolling_avg,
                mom_delta_pct=None,
                baseline_status="NO_PRIOR_BASELINE",
            )

        delta_pct = (
            ((Decimal(current_period_cents) - Decimal(baseline)) * Decimal(100))
            / Decimal(baseline)
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        return TrendAnalyzerOutput(
            current_period_cents=current_period_cents,
            prior_month_same_day_cents=prev_same_day_cents,
            prior_month_full_cents=prev_full_cents,
            rolling_3m_avg_cents=rolling_avg,
            mom_delta_pct=delta_pct,
            baseline_status="VALID" if len(monthly_totals) >= 1 else "INSUFFICIENT_HISTORY",
        )

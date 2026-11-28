"""Tool 4: Budget Analyzer — 100% deterministic SQL + Decimal burn-rate computation."""

from __future__ import annotations

from datetime import UTC, datetime, time
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import BudgetRepository, TransactionRepository
from app.schemas.tools import BudgetAnalyzerInput, BudgetAnalyzerOutput


def _quantize_pct(num: int, den: int) -> Decimal:
    if den <= 0:
        return Decimal("0.00")
    return ((Decimal(num) * Decimal(100)) / Decimal(den)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )


class BudgetAnalyzerTool:
    name = "budget_analyzer"

    def __init__(self, session: AsyncSession) -> None:
        self.budget_repo = BudgetRepository(session)
        self.tx_repo = TransactionRepository(session)

    async def run(self, params: BudgetAnalyzerInput) -> BudgetAnalyzerOutput:
        start_dt = datetime.combine(params.cycle_start, time.min, tzinfo=UTC)
        end_dt = datetime.combine(params.as_of_date, time.max, tzinfo=UTC)

        db_spent = await self.tx_repo.sum_category_spend(
            params.user_id, params.category_id, start_dt, end_dt
        )
        spent_cents = db_spent + (
            0 if params.pending_tx_included_in_db else params.pending_tx_amount_cents
        )

        budget = await self.budget_repo.get_for_category_cycle(
            params.user_id, params.category_id, params.as_of_date
        )

        total_cycle_days = max(1, (params.cycle_end - params.cycle_start).days + 1)
        days_elapsed = max(1, (params.as_of_date - params.cycle_start).days + 1)
        days_remaining = max(0, (params.cycle_end - params.as_of_date).days)
        pct_cycle_elapsed = _quantize_pct(days_elapsed, total_cycle_days)

        if budget is None:
            return BudgetAnalyzerOutput(
                budget_id=None,
                has_budget=False,
                budget_limit_cents=0,
                spent_cents=spent_cents,
                remaining_cents=0,
                pct_consumed=Decimal("0.00"),
                pct_cycle_elapsed=pct_cycle_elapsed,
                days_elapsed=days_elapsed,
                days_remaining=days_remaining,
                total_cycle_days=total_cycle_days,
                pace_ratio=Decimal("1.00"),
            )

        limit_cents = budget.limit_cents
        remaining_cents = limit_cents - spent_cents
        pct_consumed = _quantize_pct(spent_cents, limit_cents)

        if pct_cycle_elapsed > Decimal("0.00"):
            pace_ratio = (pct_consumed / pct_cycle_elapsed).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        else:
            pace_ratio = Decimal("1.00")

        return BudgetAnalyzerOutput(
            budget_id=budget.id,
            has_budget=True,
            budget_limit_cents=limit_cents,
            spent_cents=spent_cents,
            remaining_cents=remaining_cents,
            pct_consumed=pct_consumed,
            pct_cycle_elapsed=pct_cycle_elapsed,
            days_elapsed=days_elapsed,
            days_remaining=days_remaining,
            total_cycle_days=total_cycle_days,
            pace_ratio=pace_ratio,
        )

"""Tool 6: Forecast Engine — deterministic end-of-cycle spending & overrun projection."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from app.schemas.tools import ForecastEngineInput, ForecastEngineOutput


class ForecastEngineTool:
    name = "forecast_engine"

    def run(self, params: ForecastEngineInput) -> ForecastEngineOutput:
        days_elapsed = max(1, params.days_elapsed)
        total_days = max(days_elapsed, params.total_cycle_days)

        linear_daily_rate = Decimal(params.spent_cents) / Decimal(days_elapsed)
        linear_projected = int(
            (linear_daily_rate * Decimal(total_days)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        )

        method: Literal["WEIGHTED_RUN_RATE", "LINEAR_RUN_RATE"]
        if params.rolling_3m_avg_cents and params.rolling_3m_avg_cents > 0:
            # Blend current-cycle pace with 3-month historical baseline to prevent single-spike exaggeration.
            weight_current = min(Decimal("0.80"), Decimal(days_elapsed) / Decimal(total_days))
            weight_hist = Decimal(1) - weight_current
            blended = (
                Decimal(linear_projected) * weight_current
                + Decimal(params.rolling_3m_avg_cents) * weight_hist
            )
            projected_total_cents = int(blended.quantize(Decimal(1), rounding=ROUND_HALF_UP))
            method = "WEIGHTED_RUN_RATE"
        else:
            projected_total_cents = linear_projected
            method = "LINEAR_RUN_RATE"

        if days_elapsed < 5:
            confidence = 0.42
        elif days_elapsed < 12:
            confidence = 0.72
        else:
            confidence = 0.88

        projected_delta_cents: int | None = None
        projected_overrun_pct: Decimal | None = None
        if params.budget_limit_cents and params.budget_limit_cents > 0:
            projected_delta_cents = projected_total_cents - params.budget_limit_cents
            projected_overrun_pct = (
                (Decimal(projected_delta_cents) * Decimal(100))
                / Decimal(params.budget_limit_cents)
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        return ForecastEngineOutput(
            projected_total_cents=projected_total_cents,
            projected_delta_cents=projected_delta_cents,
            projected_overrun_pct=projected_overrun_pct,
            forecast_confidence=confidence,
            forecast_method=method,
        )

"""Tool 7: Risk Detector — 100% deterministic multi-signal financial risk engine."""

from __future__ import annotations

import statistics
from decimal import Decimal

from app.schemas.common import RiskLevel, Severity
from app.schemas.tools import RiskDetectorInput, RiskDetectorOutput, RiskSignal

SENSITIVITY_THRESHOLDS: dict[str, dict[str, float]] = {
    "CONSERVATIVE": {"burn_pct": 85.0, "pace": 1.45, "mom_pct": 40.0, "zscore": 3.0, "mult": 3.5},
    "BALANCED": {"burn_pct": 75.0, "pace": 1.30, "mom_pct": 25.0, "zscore": 2.5, "mult": 2.5},
    "STRICT": {"burn_pct": 65.0, "pace": 1.15, "mom_pct": 15.0, "zscore": 2.0, "mult": 2.0},
}


class RiskDetectorTool:
    name = "risk_detector"

    def run(self, params: RiskDetectorInput) -> RiskDetectorOutput:
        thresh = SENSITIVITY_THRESHOLDS.get(params.sensitivity_profile, SENSITIVITY_THRESHOLDS["BALANCED"])
        signals: list[RiskSignal] = []
        risk_score = 10.0

        b = params.budget_analysis
        t = params.trend_analysis
        f = params.forecast

        # 1. Burn-rate pacing risk (e.g., 82% of Food budget spent with 12 days remaining)
        if b.has_budget and (
            float(b.pct_consumed) >= thresh["burn_pct"] and b.days_remaining >= 5
            or float(b.pace_ratio) >= thresh["pace"] and float(b.pct_consumed) >= 50.0
        ):
            sev = Severity.HIGH if float(b.pct_consumed) >= 80.0 else Severity.MEDIUM
            risk_score += 38.0 if sev == Severity.HIGH else 25.0
            signals.append(
                RiskSignal(
                    signal_code="BUDGET_BURN_PACE",
                    severity=sev,
                    metric_summary=(
                        f"{b.pct_consumed:.0f}% of {params.category_name} budget spent "
                        f"with {b.days_remaining} days remaining (pace {b.pace_ratio}x)."
                    ),
                    evidence={
                        "pct_consumed": str(b.pct_consumed),
                        "days_remaining": b.days_remaining,
                        "pace_ratio": str(b.pace_ratio),
                        "spent_cents": b.spent_cents,
                        "limit_cents": b.budget_limit_cents,
                    },
                )
            )

        # 2. Projected end-of-cycle budget overrun (e.g., ~15% projected overrun)
        if (
            b.has_budget
            and f.projected_overrun_pct is not None
            and f.projected_overrun_pct >= Decimal("5.00")
        ):
            sev = Severity.HIGH if f.projected_overrun_pct >= Decimal("12.00") else Severity.MEDIUM
            risk_score += 24.0
            signals.append(
                RiskSignal(
                    signal_code="PROJECTED_OVERRUN",
                    severity=sev,
                    metric_summary=(
                        f"Projected to exceed {params.category_name} budget by "
                        f"{f.projected_overrun_pct:.0f}% (${f.projected_total_cents / 100:,.2f} vs "
                        f"${b.budget_limit_cents / 100:,.2f})."
                    ),
                    evidence={
                        "projected_total_cents": f.projected_total_cents,
                        "projected_overrun_pct": str(f.projected_overrun_pct),
                        "forecast_method": f.forecast_method,
                        "forecast_confidence": f.forecast_confidence,
                    },
                )
            )

        # 3. Month-over-month category drift (e.g., +43% vs last month)
        if (
            t.baseline_status == "VALID"
            and t.mom_delta_pct is not None
            and float(t.mom_delta_pct) >= thresh["mom_pct"]
            and t.current_period_cents >= 2500
        ):
            sev = Severity.HIGH if float(t.mom_delta_pct) >= 40.0 else Severity.MEDIUM
            risk_score += 22.0
            signals.append(
                RiskSignal(
                    signal_code="CATEGORY_DRIFT_MOM",
                    severity=sev,
                    metric_summary=(
                        f"{params.category_name} expenses increased by {t.mom_delta_pct:.0f}% "
                        f"compared to last month."
                    ),
                    evidence={
                        "mom_delta_pct": str(t.mom_delta_pct),
                        "current_period_cents": t.current_period_cents,
                        "prior_month_same_day_cents": t.prior_month_same_day_cents,
                        "prior_month_full_cents": t.prior_month_full_cents,
                    },
                )
            )

        # 4. Statistical behavioral outlier (z-score when n >= 5, else median multiplier)
        amounts = params.category_tx_amounts_cents
        tx_amt = params.transaction.amount_cents
        if len(amounts) >= 5:
            mean_amt = statistics.mean(amounts)
            stdev_amt = statistics.pstdev(amounts)
            if stdev_amt > 0:
                zscore = (tx_amt - mean_amt) / stdev_amt
                if zscore >= thresh["zscore"] and tx_amt >= 5000:
                    sev = Severity.CRITICAL if zscore >= 4.0 else Severity.HIGH
                    risk_score += 32.0
                    signals.append(
                        RiskSignal(
                            signal_code="BEHAVIORAL_OUTLIER",
                            severity=sev,
                            metric_summary=(
                                f"${tx_amt / 100:,.2f} at {params.canonical_merchant} is "
                                f"{zscore:.1f} standard deviations above your usual {params.category_name} spend "
                                f"(avg ${mean_amt / 100:,.2f})."
                            ),
                            evidence={
                                "tx_amount_cents": tx_amt,
                                "baseline_mean_cents": int(mean_amt),
                                "zscore": round(zscore, 2),
                                "seen_merchant_before": params.seen_merchant_before,
                            },
                        )
                    )
        elif len(amounts) >= 2:
            med = statistics.median(amounts)
            if med > 0 and (tx_amt / med) >= thresh["mult"] and tx_amt >= 5000:
                risk_score += 26.0
                signals.append(
                    RiskSignal(
                        signal_code="BEHAVIORAL_OUTLIER",
                        severity=Severity.HIGH,
                        metric_summary=(
                            f"${tx_amt / 100:,.2f} at {params.canonical_merchant} is "
                            f"{tx_amt / med:.1f}x your typical {params.category_name} median (${med / 100:,.2f})."
                        ),
                        evidence={
                            "tx_amount_cents": tx_amt,
                            "baseline_median_cents": int(med),
                            "multiplier": round(tx_amt / med, 2),
                        },
                    )
                )

        # 5. Dormant subscription check (strictly backed by explicit last_engagement_at signal)
        if params.transaction.is_recurring and params.transaction.last_engagement_at is not None:
            days_inactive = (
                params.transaction.occurred_at - params.transaction.last_engagement_at
            ).days
            if days_inactive >= 90:
                risk_score += 28.0
                signals.append(
                    RiskSignal(
                        signal_code="DORMANT_SUBSCRIPTION",
                        severity=Severity.HIGH,
                        metric_summary=(
                            f"{params.canonical_merchant} (${tx_amt / 100:,.2f}/cycle) has no recorded usage "
                            f"for {days_inactive} days (~{days_inactive // 30} months)."
                        ),
                        evidence={
                            "merchant": params.canonical_merchant,
                            "amount_cents": tx_amt,
                            "days_inactive": days_inactive,
                            "last_engagement_at": params.transaction.last_engagement_at.isoformat(),
                        },
                    )
                )

        bounded_score = min(100.0, round(risk_score, 2))
        if any(s.severity == Severity.CRITICAL for s in signals) or bounded_score >= 85.0:
            level = RiskLevel.CRITICAL
        elif any(s.severity == Severity.HIGH for s in signals) or bounded_score >= 55.0:
            level = RiskLevel.HIGH
        elif signals or bounded_score >= 30.0:
            level = RiskLevel.MEDIUM
        else:
            level = RiskLevel.LOW

        return RiskDetectorOutput(
            risk_level=level,
            risk_score=bounded_score,
            triggered_signals=signals,
            should_recommend=len(signals) > 0,
        )

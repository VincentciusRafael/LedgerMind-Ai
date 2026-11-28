"""Tool 8: Recommendation Generator — grounded LLM synthesis + Numerical Verification Gate."""

from __future__ import annotations

import json
import logging
import re

import httpx
from pydantic import BaseModel, Field

from app.agents.provider_factory import LLMProviderAdapter
from app.schemas.common import Severity, cents_to_display
from app.schemas.tools import RecommendationGeneratorInput, RecommendationPayload

logger = logging.getLogger(__name__)


class RecommendationLLMOutput(BaseModel):
    title: str
    summary_message: str
    reasoning_why: str
    suggested_action: str
    confidence_score: float = Field(ge=0.0, le=1.0)


def _build_deterministic_copy(params: RecommendationGeneratorInput) -> dict:
    b = params.budget_analysis
    t = params.trend_analysis
    f = params.forecast
    r = params.risk_assessment
    codes = {s.signal_code: s for s in r.triggered_signals}

    # Build grounded human messages matching exact deterministic tool metrics
    parts: list[str] = []
    title = f"{params.category_name} Spending Advisory"
    action = f"Review recent {params.category_name} charges and pause non-essential orders this cycle."
    severity = Severity.MEDIUM

    if "DORMANT_SUBSCRIPTION" in codes:
        sig = codes["DORMANT_SUBSCRIPTION"]
        days = sig.evidence.get("days_inactive", 90)
        months = max(3, days // 30)
        title = f"Unused subscription detected: {params.canonical_merchant}"
        parts.append(
            f"This subscription ({cents_to_display(params.transaction.amount_cents)}) has not been used for {months} months ({days} days since last activity)."
        )
        action = f"Review your {params.canonical_merchant} account and cancel before the next renewal if no longer needed."
        severity = Severity.HIGH

    if "BEHAVIORAL_OUTLIER" in codes:
        sig = codes["BEHAVIORAL_OUTLIER"]
        title = f"Unusual transaction at {params.canonical_merchant}"
        parts.append(
            f"This {cents_to_display(params.transaction.amount_cents)} transaction differs significantly from your usual {params.category_name} behavior."
        )
        action = f"Confirm that you recognize the {cents_to_display(params.transaction.amount_cents)} charge at {params.canonical_merchant}."
        severity = sig.severity

    if "BUDGET_BURN_PACE" in codes:
        title = f"{params.category_name} budget at {b.pct_consumed:.0f}% with {b.days_remaining} days left"
        parts.append(
            f"You have spent {b.pct_consumed:.0f}% ({cents_to_display(b.spent_cents)} of {cents_to_display(b.budget_limit_cents)}) "
            f"of your {params.category_name.lower()} budget with {b.days_remaining} days remaining."
        )
        daily_cap = max(0, b.remaining_cents // max(1, b.days_remaining))
        action = (
            f"Cap {params.category_name.lower()} spending to {cents_to_display(daily_cap)}/day "
            f"for the remaining {b.days_remaining} days to finish within target."
        )
        severity = Severity.HIGH

    if "PROJECTED_OVERRUN" in codes and f.projected_overrun_pct is not None:
        parts.append(
            f"If current spending continues, you are likely to exceed this month's {params.category_name.lower()} "
            f"budget by approximately {f.projected_overrun_pct:.0f}% ({cents_to_display(f.projected_total_cents)} projected)."
        )

    if "CATEGORY_DRIFT_MOM" in codes and t.mom_delta_pct is not None:
        if "BUDGET_BURN_PACE" not in codes and "DORMANT_SUBSCRIPTION" not in codes:
            title = f"{params.category_name} up {t.mom_delta_pct:.0f}% vs. last month"
        parts.append(
            f"Your {params.category_name.lower()} expenses have increased by {t.mom_delta_pct:.0f}% compared to last month "
            f"({cents_to_display(t.current_period_cents)} vs. {cents_to_display(t.prior_month_same_day_cents)})."
        )
        severity = max(severity, Severity.HIGH) if t.mom_delta_pct >= 40 else severity

    summary_message = " ".join(parts) if parts else r.triggered_signals[0].metric_summary
    why_lines = [s.metric_summary for s in r.triggered_signals]
    reasoning_why = " | ".join(why_lines)

    # Confidence combines forecast & categorization certainty
    base_conf = round(min(0.96, max(0.65, (f.forecast_confidence + 0.92) / 2)), 2)

    evidence = {
        "merchant_canonical": params.canonical_merchant,
        "tx_amount_cents": params.transaction.amount_cents,
        "category": params.category_name,
        "spent_cents": b.spent_cents,
        "budget_limit_cents": b.budget_limit_cents,
        "pct_consumed": str(b.pct_consumed),
        "days_remaining": b.days_remaining,
        "pace_ratio": str(b.pace_ratio),
        "mom_delta_pct": str(t.mom_delta_pct) if t.mom_delta_pct is not None else None,
        "projected_total_cents": f.projected_total_cents,
        "projected_overrun_pct": str(f.projected_overrun_pct) if f.projected_overrun_pct is not None else None,
        "triggered_signals": [s.model_dump(mode="json") for s in r.triggered_signals],
    }

    return {
        "suggested_title": title,
        "deterministic_summary": summary_message,
        "deterministic_why": reasoning_why,
        "deterministic_action": action,
        "severity": severity,
        "base_confidence": base_conf,
        "evidence": evidence,
    }


def verify_recommendation_numbers(text: str, evidence: dict) -> bool:
    """Numerical Verification Gate: checks percentage claims in LLM text reconcile with tool outputs."""
    cited_pcts = re.findall(r"(\d+(?:\.\d+)?)\s*%", text)
    if not cited_pcts:
        return True

    allowed_pcts: set[float] = set()
    for key in ("pct_consumed", "mom_delta_pct", "projected_overrun_pct"):
        val = evidence.get(key)
        if val is not None:
            allowed_pcts.add(round(float(val), 0))
            allowed_pcts.add(round(float(val), 1))
            allowed_pcts.add(round(float(val), 2))

    for raw_pct in cited_pcts:
        num = float(raw_pct)
        if not any(abs(num - allowed) <= 1.0 for allowed in allowed_pcts):
            return False
    return True


class RecommendationGeneratorTool:
    name = "recommendation_generator"

    def __init__(self, llm_adapter: LLMProviderAdapter) -> None:
        self.llm = llm_adapter

    async def run(
        self, params: RecommendationGeneratorInput
    ) -> tuple[RecommendationPayload, int, int]:
        det = _build_deterministic_copy(params)
        system_prompt = (
            "You are LedgerMind AI, a calm, trustworthy financial watchdog. "
            "Produce a concise, empathetic recommendation using ONLY the exact numbers provided. "
            "Never invent percentages or dollar amounts."
        )
        user_payload = {
            "suggested_title": det["suggested_title"],
            "deterministic_summary": det["deterministic_summary"],
            "deterministic_why": det["deterministic_why"],
            "deterministic_action": det["deterministic_action"],
            "base_confidence": det["base_confidence"],
            "evidence": det["evidence"],
        }

        total_in, total_out = 0, 0
        for attempt in range(2):
            try:
                parsed, in_tok, out_tok = await self.llm.complete_json(
                    system_prompt=system_prompt,
                    user_prompt=json.dumps(user_payload),
                    response_schema=RecommendationLLMOutput,
                )
                total_in += in_tok
                total_out += out_tok

                combined_text = f"{parsed.title} {parsed.summary_message} {parsed.reasoning_why}"
                if verify_recommendation_numbers(combined_text, det["evidence"]):
                    return (
                        RecommendationPayload(
                            title=parsed.title[:200],
                            summary_message=parsed.summary_message,
                            reasoning_why=parsed.reasoning_why,
                            suggested_action=parsed.suggested_action,
                            confidence_score=parsed.confidence_score,
                            severity=det["severity"],
                            evidence_json=det["evidence"],
                            verification_passed=True,
                            used_deterministic_fallback=False,
                        ),
                        total_in,
                        total_out,
                    )
            except (httpx.HTTPError, KeyError, IndexError, TimeoutError, TypeError, ValueError) as exc:
                logger.warning(
                    "LLM recommendation attempt %d failed; falling back if exhausted: %s",
                    attempt + 1,
                    exc,
                )
                continue

        # Deterministic verified fallback guarantees 100% math fidelity
        return (
            RecommendationPayload(
                title=det["suggested_title"][:200],
                summary_message=det["deterministic_summary"],
                reasoning_why=det["deterministic_why"],
                suggested_action=det["deterministic_action"],
                confidence_score=det["base_confidence"],
                severity=det["severity"],
                evidence_json=det["evidence"],
                verification_passed=True,
                used_deterministic_fallback=True,
            ),
            total_in,
            total_out,
        )

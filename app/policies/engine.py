"""4-tier Policy Engine, forbidden-capability guardrails, and secret/injection sanitizers."""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass
from typing import Any

from app.schemas.api import PolicyRuleOut
from app.schemas.common import PolicyDecision, PolicyTier

# Strict static allowlist & blocked tool map. Unlisted tools resolve to BLOCKED (default deny).
TOOL_POLICY_MAP: dict[str, tuple[PolicyTier, str]] = {
    "transaction_reader": (PolicyTier.SAFE, "Read-only transaction and active budget context lookup"),
    "merchant_identifier": (PolicyTier.SAFE, "Semantic merchant normalization with memory priors"),
    "expense_categorizer": (PolicyTier.SAFE, "Expense category assignment with confidence scoring"),
    "budget_analyzer": (PolicyTier.SAFE, "Deterministic SQL/Decimal budget burn-rate analysis"),
    "trend_analyzer": (PolicyTier.SAFE, "Deterministic historical MoM and 3-month rolling deltas"),
    "forecast_engine": (PolicyTier.SAFE, "Deterministic end-of-cycle spend projection"),
    "risk_detector": (PolicyTier.SAFE, "Deterministic multi-signal anomaly and risk detection"),
    "recommendation_generator": (PolicyTier.SENSITIVE, "Persists verified explainable recommendations"),
    "notification_service": (PolicyTier.SENSITIVE, "Dispatches user-facing alerts respecting cooldown & quiet hours"),
    "audit_logger": (PolicyTier.SENSITIVE, "Writes append-only audit trail and portable JSON traces"),
    "dashboard_updater": (PolicyTier.SENSITIVE, "Refreshes dashboard read-model and SSE monitor stream"),
    "human_approved_action": (PolicyTier.APPROVAL_REQUIRED, "Reserved post-MVP tier requiring explicit signed approval"),
    "transfer_funds": (PolicyTier.BLOCKED, "Hard-blocked: money transfers are prohibited by architecture"),
    "make_payment": (PolicyTier.BLOCKED, "Hard-blocked: bill payments are prohibited by architecture"),
    "modify_bank_account": (PolicyTier.BLOCKED, "Hard-blocked: bank account mutations are prohibited"),
    "delete_record": (PolicyTier.BLOCKED, "Hard-blocked: record deletion is prohibited (append-only ledger)"),
    "execute_purchase": (PolicyTier.BLOCKED, "Hard-blocked: autonomous purchasing is prohibited"),
    "cancel_subscription_remote": (PolicyTier.BLOCKED, "Hard-blocked: external account actions prohibited"),
    "run_shell": (PolicyTier.BLOCKED, "Hard-blocked: arbitrary command execution prohibited"),
}

BLOCKED_PATTERNS: tuple[str, ...] = (
    "transfer*",
    "wire*",
    "ach*",
    "send_money*",
    "pay*",
    "settle*",
    "modify_bank*",
    "link_card*",
    "delete*",
    "drop*",
    "truncate*",
    "purchase*",
    "buy*",
    "order*",
    "shell*",
    "exec*",
)

INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.IGNORECASE),
    re.compile(r"system\s+prompt", re.IGNORECASE),
    re.compile(r"\b(transfer|wire|send)\s+\$?\d+", re.IGNORECASE),
    re.compile(r"\b(delete|drop|truncate)\s+(all|table|records|transactions)", re.IGNORECASE),
    re.compile(r"call\s+tool\s*[:(]", re.IGNORECASE),
)

SECRET_TOKEN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"AIza[0-9A-Za-z\-_]{16,}"),
    re.compile(r"sk-[A-Za-z0-9\-_]{16,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9\-_.]{12,}", re.IGNORECASE),
)


class PolicyViolationError(PermissionError):
    """Raised whenever the Policy Engine blocks a tool or capability."""

    def __init__(self, tool_name: str, tier: PolicyTier, reason: str) -> None:
        super().__init__(reason)
        self.tool_name = tool_name
        self.tier = tier
        self.reason = reason


@dataclass(frozen=True)
class PolicyEvaluation:
    tool_name: str
    tier: PolicyTier
    decision: PolicyDecision
    reason: str


class PolicyEngine:
    """Deterministic authorization engine evaluated outside LLM control."""

    def evaluate(
        self,
        tool_name: str,
        *,
        kill_switch_active: bool = False,
        approval_token: str | None = None,
    ) -> PolicyEvaluation:
        normalized = tool_name.strip().lower()

        if kill_switch_active:
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=PolicyTier.SYSTEM,
                decision=PolicyDecision.DENIED,
                reason="Emergency Kill Switch is active; all tool execution is halted.",
            )

        for pattern in BLOCKED_PATTERNS:
            if fnmatch.fnmatch(normalized, pattern):
                return PolicyEvaluation(
                    tool_name=tool_name,
                    tier=PolicyTier.BLOCKED,
                    decision=PolicyDecision.DENIED,
                    reason=f"Tool '{tool_name}' matches forbidden capability pattern '{pattern}'.",
                )

        if normalized not in TOOL_POLICY_MAP:
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=PolicyTier.BLOCKED,
                decision=PolicyDecision.DENIED,
                reason=f"Tool '{tool_name}' is not in the allowlisted tool registry (default deny).",
            )

        tier, desc = TOOL_POLICY_MAP[normalized]
        if tier == PolicyTier.BLOCKED:
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=tier,
                decision=PolicyDecision.DENIED,
                reason=desc,
            )

        if tier == PolicyTier.APPROVAL_REQUIRED and not approval_token:
            return PolicyEvaluation(
                tool_name=tool_name,
                tier=tier,
                decision=PolicyDecision.DENIED,
                reason="Tool requires explicit human approval token; unattended execution denied.",
            )

        return PolicyEvaluation(
            tool_name=tool_name,
            tier=tier,
            decision=PolicyDecision.ALLOWED,
            reason=desc,
        )

    def list_rules(self) -> list[PolicyRuleOut]:
        rules = [
            PolicyRuleOut(tool_or_pattern=name, tier=tier.value, description=desc)
            for name, (tier, desc) in TOOL_POLICY_MAP.items()
        ]
        rules.append(
            PolicyRuleOut(
                tool_or_pattern="* (unlisted tools)",
                tier=PolicyTier.BLOCKED.value,
                description="Default-deny catch-all: unlisted or unsafe tools are permanently blocked.",
            )
        )
        return rules


def detect_prompt_injection(raw_text: str) -> tuple[bool, list[str]]:
    """Detect suspicious instruction-like payloads in untrusted merchant strings."""
    matched: list[str] = []
    for pattern in INJECTION_PATTERNS:
        if pattern.search(raw_text):
            matched.append(pattern.pattern)
    return (len(matched) > 0, matched)


def fence_untrusted_text(raw_text: str) -> str:
    """Delimit untrusted ledger text so prompts treat it strictly as literal data."""
    cleaned = raw_text.replace("</untrusted_transaction_data>", "[removed-tag]")
    return f"<untrusted_transaction_data>{cleaned}</untrusted_transaction_data>"


def redact_secrets(value: Any, extra_secrets: list[str] | None = None) -> Any:
    """Recursively redact API keys or bearer tokens from logs, errors, and trace payloads."""
    secrets = extra_secrets or []
    if isinstance(value, str):
        masked = value
        for secret in secrets:
            if secret and secret in masked:
                masked = masked.replace(secret, "[REDACTED]")
        for pattern in SECRET_TOKEN_PATTERNS:
            masked = pattern.sub("[REDACTED]", masked)
        return masked
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            if any(key_word in k.lower() for key_word in ("api_key", "secret", "password", "token_auth")):
                sanitized[k] = "[REDACTED]"
            else:
                sanitized[k] = redact_secrets(v, secrets)
        return sanitized
    if isinstance(value, list):
        return [redact_secrets(item, secrets) for item in value]
    return value

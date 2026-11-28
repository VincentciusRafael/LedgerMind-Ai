"""Shared enumerations, money formatting, and standard error schemas."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class WorkflowState(StrEnum):
    IDLE = "Idle"
    TRIGGERED = "Triggered"
    OBSERVING = "Observing"
    REASONING = "Reasoning"
    TOOL_SELECTION = "Tool Selection"
    TOOL_EXECUTION = "Tool Execution"
    VERIFICATION = "Verification"
    RECOMMENDATION = "Recommendation"
    REPORTING = "Reporting"
    COMPLETED = "Completed"
    ARCHIVED = "Archived"
    CANCELLED = "Cancelled"
    FAILED = "Failed"


class PolicyTier(StrEnum):
    SAFE = "SAFE"
    SENSITIVE = "SENSITIVE"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    BLOCKED = "BLOCKED"
    SYSTEM = "SYSTEM"


class PolicyDecision(StrEnum):
    ALLOWED = "ALLOWED"
    DENIED = "DENIED"
    NA = "N/A"


class RiskLevel(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class ProcessingStatus(StrEnum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class Severity(StrEnum):
    INFO = "INFO"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class ErrorResponse(BaseModel):
    error_code: str
    message: str
    details: dict[str, Any] | None = None
    request_id: str
    timestamp: datetime


def cents_to_display(amount_cents: int, currency: str = "USD") -> str:
    """Format integer minor units as human-readable currency string."""
    sign = "-" if amount_cents < 0 else ""
    abs_cents = abs(amount_cents)
    symbol = "$" if currency == "USD" else f"{currency} "
    return f"{sign}{symbol}{abs_cents / 100:,.2f}"


class HealthResponse(BaseModel):
    status: str = Field(examples=["ok"])
    database_ok: bool
    operational_mode: str
    llm_provider: str
    llm_model: str

"""Antigravity SDK runtime adapter, scoped sessions, and persistent episodic memory."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.schemas.tools import MerchantPrior

# Optional native Google Antigravity SDK detection
try:
    from google.antigravity import Agent as AntigravityNativeAgent  # type: ignore
    HAS_NATIVE_ANTIGRAVITY = True
except ImportError:
    AntigravityNativeAgent = None
    HAS_NATIVE_ANTIGRAVITY = False


@dataclass
class AgentSession:
    """Scoped session isolating one transaction run's working state and context."""

    session_id: str
    run_id: uuid.UUID
    user_id: uuid.UUID
    trigger_tx_id: uuid.UUID
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    metadata: dict[str, Any] = field(default_factory=dict)


class AntigravityMemoryStore:
    """Bounded per-user episodic memory for merchant priors and alert cooldowns."""

    def __init__(self, max_priors_per_user: int = 100) -> None:
        self.max_priors_per_user = max_priors_per_user
        self._merchant_priors: dict[uuid.UUID, dict[str, MerchantPrior]] = {}
        self._cooldowns: dict[tuple[uuid.UUID, str], datetime] = {}

    def get_merchant_priors(self, user_id: uuid.UUID, limit: int = 10) -> list[MerchantPrior]:
        priors = list(self._merchant_priors.get(user_id, {}).values())
        return priors[:limit]

    def remember_merchant(
        self,
        user_id: uuid.UUID,
        *,
        raw_pattern: str,
        canonical_merchant: str,
        category_id: uuid.UUID | None,
        is_multi_category: bool = False,
    ) -> None:
        if is_multi_category:
            # Never hard-pin multi-department stores like Amazon/Target to one category.
            return
        bucket = self._merchant_priors.setdefault(user_id, {})
        key = raw_pattern.strip().lower()
        if len(bucket) >= self.max_priors_per_user and key not in bucket:
            oldest_key = next(iter(bucket))
            bucket.pop(oldest_key, None)
        bucket[key] = MerchantPrior(
            merchant_raw_pattern=key,
            canonical_merchant=canonical_merchant,
            category_id=category_id,
            is_multi_category=False,
        )

    def can_notify(
        self,
        user_id: uuid.UUID,
        signal_key: str,
        occurred_at: datetime,
        cooldown_hours: int = 24,
    ) -> tuple[bool, str | None]:
        last_sent = self._cooldowns.get((user_id, signal_key))
        if last_sent is None:
            return True, None
        delta_hours = (occurred_at - last_sent).total_seconds() / 3600.0
        if 0.0 <= delta_hours < cooldown_hours:
            return False, f"Suppressed by {cooldown_hours}h cooldown for '{signal_key}'."
        return True, None

    def record_notification_sent(
        self, user_id: uuid.UUID, signal_key: str, occurred_at: datetime
    ) -> None:
        self._cooldowns[(user_id, signal_key)] = occurred_at

    def clear_user_memory(self, user_id: uuid.UUID) -> None:
        self._merchant_priors.pop(user_id, None)
        keys = [k for k in self._cooldowns if k[0] == user_id]
        for k in keys:
            self._cooldowns.pop(k, None)


class AntigravityRuntimeAdapter:
    """Thin coordination wrapper anchoring LedgerMind around Antigravity primitives."""

    def __init__(self, agent_id: str) -> None:
        self.agent_id = agent_id
        self.native_sdk_detected = HAS_NATIVE_ANTIGRAVITY
        self.memory = AntigravityMemoryStore()

    def create_session(
        self, *, run_id: uuid.UUID, user_id: uuid.UUID, trigger_tx_id: uuid.UUID
    ) -> AgentSession:
        return AgentSession(
            session_id=f"user:{user_id}:tx:{trigger_tx_id}:run:{run_id}",
            run_id=run_id,
            user_id=user_id,
            trigger_tx_id=trigger_tx_id,
        )

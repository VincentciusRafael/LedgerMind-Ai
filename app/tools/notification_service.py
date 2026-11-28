"""Tool 9: Notification Service — cooldown, quiet-hours, and severity-gated alerting."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.runtime import AntigravityMemoryStore
from app.models.entities import Notification
from app.repositories import NotificationRepository, UserRepository
from app.schemas.common import RiskLevel
from app.schemas.tools import NotificationServiceInput, NotificationServiceOutput


def _in_quiet_hours(hour: int, start_hour: int, end_hour: int) -> bool:
    if start_hour == end_hour:
        return False
    if start_hour < end_hour:
        return start_hour <= hour < end_hour
    return hour >= start_hour or hour < end_hour


class NotificationServiceTool:
    name = "notification_service"

    def __init__(self, session: AsyncSession, memory: AntigravityMemoryStore) -> None:
        self.notif_repo = NotificationRepository(session)
        self.user_repo = UserRepository(session)
        self.memory = memory

    async def run(self, params: NotificationServiceInput) -> NotificationServiceOutput:
        if params.risk_level == RiskLevel.LOW:
            return NotificationServiceOutput(
                notification_id=None,
                delivery_status="SKIPPED_LOW_RISK",
                suppression_reason="Routine low-risk transaction logged silently.",
            )

        user = await self.user_repo.get_by_id(params.user_id)
        prefs = (user.notification_prefs_json if user else {}) or {}
        quiet_enabled = bool(prefs.get("quiet_hours_enabled", False))
        quiet_start = int(prefs.get("quiet_hours_start", 22))
        quiet_end = int(prefs.get("quiet_hours_end", 8))

        signal_key = "|".join(sorted(params.signal_codes)) or "GENERAL_RISK"
        allowed, cooldown_reason = self.memory.can_notify(
            params.user_id, signal_key, params.occurred_at, cooldown_hours=12
        )
        if not allowed and params.risk_level != RiskLevel.CRITICAL:
            notif = await self.notif_repo.create(
                Notification(
                    user_id=params.user_id,
                    recommendation_id=params.recommendation_id,
                    channel="IN_APP",
                    delivery_status="SUPPRESSED_COOLDOWN",
                    suppression_reason=cooldown_reason,
                    title=params.title,
                    body=params.message,
                    is_read=True,
                    sent_at=None,
                )
            )
            return NotificationServiceOutput(
                notification_id=notif.id,
                delivery_status="SUPPRESSED_COOLDOWN",
                suppression_reason=cooldown_reason,
            )

        if (
            quiet_enabled
            and not params.bypass_quiet_hours
            and params.risk_level != RiskLevel.CRITICAL
            and _in_quiet_hours(params.occurred_at.astimezone(UTC).hour, quiet_start, quiet_end)
        ):
            notif = await self.notif_repo.create(
                Notification(
                    user_id=params.user_id,
                    recommendation_id=params.recommendation_id,
                    channel="IN_APP",
                    delivery_status="DEFERRED_QUIET_HOURS",
                    suppression_reason="Deferred during configured quiet hours.",
                    title=params.title,
                    body=params.message,
                    is_read=False,
                    sent_at=None,
                )
            )
            return NotificationServiceOutput(
                notification_id=notif.id,
                delivery_status="DEFERRED_QUIET_HOURS",
                suppression_reason="Deferred during configured quiet hours.",
            )

        now = datetime.now(UTC)
        notif = await self.notif_repo.create(
            Notification(
                user_id=params.user_id,
                recommendation_id=params.recommendation_id,
                channel="IN_APP",
                delivery_status="DELIVERED",
                suppression_reason=None,
                title=params.title,
                body=params.message,
                is_read=False,
                sent_at=now,
            )
        )
        self.memory.record_notification_sent(params.user_id, signal_key, params.occurred_at)
        return NotificationServiceOutput(
            notification_id=notif.id,
            delivery_status="DELIVERED",
            suppression_reason=None,
        )

"""Repositories for agent runs, analyses, recommendations, notifications, audit logs, and system events."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import (
    AgentRun,
    AnalysisResult,
    AuditLog,
    Notification,
    Recommendation,
    SystemEvent,
)

TERMINAL_STATES = {"Completed", "Archived", "Cancelled", "Failed"}


class AgentRunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, run: AgentRun) -> AgentRun:
        self.session.add(run)
        await self.session.flush()
        return run

    async def get_by_id(self, run_id: uuid.UUID) -> AgentRun | None:
        return await self.session.get(AgentRun, run_id)

    async def get_latest_for_tx(self, tx_id: uuid.UUID) -> AgentRun | None:
        result = await self.session.execute(
            select(AgentRun)
            .where(AgentRun.trigger_tx_id == tx_id)
            .order_by(AgentRun.attempt_no.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def next_attempt_number(self, tx_id: uuid.UUID) -> int:
        result = await self.session.execute(
            select(func.coalesce(func.max(AgentRun.attempt_no), 0)).where(
                AgentRun.trigger_tx_id == tx_id
            )
        )
        return int(result.scalar_one()) + 1

    async def list_recent(
        self,
        user_id: uuid.UUID,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[AgentRun]:
        stmt = select(AgentRun).where(AgentRun.user_id == user_id)
        if status:
            stmt = stmt.where(AgentRun.current_state == status)
        stmt = stmt.order_by(AgentRun.started_at.desc()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_non_terminal(self) -> list[AgentRun]:
        result = await self.session.execute(
            select(AgentRun).where(AgentRun.current_state.notin_(TERMINAL_STATES))
        )
        return list(result.scalars().all())


class AnalysisRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, item: AnalysisResult) -> AnalysisResult:
        self.session.add(item)
        await self.session.flush()
        return item

    async def get_latest_for_run(self, run_id: uuid.UUID) -> AnalysisResult | None:
        result = await self.session.execute(
            select(AnalysisResult)
            .where(AnalysisResult.run_id == run_id)
            .order_by(AnalysisResult.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def get_latest_for_user(self, user_id: uuid.UUID) -> AnalysisResult | None:
        result = await self.session.execute(
            select(AnalysisResult)
            .where(AnalysisResult.user_id == user_id)
            .order_by(AnalysisResult.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()


class RecommendationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, rec: Recommendation) -> Recommendation:
        self.session.add(rec)
        await self.session.flush()
        return rec

    async def get_by_id(self, rec_id: uuid.UUID) -> Recommendation | None:
        return await self.session.get(Recommendation, rec_id)

    async def get_for_run(self, run_id: uuid.UUID) -> Recommendation | None:
        result = await self.session.execute(
            select(Recommendation).where(Recommendation.run_id == run_id).limit(1)
        )
        return result.scalar_one_or_none()

    async def list_for_user(
        self,
        user_id: uuid.UUID,
        *,
        severity: str | None = None,
        feedback_status: str | None = None,
        limit: int = 50,
    ) -> list[Recommendation]:
        stmt = select(Recommendation).where(Recommendation.user_id == user_id)
        if severity:
            stmt = stmt.where(Recommendation.severity == severity)
        if feedback_status:
            stmt = stmt.where(Recommendation.user_feedback_status == feedback_status)
        stmt = stmt.order_by(Recommendation.created_at.desc()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())


class NotificationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, notif: Notification) -> Notification:
        self.session.add(notif)
        await self.session.flush()
        return notif

    async def get_by_id(self, notif_id: uuid.UUID) -> Notification | None:
        return await self.session.get(Notification, notif_id)

    async def list_for_user(self, user_id: uuid.UUID, limit: int = 50) -> list[Notification]:
        result = await self.session.execute(
            select(Notification)
            .where(Notification.user_id == user_id)
            .order_by(Notification.created_at.desc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def count_unread(self, user_id: uuid.UUID) -> int:
        result = await self.session.execute(
            select(func.count(Notification.id)).where(
                Notification.user_id == user_id,
                Notification.is_read.is_(False),
                Notification.delivery_status == "DELIVERED",
            )
        )
        return int(result.scalar_one())


class AuditRepository:
    """Strictly append-only audit log repository (no update/delete methods permitted)."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def append(self, entry: AuditLog) -> AuditLog:
        self.session.add(entry)
        await self.session.flush()
        return entry

    async def append_batch(self, entries: list[AuditLog]) -> list[AuditLog]:
        self.session.add_all(entries)
        await self.session.flush()
        return entries

    async def list_for_run(self, run_id: uuid.UUID) -> list[AuditLog]:
        result = await self.session.execute(
            select(AuditLog)
            .where(AuditLog.run_id == run_id)
            .order_by(AuditLog.step_index.asc())
        )
        return list(result.scalars().all())

    async def count_policy_blocks(self) -> int:
        result = await self.session.execute(
            select(func.count(AuditLog.id)).where(AuditLog.policy_decision == "DENIED")
        )
        return int(result.scalar_one())


class SystemEventRepository:
    """Append-only system & security event repository."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def append(
        self,
        *,
        event_type: str,
        severity: str,
        source_component: str,
        message: str,
        user_id: uuid.UUID | None = None,
        run_id: uuid.UUID | None = None,
        details_json: dict | None = None,
    ) -> SystemEvent:
        evt = SystemEvent(
            user_id=user_id,
            run_id=run_id,
            event_type=event_type,
            severity=severity,
            source_component=source_component,
            message=message,
            details_json=details_json or {},
            created_at=datetime.now(UTC),
        )
        self.session.add(evt)
        await self.session.flush()
        return evt

    async def list_recent(
        self, severity: str | None = None, limit: int = 100
    ) -> list[SystemEvent]:
        stmt = select(SystemEvent)
        if severity:
            stmt = stmt.where(SystemEvent.severity == severity)
        stmt = stmt.order_by(SystemEvent.created_at.desc()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

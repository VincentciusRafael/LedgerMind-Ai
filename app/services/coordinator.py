"""Core application coordinator: event queue, ingestion, Kill Switch, startup recovery & seeding."""

from __future__ import annotations

import asyncio
import calendar
import logging
import uuid
from datetime import UTC, date, datetime

from sqlalchemy.exc import SQLAlchemyError

from app.agents import AntigravityRuntimeAdapter, create_llm_adapter
from app.config import Settings
from app.database.session import DatabaseManager
from app.hooks import LifecycleHooks
from app.models.entities import Category, Transaction, User
from app.monitoring import MonitorCollector
from app.policies import PolicyEngine
from app.repositories import (
    AgentRunRepository,
    BudgetRepository,
    CategoryRepository,
    SystemEventRepository,
    TransactionRepository,
    UserRepository,
)
from app.schemas.api import (
    KillSwitchStatusResponse,
    TransactionCreateRequest,
    TransactionIngestResponse,
)
from app.schemas.common import ProcessingStatus, WorkflowState
from app.workflows import AutonomousTransactionWorkflow

logger = logging.getLogger(__name__)

DEFAULT_CATEGORIES: list[tuple[str, str, int, bool]] = [
    ("Food & Dining", "food-dining", 60000, False),
    ("Transportation", "transportation", 22000, False),
    ("Subscriptions", "subscriptions", 15000, False),
    ("Shopping", "shopping", 35000, False),
    ("Utilities", "utilities", 18000, False),
    ("Entertainment", "entertainment", 12000, False),
    ("Uncategorized", "uncategorized", 10000, True),
]


class LedgerMindCoordinator:
    """Manages background autonomous execution, per-user serialization, and Kill Switch."""

    def __init__(self, settings: Settings, db_manager: DatabaseManager) -> None:
        self.settings = settings
        self.db_manager = db_manager
        self.policy_engine = PolicyEngine()
        self.runtime = AntigravityRuntimeAdapter(agent_id=settings.agent_id)
        self.llm_adapter = create_llm_adapter(settings)
        self.monitor = MonitorCollector()

        self._queue: asyncio.Queue[tuple[uuid.UUID, uuid.UUID]] = asyncio.Queue()
        self._worker_task: asyncio.Task[None] | None = None
        self._active_run_task: asyncio.Task[None] | None = None
        self._user_locks: dict[uuid.UUID, asyncio.Lock] = {}
        self._kill_switch_active: bool = False
        self._default_user_id: uuid.UUID | None = None

    @property
    def kill_switch_active(self) -> bool:
        return self._kill_switch_active

    @property
    def operational_mode(self) -> str:
        return "SAFE_HALTED" if self._kill_switch_active else "ACTIVE"

    def _get_user_lock(self, user_id: uuid.UUID) -> asyncio.Lock:
        return self._user_locks.setdefault(user_id, asyncio.Lock())

    async def startup(self) -> None:
        """Initialize DB, recover orphans, restore kill-switch state, seed demo user, and start worker."""
        await self.db_manager.create_tables()

        async with self.db_manager.session_factory() as session:
            user_repo = UserRepository(session)
            run_repo = AgentRunRepository(session)
            tx_repo = TransactionRepository(session)
            event_repo = SystemEventRepository(session)

            # 1. Orphan run recovery sweep
            orphans = await run_repo.list_non_terminal()
            for orphan in orphans:
                orphan.current_state = WorkflowState.FAILED.value
                orphan.error_summary = "Recovered orphaned non-terminal run on startup."
                orphan.completed_at = datetime.now(UTC)
                tx = await tx_repo.get_by_id(orphan.trigger_tx_id)
                if tx is not None and tx.processing_status == ProcessingStatus.PROCESSING.value:
                    tx.processing_status = ProcessingStatus.PENDING.value
                await event_repo.append(
                    event_type="RECOVERY_ON_STARTUP",
                    severity="WARNING",
                    source_component="coordinator",
                    user_id=orphan.user_id,
                    run_id=orphan.id,
                    message="Recovered interrupted agent run after ungraceful shutdown.",
                )

            # 2. Load or seed default demo user (Maya Lin)
            user = await user_repo.get_default_user()
            if user is None and self.settings.demo_seed_on_startup:
                user = await self._seed_default_user_and_budgets(session)
            if user is not None:
                self._default_user_id = user.id
                self._kill_switch_active = bool(user.kill_switch_active)

            await session.commit()

        self._worker_task = asyncio.create_task(self._worker_loop(), name="ledgermind-worker")

    async def shutdown(self) -> None:
        if self._active_run_task and not self._active_run_task.done():
            self._active_run_task.cancel()
            try:
                await asyncio.wait_for(self._active_run_task, timeout=2.0)
            except (TimeoutError, asyncio.CancelledError):
                pass
        if self._worker_task and not self._worker_task.done():
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass

    async def get_default_user_id(self) -> uuid.UUID:
        if self._default_user_id is not None:
            return self._default_user_id
        async with self.db_manager.session_factory() as session:
            user = await UserRepository(session).get_default_user()
            if user is None:
                user = await self._seed_default_user_and_budgets(session)
                await session.commit()
            self._default_user_id = user.id
            return user.id

    async def _seed_default_user_and_budgets(self, session) -> User:
        user_repo = UserRepository(session)
        cat_repo = CategoryRepository(session)
        budget_repo = BudgetRepository(session)

        user = await user_repo.create(
            User(
                email="maya.lin@ledgermind.demo",
                display_name="Maya Lin",
                currency="USD",
                timezone="UTC",
                sensitivity_profile=self.settings.default_sensitivity,
                kill_switch_active=False,
                notification_prefs_json={
                    "quiet_hours_enabled": False,
                    "quiet_hours_start": 22,
                    "quiet_hours_end": 8,
                    "bypass_quiet_hours_demo": self.settings.bypass_quiet_hours_in_demo,
                },
            )
        )

        today = datetime.now(UTC).date()
        cycle_start = date(today.year, today.month, 1)
        cycle_end = date(today.year, today.month, calendar.monthrange(today.year, today.month)[1])

        for name, slug, limit_cents, is_default in DEFAULT_CATEGORIES:
            cat = await cat_repo.create(
                Category(
                    user_id=user.id,
                    name=name,
                    slug=slug,
                    is_system_default=is_default,
                )
            )
            if not is_default:
                await budget_repo.upsert(
                    user_id=user.id,
                    category_id=cat.id,
                    cycle_start=cycle_start,
                    cycle_end=cycle_end,
                    limit_cents=limit_cents,
                )
        return user

    async def ingest_transaction(
        self, req: TransactionCreateRequest, *, user_id: uuid.UUID | None = None
    ) -> TransactionIngestResponse:
        uid = user_id or await self.get_default_user_id()

        async with self.db_manager.session_factory() as session:
            tx_repo = TransactionRepository(session)
            existing = await tx_repo.get_by_external_id(uid, req.external_tx_id)
            if existing is not None:
                return TransactionIngestResponse(
                    tx_id=existing.id,
                    external_tx_id=existing.external_tx_id,
                    processing_status=ProcessingStatus(existing.processing_status),
                    run_queued=False,
                    idempotent_replay=True,
                    halted=self._kill_switch_active,
                )

            initial_status = (
                ProcessingStatus.CANCELLED.value
                if self._kill_switch_active
                else ProcessingStatus.PENDING.value
            )
            tx = await tx_repo.create(
                Transaction(
                    user_id=uid,
                    external_tx_id=req.external_tx_id,
                    amount_cents=req.amount_cents,
                    currency=req.currency.upper(),
                    merchant_raw=req.merchant_raw,
                    is_recurring=req.is_recurring,
                    processing_status=initial_status,
                    occurred_at=req.occurred_at,
                    last_engagement_at=req.last_engagement_at,
                    metadata_json=req.metadata_json,
                )
            )
            await session.commit()

        if self._kill_switch_active:
            return TransactionIngestResponse(
                tx_id=tx.id,
                external_tx_id=tx.external_tx_id,
                processing_status=ProcessingStatus.CANCELLED,
                run_queued=False,
                idempotent_replay=False,
                halted=True,
            )

        await self._queue.put((uid, tx.id))
        self.monitor.queue_depth = self._queue.qsize()
        return TransactionIngestResponse(
            tx_id=tx.id,
            external_tx_id=tx.external_tx_id,
            processing_status=ProcessingStatus.PENDING,
            run_queued=True,
            idempotent_replay=False,
            halted=False,
        )

    async def _worker_loop(self) -> None:
        while True:
            user_id, tx_id = await self._queue.get()
            self.monitor.queue_depth = self._queue.qsize()
            try:
                if self._kill_switch_active:
                    await self._mark_tx_cancelled(tx_id)
                    continue

                lock = self._get_user_lock(user_id)
                async with lock:
                    if self._kill_switch_active:
                        await self._mark_tx_cancelled(tx_id)
                        continue
                    self._active_run_task = asyncio.current_task()
                    await self._execute_single(user_id, tx_id)
            except asyncio.CancelledError:
                if not self._kill_switch_active:
                    raise
                # Worker task itself stays alive in SAFE_HALTED mode if cancelled via inner task wrapper;
                # note we isolate run execution in a child task below so worker survives Kill Switch.
            except (SQLAlchemyError, OSError, RuntimeError, TimeoutError, ValueError):
                logger.exception("Unhandled error processing transaction %s in worker loop", tx_id)
            finally:
                self._active_run_task = None
                self._queue.task_done()
                self.monitor.queue_depth = self._queue.qsize()

    async def _execute_single(self, user_id: uuid.UUID, tx_id: uuid.UUID) -> None:
        """Run workflow inside a dedicated cancellable child task so Kill Switch never kills the worker loop."""
        async def _inner() -> None:
            async with self.db_manager.session_factory() as session:
                hooks = LifecycleHooks(
                    policy_engine=self.policy_engine,
                    is_kill_switch_active=lambda: self._kill_switch_active,
                    on_monitor_event=self.monitor.broadcast_event,
                    on_security_event=None,
                )
                workflow = AutonomousTransactionWorkflow(
                    session=session,
                    settings=self.settings,
                    runtime=self.runtime,
                    llm_adapter=self.llm_adapter,
                    hooks=hooks,
                    monitor=self.monitor,
                )
                await workflow.execute(user_id=user_id, transaction_id=tx_id)

        child = asyncio.create_task(_inner(), name=f"run-{tx_id}")
        self._active_run_task = child
        try:
            await child
        except asyncio.CancelledError:
            # Child task cancellation already handled inside workflow.execute()
            pass

    async def _mark_tx_cancelled(self, tx_id: uuid.UUID) -> None:
        async with self.db_manager.session_factory() as session:
            tx = await TransactionRepository(session).get_by_id(tx_id)
            if tx is not None and tx.processing_status in {
                ProcessingStatus.PENDING.value,
                ProcessingStatus.PROCESSING.value,
            }:
                tx.processing_status = ProcessingStatus.CANCELLED.value
            await session.commit()

    async def activate_kill_switch(self, reason: str) -> KillSwitchStatusResponse:
        """Immediately halt active workflow, cancel all queued tasks, persist halt & log cancellation."""
        self._kill_switch_active = True
        cancelled_run_ids: list[uuid.UUID] = []

        # 1. Cancel active child task immediately
        if self._active_run_task is not None and not self._active_run_task.done():
            self._active_run_task.cancel()
            try:
                await asyncio.wait_for(self._active_run_task, timeout=0.8)
            except (TimeoutError, asyncio.CancelledError):
                pass

        # 2. Drain queued transactions and mark CANCELLED
        cancelled_tx_ids: list[uuid.UUID] = []
        while not self._queue.empty():
            try:
                _, queued_tx_id = self._queue.get_nowait()
                cancelled_tx_ids.append(queued_tx_id)
                self._queue.task_done()
            except asyncio.QueueEmpty:
                break
        self.monitor.queue_depth = 0

        uid = await self.get_default_user_id()
        async with self.db_manager.session_factory() as session:
            await UserRepository(session).set_kill_switch(uid, True)
            tx_repo = TransactionRepository(session)
            run_repo = AgentRunRepository(session)

            for q_tx_id in cancelled_tx_ids:
                tx = await tx_repo.get_by_id(q_tx_id)
                if tx is not None:
                    tx.processing_status = ProcessingStatus.CANCELLED.value

            non_terminal = await run_repo.list_non_terminal()
            for r in non_terminal:
                r.current_state = WorkflowState.CANCELLED.value
                r.completed_at = datetime.now(UTC)
                cancelled_run_ids.append(r.id)

            await SystemEventRepository(session).append(
                event_type="KILL_SWITCH_ACTIVATED",
                severity="CRITICAL",
                source_component="kill_switch",
                user_id=uid,
                message=f"Emergency Kill Switch activated: {reason}",
                details_json={
                    "reason": reason,
                    "cancelled_queue_count": len(cancelled_tx_ids),
                    "cancelled_run_ids": [str(x) for x in cancelled_run_ids],
                },
            )
            await session.commit()

        await self.monitor.broadcast_event(
            {
                "event_type": "kill_switch.activated",
                "workflow_state": "Cancelled",
                "tool_name": None,
                "severity": "CRITICAL",
                "message": f"EMERGENCY STOP: {reason} (cancelled {len(cancelled_tx_ids)} queued tasks)",
            }
        )

        return KillSwitchStatusResponse(
            operational_mode=self.operational_mode,
            kill_switch_active=True,
            cancelled_run_ids=cancelled_run_ids,
            cancelled_queue_count=len(cancelled_tx_ids),
            message=f"All workflows halted safely. {len(cancelled_tx_ids)} queued transactions cancelled.",
        )

    async def resume_from_kill_switch(
        self, *, operator_note: str, requeue_cancelled_txs: bool = False
    ) -> KillSwitchStatusResponse:
        uid = await self.get_default_user_id()
        requeued = 0
        async with self.db_manager.session_factory() as session:
            await UserRepository(session).set_kill_switch(uid, False)
            tx_repo = TransactionRepository(session)
            to_requeue: list[uuid.UUID] = []
            if requeue_cancelled_txs:
                cancelled = await tx_repo.list_by_status(uid, ProcessingStatus.CANCELLED.value)
                for tx in cancelled:
                    tx.processing_status = ProcessingStatus.PENDING.value
                    to_requeue.append(tx.id)

            await SystemEventRepository(session).append(
                event_type="KILL_SWITCH_RESUMED",
                severity="INFO",
                source_component="kill_switch",
                user_id=uid,
                message=f"Agent resumed by operator: {operator_note}",
                details_json={"requeued_count": len(to_requeue)},
            )
            await session.commit()

        self._kill_switch_active = False
        for tx_id in to_requeue:
            await self._queue.put((uid, tx_id))
            requeued += 1
        self.monitor.queue_depth = self._queue.qsize()

        await self.monitor.broadcast_event(
            {
                "event_type": "kill_switch.resumed",
                "workflow_state": "Idle",
                "tool_name": None,
                "severity": "INFO",
                "message": f"Agent resumed watching ({requeued} cancelled transactions re-queued).",
            }
        )

        return KillSwitchStatusResponse(
            operational_mode=self.operational_mode,
            kill_switch_active=False,
            requeued_count=requeued,
            message=f"Agent resumed. Re-queued {requeued} transactions.",
        )

    async def wait_until_idle(self, timeout_sec: float = 10.0) -> None:
        """Helper for deterministic tests and demo verification."""
        await asyncio.wait_for(self._queue.join(), timeout=timeout_sec)

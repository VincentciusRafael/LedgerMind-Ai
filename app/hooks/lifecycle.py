"""Antigravity-aligned lifecycle hooks: Before/After Tool, Retry, Failure, Completion, Cancellation."""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.policies.engine import PolicyEngine, PolicyViolationError, redact_secrets
from app.schemas.common import PolicyDecision, PolicyTier, WorkflowState
from app.schemas.tools import AuditStepRecord


@dataclass
class RunHookContext:
    """Mutable per-run telemetry and step buffer shared across lifecycle hooks."""

    run_id: uuid.UUID
    user_id: uuid.UUID
    agent_id: str
    trigger_event: str
    max_steps: int
    secret_values: list[str] = field(default_factory=list)
    step_counter: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    started_perf: float = field(default_factory=time.perf_counter)
    steps: list[AuditStepRecord] = field(default_factory=list)
    security_events: list[dict[str, Any]] = field(default_factory=list)
    final_recommendation_id: uuid.UUID | None = None

    def next_step_index(self) -> int:
        self.step_counter += 1
        return self.step_counter


EventCallback = Callable[[dict[str, Any]], Awaitable[Any]]


class LifecycleHooks:
    """Implements all 6 deterministic lifecycle hooks around tool execution and run states."""

    def __init__(
        self,
        *,
        policy_engine: PolicyEngine,
        is_kill_switch_active: Callable[[], bool],
        on_monitor_event: EventCallback | None = None,
        on_security_event: Callable[[uuid.UUID, uuid.UUID, str, str, dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        self.policy_engine = policy_engine
        self.is_kill_switch_active = is_kill_switch_active
        self.on_monitor_event = on_monitor_event
        self.on_security_event = on_security_event

    async def _emit(self, payload: dict[str, Any]) -> None:
        if self.on_monitor_event is not None:
            await self.on_monitor_event(payload)

    async def before_tool(
        self,
        ctx: RunHookContext,
        *,
        tool_name: str,
        workflow_state: WorkflowState,
        reasoning_summary: str,
        tool_input: dict[str, Any],
        approval_token: str | None = None,
    ) -> float:
        """Before Tool Hook: enforces Kill Switch, step bounds, and 4-tier Policy Engine."""
        if ctx.step_counter >= ctx.max_steps:
            raise RuntimeError(f"Exceeded max agent step budget ({ctx.max_steps}).")

        evaluation = self.policy_engine.evaluate(
            tool_name,
            kill_switch_active=self.is_kill_switch_active(),
            approval_token=approval_token,
        )

        if evaluation.decision == PolicyDecision.DENIED:
            step_idx = ctx.next_step_index()
            redacted_in = redact_secrets(tool_input, ctx.secret_values)
            ctx.steps.append(
                AuditStepRecord(
                    step_index=step_idx,
                    timestamp=datetime.now(UTC),
                    trigger_event=ctx.trigger_event,
                    workflow_state=workflow_state.value,
                    reasoning_summary=reasoning_summary,
                    selected_tool=tool_name,
                    policy_tier=evaluation.tier.value,
                    policy_decision=PolicyDecision.DENIED.value,
                    tool_input_json=redacted_in,
                    tool_output_json={"blocked": True, "reason": evaluation.reason},
                    execution_time_ms=0,
                    decision="POLICY_DENIED",
                    confidence_score=1.0,
                    status="BLOCKED_BY_POLICY",
                )
            )
            await self._emit(
                {
                    "event_type": "policy.blocked",
                    "run_id": str(ctx.run_id),
                    "workflow_state": workflow_state.value,
                    "tool_name": tool_name,
                    "severity": "SECURITY",
                    "message": f"Policy Engine BLOCKED '{tool_name}': {evaluation.reason}",
                }
            )
            ctx.security_events.append(
                {
                    "event_type": "POLICY_BLOCKED",
                    "severity": "SECURITY",
                    "source_component": "policy_engine",
                    "message": f"Blocked tool '{tool_name}': {evaluation.reason}",
                    "details_json": {"tool": tool_name, "tier": evaluation.tier.value},
                }
            )
            if self.on_security_event is not None:
                await self.on_security_event(
                    ctx.user_id,
                    ctx.run_id,
                    "POLICY_BLOCKED",
                    f"Blocked tool '{tool_name}': {evaluation.reason}",
                    {"tool": tool_name, "tier": evaluation.tier.value},
                )
            raise PolicyViolationError(tool_name, evaluation.tier, evaluation.reason)

        await self._emit(
            {
                "event_type": "tool.started",
                "run_id": str(ctx.run_id),
                "workflow_state": workflow_state.value,
                "tool_name": tool_name,
                "severity": "INFO",
                "message": f"Executing {tool_name} [{evaluation.tier.value}]",
            }
        )
        return time.perf_counter()

    async def after_tool(
        self,
        ctx: RunHookContext,
        *,
        tool_name: str,
        workflow_state: WorkflowState,
        reasoning_summary: str,
        tool_input: dict[str, Any],
        tool_output: dict[str, Any],
        start_perf: float,
        decision: str,
        confidence_score: float | None = None,
        tokens_in: int = 0,
        tokens_out: int = 0,
    ) -> None:
        """After Tool Hook: validates, redacts, captures duration & tokens, and buffers audit step."""
        elapsed_ms = max(0, int((time.perf_counter() - start_perf) * 1000))
        ctx.input_tokens += max(0, tokens_in)
        ctx.output_tokens += max(0, tokens_out)

        evaluation = self.policy_engine.evaluate(tool_name)
        step_idx = ctx.next_step_index()
        ctx.steps.append(
            AuditStepRecord(
                step_index=step_idx,
                timestamp=datetime.now(UTC),
                trigger_event=ctx.trigger_event,
                workflow_state=workflow_state.value,
                reasoning_summary=redact_secrets(reasoning_summary, ctx.secret_values),
                selected_tool=tool_name,
                policy_tier=evaluation.tier.value,
                policy_decision=PolicyDecision.ALLOWED.value,
                tool_input_json=redact_secrets(tool_input, ctx.secret_values),
                tool_output_json=redact_secrets(tool_output, ctx.secret_values),
                execution_time_ms=elapsed_ms,
                decision=decision,
                confidence_score=confidence_score,
                final_recommendation_id=ctx.final_recommendation_id,
                status="ALLOWED_OK",
            )
        )
        await self._emit(
            {
                "event_type": "tool.completed",
                "run_id": str(ctx.run_id),
                "workflow_state": workflow_state.value,
                "tool_name": tool_name,
                "severity": "INFO",
                "message": f"Completed {tool_name} in {elapsed_ms}ms ({decision})",
            }
        )

    async def on_retry(
        self,
        ctx: RunHookContext,
        *,
        tool_name: str,
        attempt: int,
        error: Exception,
    ) -> None:
        """Retry Hook: logs transient retry and enforces Kill Switch check."""
        if self.is_kill_switch_active():
            raise RuntimeError("Aborted retry because Emergency Kill Switch is active.")
        safe_msg = redact_secrets(f"{type(error).__name__}: {error}", ctx.secret_values)
        await self._emit(
            {
                "event_type": "tool.retry",
                "run_id": str(ctx.run_id),
                "workflow_state": WorkflowState.TOOL_EXECUTION.value,
                "tool_name": tool_name,
                "severity": "WARNING",
                "message": f"Retrying {tool_name} (attempt {attempt}): {safe_msg}",
            }
        )

    async def on_failure(self, ctx: RunHookContext, *, error: Exception) -> str:
        """Failure Hook: sanitizes error, records failure audit step, emits alert."""
        safe_error = redact_secrets(f"{type(error).__name__}: {error}", ctx.secret_values)
        step_idx = ctx.next_step_index()
        ctx.steps.append(
            AuditStepRecord(
                step_index=step_idx,
                timestamp=datetime.now(UTC),
                trigger_event=ctx.trigger_event,
                workflow_state=WorkflowState.FAILED.value,
                reasoning_summary="Run terminated due to unrecoverable execution error.",
                selected_tool="NONE",
                policy_tier=PolicyTier.SYSTEM.value,
                policy_decision=PolicyDecision.NA.value,
                tool_input_json={},
                tool_output_json={"error": safe_error},
                execution_time_ms=0,
                decision="RUN_FAILED",
                confidence_score=None,
                status="FAILED",
            )
        )
        await self._emit(
            {
                "event_type": "run.failed",
                "run_id": str(ctx.run_id),
                "workflow_state": WorkflowState.FAILED.value,
                "tool_name": None,
                "severity": "ERROR",
                "message": f"Run failed safely: {safe_error}",
            }
        )
        return safe_error

    async def on_completion(self, ctx: RunHookContext, *, risk_level: str) -> int:
        """Completion Hook: computes total run duration and emits completion telemetry."""
        total_ms = max(0, int((time.perf_counter() - ctx.started_perf) * 1000))
        await self._emit(
            {
                "event_type": "run.completed",
                "run_id": str(ctx.run_id),
                "workflow_state": WorkflowState.COMPLETED.value,
                "tool_name": None,
                "severity": "INFO",
                "message": f"Run completed in {total_ms}ms (risk={risk_level}, tokens={ctx.input_tokens + ctx.output_tokens})",
            }
        )
        return total_ms

    async def on_cancellation(self, ctx: RunHookContext, *, reason: str) -> int:
        """Cancellation Hook: appends cancellation audit step and emits halt telemetry."""
        total_ms = max(0, int((time.perf_counter() - ctx.started_perf) * 1000))
        step_idx = ctx.next_step_index()
        ctx.steps.append(
            AuditStepRecord(
                step_index=step_idx,
                timestamp=datetime.now(UTC),
                trigger_event=ctx.trigger_event,
                workflow_state=WorkflowState.CANCELLED.value,
                reasoning_summary=f"Run cancelled immediately: {reason}",
                selected_tool="NONE",
                policy_tier=PolicyTier.SYSTEM.value,
                policy_decision=PolicyDecision.NA.value,
                tool_input_json={},
                tool_output_json={"cancelled": True, "reason": reason},
                execution_time_ms=0,
                decision="HALTED_BY_KILL_SWITCH",
                confidence_score=None,
                status="CANCELLED",
            )
        )
        await self._emit(
            {
                "event_type": "run.cancelled",
                "run_id": str(ctx.run_id),
                "workflow_state": WorkflowState.CANCELLED.value,
                "tool_name": None,
                "severity": "CRITICAL",
                "message": f"Run cancelled: {reason}",
            }
        )
        return total_ms

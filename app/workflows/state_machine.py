"""Formal 11-state + terminal error/cancel state machine transition validator."""

from __future__ import annotations

from app.schemas.common import WorkflowState


class InvalidStateTransitionError(RuntimeError):
    """Raised when an invalid agent state transition is attempted."""


ALLOWED_TRANSITIONS: dict[WorkflowState, set[WorkflowState]] = {
    WorkflowState.IDLE: {WorkflowState.TRIGGERED},
    WorkflowState.TRIGGERED: {WorkflowState.OBSERVING, WorkflowState.CANCELLED, WorkflowState.FAILED},
    WorkflowState.OBSERVING: {WorkflowState.REASONING, WorkflowState.CANCELLED, WorkflowState.FAILED},
    WorkflowState.REASONING: {
        WorkflowState.TOOL_SELECTION,
        WorkflowState.RECOMMENDATION,
        WorkflowState.CANCELLED,
        WorkflowState.FAILED,
    },
    WorkflowState.TOOL_SELECTION: {
        WorkflowState.TOOL_EXECUTION,
        WorkflowState.REASONING,
        WorkflowState.CANCELLED,
        WorkflowState.FAILED,
    },
    WorkflowState.TOOL_EXECUTION: {
        WorkflowState.VERIFICATION,
        WorkflowState.TOOL_EXECUTION,
        WorkflowState.CANCELLED,
        WorkflowState.FAILED,
    },
    WorkflowState.VERIFICATION: {
        WorkflowState.REASONING,
        WorkflowState.RECOMMENDATION,
        WorkflowState.CANCELLED,
        WorkflowState.FAILED,
    },
    WorkflowState.RECOMMENDATION: {
        WorkflowState.REPORTING,
        WorkflowState.CANCELLED,
        WorkflowState.FAILED,
    },
    WorkflowState.REPORTING: {
        WorkflowState.COMPLETED,
        WorkflowState.CANCELLED,
        WorkflowState.FAILED,
    },
    WorkflowState.COMPLETED: {WorkflowState.ARCHIVED},
    WorkflowState.ARCHIVED: set(),
    WorkflowState.CANCELLED: set(),
    WorkflowState.FAILED: set(),
}


def validate_transition(current: WorkflowState, target: WorkflowState) -> WorkflowState:
    """Enforce explicit state-machine transition rules."""
    allowed = ALLOWED_TRANSITIONS.get(current, set())
    if target not in allowed:
        raise InvalidStateTransitionError(
            f"Illegal state transition: {current.value} -> {target.value}"
        )
    return target

"""Tests for formal 11-state machine transitions and append-only audit constraints."""

from __future__ import annotations

import itertools

import pytest

from app.repositories import AuditRepository, TransactionRepository
from app.schemas.common import WorkflowState
from app.workflows import InvalidStateTransitionError, validate_transition


def test_valid_11_state_progression() -> None:
    chain = [
        WorkflowState.IDLE,
        WorkflowState.TRIGGERED,
        WorkflowState.OBSERVING,
        WorkflowState.REASONING,
        WorkflowState.TOOL_SELECTION,
        WorkflowState.TOOL_EXECUTION,
        WorkflowState.VERIFICATION,
        WorkflowState.RECOMMENDATION,
        WorkflowState.REPORTING,
        WorkflowState.COMPLETED,
        WorkflowState.ARCHIVED,
    ]
    for cur, nxt in itertools.pairwise(chain):
        assert validate_transition(cur, nxt) == nxt


def test_illegal_state_transition_raises() -> None:
    with pytest.raises(InvalidStateTransitionError):
        validate_transition(WorkflowState.IDLE, WorkflowState.COMPLETED)

    with pytest.raises(InvalidStateTransitionError):
        validate_transition(WorkflowState.TOOL_EXECUTION, WorkflowState.REPORTING)


def test_append_only_repositories_have_no_delete_methods() -> None:
    assert not hasattr(AuditRepository, "delete")
    assert not hasattr(AuditRepository, "update")
    assert not hasattr(TransactionRepository, "delete")

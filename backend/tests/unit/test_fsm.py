import pytest

from app.db.models import NodeRunStatus, RunStatus
from app.orchestration.fsm import (
    TERMINAL_RUN_STATUSES,
    IllegalTransitionError,
    check_node_transition,
    check_run_transition,
)


@pytest.mark.parametrize(
    ("source", "target"),
    [
        (RunStatus.QUEUED, RunStatus.RUNNING),
        (RunStatus.QUEUED, RunStatus.CANCELLED),
        (RunStatus.RUNNING, RunStatus.SUCCEEDED),
        (RunStatus.RUNNING, RunStatus.NEEDS_INPUT),
        (RunStatus.RUNNING, RunStatus.FAILED),
        (RunStatus.RUNNING, RunStatus.CANCELLED),
        (RunStatus.RUNNING, RunStatus.QUEUED),
    ],
)
def test_allowed_run_transitions(source: RunStatus, target: RunStatus) -> None:
    check_run_transition(source, target)


@pytest.mark.parametrize(
    ("source", "target"),
    [
        (RunStatus.QUEUED, RunStatus.SUCCEEDED),
        (RunStatus.SUCCEEDED, RunStatus.RUNNING),
        (RunStatus.FAILED, RunStatus.QUEUED),
        (RunStatus.CANCELLED, RunStatus.RUNNING),
        (RunStatus.NEEDS_INPUT, RunStatus.RUNNING),
    ],
)
def test_forbidden_run_transitions(source: RunStatus, target: RunStatus) -> None:
    with pytest.raises(IllegalTransitionError):
        check_run_transition(source, target)


def test_terminal_statuses() -> None:
    assert {
        RunStatus.SUCCEEDED,
        RunStatus.NEEDS_INPUT,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
    } == TERMINAL_RUN_STATUSES


def test_node_run_is_append_only() -> None:
    check_node_transition(NodeRunStatus.RUNNING, NodeRunStatus.SUCCEEDED)
    with pytest.raises(IllegalTransitionError):
        check_node_transition(NodeRunStatus.FAILED, NodeRunStatus.RUNNING)
    with pytest.raises(IllegalTransitionError):
        check_node_transition(NodeRunStatus.SUCCEEDED, NodeRunStatus.FAILED)

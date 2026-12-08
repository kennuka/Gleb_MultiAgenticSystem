"""State machines of Run and NodeRun; every status change goes through here.

Transitions are compare-and-set UPDATEs: `WHERE status = :from [AND lease_owner = :me]`.
If no row matches, the transition did not happen — another process got there first or
the caller lost its lease — and the caller must not write anything else.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import NodeRun, NodeRunStatus, Run, RunStatus

RUN_TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.QUEUED: frozenset({RunStatus.RUNNING, RunStatus.CANCELLED}),
    RunStatus.RUNNING: frozenset(
        {
            RunStatus.SUCCEEDED,
            RunStatus.NEEDS_INPUT,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
            RunStatus.QUEUED,  # lease expired, retry
        }
    ),
    RunStatus.SUCCEEDED: frozenset(),
    RunStatus.NEEDS_INPUT: frozenset(),
    RunStatus.FAILED: frozenset(),
    RunStatus.CANCELLED: frozenset(),
}
TERMINAL_RUN_STATUSES = frozenset(s for s, targets in RUN_TRANSITIONS.items() if not targets)

NODE_TRANSITIONS: dict[NodeRunStatus, frozenset[NodeRunStatus]] = {
    NodeRunStatus.RUNNING: frozenset(
        {NodeRunStatus.SUCCEEDED, NodeRunStatus.FAILED, NodeRunStatus.CANCELLED}
    ),
    NodeRunStatus.SUCCEEDED: frozenset(),
    NodeRunStatus.FAILED: frozenset(),
    NodeRunStatus.CANCELLED: frozenset(),
}


class IllegalTransitionError(Exception):
    def __init__(self, entity: str, source: str, target: str) -> None:
        super().__init__(f"{entity}: {source} → {target} is not allowed")
        self.source = source
        self.target = target


class LeaseLostError(Exception):
    """The worker no longer owns the run; it must stop without writing results."""


def check_run_transition(source: RunStatus, target: RunStatus) -> None:
    if target not in RUN_TRANSITIONS[source]:
        raise IllegalTransitionError("run", source.value, target.value)


def check_node_transition(source: NodeRunStatus, target: NodeRunStatus) -> None:
    if target not in NODE_TRANSITIONS[source]:
        raise IllegalTransitionError("node_run", source.value, target.value)


async def transition_run(
    session: AsyncSession,
    run_id: uuid.UUID,
    source: RunStatus,
    target: RunStatus,
    *,
    owner: str | None = None,
    values: dict[str, Any] | None = None,
) -> None:
    check_run_transition(source, target)
    statement = (
        update(Run)
        .where(Run.id == run_id, Run.status == source.value)
        .values(status=target.value, **(values or {}))
        .returning(Run.id)
    )
    if owner is not None:
        statement = statement.where(Run.lease_owner == owner)
    if (await session.execute(statement)).scalar_one_or_none() is None:
        if owner is not None:
            raise LeaseLostError(str(run_id))
        raise IllegalTransitionError("run", source.value, target.value)


async def transition_node(
    session: AsyncSession,
    node_run_id: uuid.UUID,
    target: NodeRunStatus,
    *,
    values: dict[str, Any] | None = None,
) -> None:
    check_node_transition(NodeRunStatus.RUNNING, target)
    result = await session.execute(
        update(NodeRun)
        .where(NodeRun.id == node_run_id, NodeRun.status == NodeRunStatus.RUNNING.value)
        .values(status=target.value, **(values or {}))
        .returning(NodeRun.id)
    )
    if result.scalar_one_or_none() is None:
        raise IllegalTransitionError("node_run", "?", target.value)

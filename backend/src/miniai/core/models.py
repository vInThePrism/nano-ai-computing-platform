"""Domain model: nodes, tasks and the task state machine.

The model is deliberately free of any I/O so it can be unit-tested directly and
reused by every resource manager (simulated, Kubernetes Job, Kueue).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class TaskStatus(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    CANCELED = "CANCELED"
    FAILED = "FAILED"
    """Only produced by the Kubernetes backends (the workload itself failed)."""

    @property
    def is_terminal(self) -> bool:
        return self in TERMINAL_STATUSES


TERMINAL_STATUSES = frozenset({TaskStatus.COMPLETED, TaskStatus.CANCELED, TaskStatus.FAILED})

# Allowed transitions. Releasing GPUs is a side effect of RUNNING -> terminal only,
# so a second complete/cancel is rejected by the state machine before any release
# code can run (this is what makes complete/cancel safe to retry).
ALLOWED_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.QUEUED: frozenset({TaskStatus.RUNNING, TaskStatus.CANCELED}),
    TaskStatus.RUNNING: frozenset({TaskStatus.COMPLETED, TaskStatus.CANCELED, TaskStatus.FAILED}),
    TaskStatus.COMPLETED: frozenset(),
    TaskStatus.CANCELED: frozenset(),
    TaskStatus.FAILED: frozenset(),
}


@dataclass(frozen=True, slots=True)
class Node:
    name: str
    gpus: int
    gpu_model: str = "generic"
    gpu_topology: str | None = None
    """Key into core.gputopo.TOPOLOGIES; None = treat GPUs as interchangeable."""
    ready: bool = True
    """NotReady nodes take no new placements; tasks already running there keep
    their GPUs (like a cordoned / NotReady Kubernetes node without eviction)."""

    def __post_init__(self) -> None:
        if self.gpus <= 0:
            raise ValueError(f"node {self.name} must have at least one GPU")


@dataclass(slots=True)
class Task:
    id: str
    name: str
    gpus: int
    priority: int = 0
    seq: int = 0
    """Monotonic submission order; FIFO tie-breaker that survives clock skew."""
    status: TaskStatus = TaskStatus.QUEUED
    node: str | None = None
    gpu_ids: list[int] = field(default_factory=list)
    """Exact GPU indices held on ``node``. Only RUNNING tasks hold GPUs."""
    created_at: float = 0.0
    started_at: float | None = None
    finished_at: float | None = None
    reason: str | None = None
    """Human readable reason for the current state (e.g. why it is queued)."""
    duration_s: float | None = None
    """Simulated run time. None means the task runs until completed manually."""

    @property
    def holds_gpus(self) -> bool:
        return self.status is TaskStatus.RUNNING


class SchedulerError(Exception):
    """Base class for errors surfaced to API callers."""


class InvalidRequestError(SchedulerError):
    """The request can never be satisfied (bad input or larger than any node)."""


class TaskNotFoundError(SchedulerError):
    def __init__(self, task_id: str) -> None:
        super().__init__(f"task {task_id} not found")
        self.task_id = task_id


class InvalidTransitionError(SchedulerError):
    def __init__(self, task: Task, target: TaskStatus) -> None:
        super().__init__(f"task {task.id} is {task.status.value}; cannot move to {target.value}")
        self.task_id = task.id
        self.current = task.status
        self.target = target

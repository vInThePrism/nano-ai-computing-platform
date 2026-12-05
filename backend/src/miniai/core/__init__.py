"""Pure scheduling core (no I/O)."""

from .models import (
    InvalidRequestError,
    InvalidTransitionError,
    Node,
    SchedulerError,
    Task,
    TaskNotFoundError,
    TaskStatus,
)
from .placement import PLACEMENTS, BestFit, FirstFit, PlacementStrategy, WorstFit
from .scheduler import NodeUsage, QueueingStrategy, Scheduler

DEFAULT_NODES = (Node("node-a", 4), Node("node-b", 2))

__all__ = [
    "DEFAULT_NODES",
    "PLACEMENTS",
    "BestFit",
    "FirstFit",
    "InvalidRequestError",
    "InvalidTransitionError",
    "Node",
    "NodeUsage",
    "PlacementStrategy",
    "QueueingStrategy",
    "Scheduler",
    "SchedulerError",
    "Task",
    "TaskNotFoundError",
    "TaskStatus",
    "WorstFit",
]

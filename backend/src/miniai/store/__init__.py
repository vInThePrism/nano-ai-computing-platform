"""Task persistence. Two interchangeable implementations, see docs/adr/0004."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from miniai.core import Task

from .memory import InMemoryTaskRepository
from .sqlite import SqliteTaskRepository


class TaskRepository(Protocol):
    def load_all(self) -> list[Task]:
        """Every persisted task, used to rebuild the scheduler on startup."""
        ...

    def save(self, tasks: Iterable[Task]) -> None:
        """Upsert ``tasks`` atomically: either all rows are written or none are."""
        ...

    def close(self) -> None: ...


__all__ = ["InMemoryTaskRepository", "SqliteTaskRepository", "TaskRepository"]

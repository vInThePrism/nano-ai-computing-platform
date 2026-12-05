"""In-memory repository: zero setup, but everything is lost on restart."""

from __future__ import annotations

import copy
from collections.abc import Iterable

from miniai.core import Task


class InMemoryTaskRepository:
    def __init__(self) -> None:
        self._rows: dict[str, Task] = {}

    def load_all(self) -> list[Task]:
        return [copy.deepcopy(t) for t in self._rows.values()]

    def save(self, tasks: Iterable[Task]) -> None:
        # Deep copy so later in-memory mutations are not "persisted" by aliasing.
        for t in tasks:
            self._rows[t.id] = copy.deepcopy(t)

    def close(self) -> None:
        pass

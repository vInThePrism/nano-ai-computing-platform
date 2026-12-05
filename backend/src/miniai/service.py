"""Service layer: makes the pure scheduler safe under concurrency and durable.

Every mutating call does, under ONE lock:

    mutate scheduler state -> run a scheduling pass -> persist changed tasks

so "check free GPUs" and "assign GPUs" can never interleave between two requests
(the classic check-then-act race that causes over-allocation). If persisting
fails, in-memory state is rebuilt from the store so memory and disk never
diverge. See docs/adr/0004-concurrency-and-persistence.md.
"""

from __future__ import annotations

import copy
import functools
import threading
import time
import uuid
from collections.abc import Callable
from typing import Protocol

from miniai.core import Node, NodeUsage, Scheduler, Task
from miniai.store import SqliteTaskRepository, TaskRepository


class SimulatedResourceManager:
    """Resource manager backed by the built-in scheduler (no Kubernetes)."""

    kind = "simulated"

    def __init__(self, scheduler: Scheduler, repo: TaskRepository) -> None:
        self._sched = scheduler
        self._repo = repo
        self._lock = threading.Lock()
        # Restart recovery: tasks carry their GPU assignment, so loading tasks is
        # enough to rebuild the ledger. Then run one pass in case capacity changed.
        with self._lock:
            self._sched.restore(repo.load_all())
            self._repo.save(self._sched.schedule())

    @property
    def nodes(self) -> tuple[Node, ...]:
        return self._sched.nodes

    @property
    def scheduler(self) -> Scheduler:
        return self._sched

    @property
    def policy(self) -> tuple[str, str]:
        return (self._sched.placement.name, self._sched.queueing.value)

    # ---- reads return copies so callers can't mutate scheduler state by accident
    def list_tasks(self) -> list[Task]:
        with self._lock:
            return copy.deepcopy(self._sched.tasks())

    def get_task(self, task_id: str) -> Task:
        with self._lock:
            return copy.deepcopy(self._sched.get(task_id))

    def queue_positions(self) -> dict[str, int]:
        """1-based position of every QUEUED task in scheduling order."""
        with self._lock:
            return {t.id: i + 1 for i, t in enumerate(self._sched.queue())}

    def usage(self) -> list[NodeUsage]:
        with self._lock:
            return self._sched.usage()

    # ---- writes
    def submit(
        self, name: str, gpus: int, priority: int = 0, duration_s: float | None = None
    ) -> Task:
        task_id = uuid.uuid4().hex[:12]
        changed = self._mutate(
            lambda: self._sched.submit(task_id, name, gpus, priority, duration_s)
        )
        return copy.deepcopy(changed[0])

    def complete(self, task_id: str) -> Task:
        return copy.deepcopy(self._mutate(lambda: self._sched.complete(task_id))[0])

    def cancel(self, task_id: str) -> Task:
        return copy.deepcopy(self._mutate(lambda: self._sched.cancel(task_id))[0])

    def tick(self, now: float | None = None) -> list[Task]:
        """Simulated executor: complete tasks whose duration has elapsed."""
        now = time.time() if now is None else now
        done: list[Task] = []
        with self._lock:
            for t in self._sched.due_for_completion(now):
                done.extend(self._apply(functools.partial(self._sched.complete, t.id)))
        return done

    def close(self) -> None:
        self._repo.close()

    # ---- internals
    def _mutate(self, op: Callable[[], list[Task]]) -> list[Task]:
        with self._lock:
            return self._apply(op)

    def _apply(self, op: Callable[[], list[Task]]) -> list[Task]:
        changed = op()  # domain errors raise before anything is persisted
        try:
            self._repo.save(changed)
        except Exception:
            # Keep memory == disk: throw away the un-persisted change.
            self._sched.restore(self._repo.load_all())
            raise
        return changed


class TransactionalResourceManager:
    """Alternative design: the database, not process memory, is the source of truth.

    Every operation runs inside one ``BEGIN IMMEDIATE`` transaction:

        load all tasks -> rebuild a throw-away Scheduler -> mutate -> save -> COMMIT

    Because no state is cached in memory, any number of API replicas (processes)
    can share the database and none of them can schedule from a stale view. This is
    the "stateless replicas + DB lock" answer to the multi-replica question, versus
    SimulatedResourceManager's "single writer + in-memory cache" (which needs leader
    election to scale out, like kube-scheduler). Trade-off: every request pays a
    full reload, O(#tasks); fine for thousands of tasks, not for millions.
    """

    kind = "simulated"

    def __init__(
        self,
        nodes: tuple[Node, ...],
        repo: SqliteTaskRepository,
        scheduler_factory: Callable[[], Scheduler],
    ) -> None:
        self._nodes = nodes
        self._repo = repo
        self._factory = scheduler_factory

    @property
    def nodes(self) -> tuple[Node, ...]:
        return self._nodes

    @property
    def policy(self) -> tuple[str, str]:
        s = self._factory()
        return (s.placement.name, s.queueing.value)

    def _load(self) -> Scheduler:
        s = self._factory()
        s.restore(self._repo.load_all())
        s.schedule()  # recompute reservations / queue reasons (not persisted here)
        return s

    def list_tasks(self) -> list[Task]:
        return self._load().tasks()

    def get_task(self, task_id: str) -> Task:
        return self._load().get(task_id)

    def queue_positions(self) -> dict[str, int]:
        return {t.id: i + 1 for i, t in enumerate(self._load().queue())}

    def usage(self) -> list[NodeUsage]:
        return self._load().usage()

    def submit(
        self, name: str, gpus: int, priority: int = 0, duration_s: float | None = None
    ) -> Task:
        task_id = uuid.uuid4().hex[:12]
        return self._tx(lambda s: s.submit(task_id, name, gpus, priority, duration_s))[0]

    def complete(self, task_id: str) -> Task:
        return self._tx(lambda s: s.complete(task_id))[0]

    def cancel(self, task_id: str) -> Task:
        return self._tx(lambda s: s.cancel(task_id))[0]

    def tick(self, now: float | None = None) -> list[Task]:
        now = time.time() if now is None else now

        def op(s: Scheduler) -> list[Task]:
            done: list[Task] = []
            for t in s.due_for_completion(now):
                done.extend(s.complete(t.id))
            return done

        return self._tx(op)

    def close(self) -> None:
        self._repo.close()

    def _tx(self, op: Callable[[Scheduler], list[Task]]) -> list[Task]:
        with self._repo.atomic():
            s = self._factory()
            s.restore(self._repo.load_all())
            changed = op(s)
            self._repo.save(changed)
            return changed


class ResourceManager(Protocol):
    """What the API layer needs from a backend (simulated or Kubernetes)."""

    kind: str

    @property
    def nodes(self) -> tuple[Node, ...]: ...
    @property
    def policy(self) -> tuple[str, str]: ...
    def list_tasks(self) -> list[Task]: ...
    def get_task(self, task_id: str) -> Task: ...
    def queue_positions(self) -> dict[str, int]: ...
    def usage(self) -> list[NodeUsage]: ...
    def submit(
        self, name: str, gpus: int, priority: int = 0, duration_s: float | None = None
    ) -> Task: ...
    def complete(self, task_id: str) -> Task: ...
    def cancel(self, task_id: str) -> Task: ...
    def tick(self, now: float | None = None) -> list[Task]: ...
    def close(self) -> None: ...

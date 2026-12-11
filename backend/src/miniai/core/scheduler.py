"""The scheduling core: a resource ledger + task state machine + scheduling loop.

Design rules (see docs/adr/0003-scheduling-policy.md):

1. **Tasks are the single source of truth.** There is no separate ``used`` counter.
   Which GPU belongs to which task is a field on the task (``node`` + ``gpu_ids``);
   per-node usage is always *derived* from RUNNING tasks. A counter that can drift
   (``used -= n`` twice) simply does not exist. kube-scheduler does the same: its
   node cache is rebuilt from Pods' ``spec.nodeName`` + requests.
2. **Releasing GPUs only happens on the RUNNING -> terminal edge** of the state
   machine, so repeating complete/cancel can never double-release.
3. **Every mutation triggers a scheduling pass** (submit, complete, cancel).
4. This class is *not* thread-safe on purpose; the service layer wraps every call
   in one lock + one DB transaction so "check free GPUs" and "assign GPUs" are
   atomic (see docs/adr/0004-concurrency-and-persistence.md).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from enum import StrEnum

from .gputopo import TOPOLOGIES, GpuPicker, TopologyAware
from .models import (
    ALLOWED_TRANSITIONS,
    InvalidRequestError,
    InvalidTransitionError,
    Node,
    Task,
    TaskNotFoundError,
    TaskStatus,
)
from .placement import BestFit, PlacementStrategy


class QueueingStrategy(StrEnum):
    """How the queue is walked. Names follow Kueue's ClusterQueue.queueingStrategy."""

    STRICT_FIFO = "StrictFIFO"
    """Head of queue blocks everyone behind it. Fair and predictable, wastes GPUs."""
    BEST_EFFORT_FIFO = "BestEffortFIFO"
    """Skip tasks that do not fit and try the next one (backfill). High utilisation,
    but a large task can be starved forever by a stream of small ones."""
    BACKFILL_RESERVE = "BackfillReserve"
    """Backfill, but the first blocked task *reserves* a node: smaller tasks may only
    backfill onto other nodes. Simplified Slurm EASY backfill without runtime
    estimates. Default: good utilisation and no starvation of big jobs."""


@dataclass(frozen=True, slots=True)
class NodeUsage:
    name: str
    capacity: int
    gpu_model: str
    allocations: dict[int, str]
    """GPU index -> task id holding it."""
    reserved_for: str | None = None
    ready: bool = True

    @property
    def used(self) -> int:
        return len(self.allocations)

    @property
    def free(self) -> int:
        return self.capacity - self.used


Clock = Callable[[], float]


class Scheduler:
    def __init__(
        self,
        nodes: Iterable[Node],
        placement: PlacementStrategy | None = None,
        queueing: QueueingStrategy = QueueingStrategy.BACKFILL_RESERVE,
        clock: Clock | None = None,
        gpu_picker: GpuPicker | None = None,
    ) -> None:
        self.nodes: tuple[Node, ...] = tuple(nodes)
        if not self.nodes:
            raise ValueError("cluster must have at least one node")
        if len({n.name for n in self.nodes}) != len(self.nodes):
            raise ValueError("node names must be unique")
        self.placement: PlacementStrategy = placement or BestFit()
        self.queueing = queueing
        # Which GPUs inside the chosen node (NVLink / PCIe / NUMA aware). Falls back
        # to lowest-index on nodes without a known topology.
        self.gpu_picker: GpuPicker = gpu_picker or TopologyAware()
        self._clock: Clock = clock or _wall_clock
        self._tasks: dict[str, Task] = {}
        self._seq = 0
        self._reservation: tuple[str, str] | None = None  # (node, task_id)

    # ------------------------------------------------------------------ queries
    @property
    def max_node_gpus(self) -> int:
        return max(n.gpus for n in self.nodes)

    def get(self, task_id: str) -> Task:
        try:
            return self._tasks[task_id]
        except KeyError:
            raise TaskNotFoundError(task_id) from None

    def tasks(self) -> list[Task]:
        return sorted(self._tasks.values(), key=lambda t: t.seq)

    def usage(self) -> list[NodeUsage]:
        alloc: dict[str, dict[int, str]] = {n.name: {} for n in self.nodes}
        for t in self._tasks.values():
            if t.holds_gpus and t.node is not None:
                for i in t.gpu_ids:
                    alloc[t.node][i] = t.id
        reserved = self._reservation
        return [
            NodeUsage(
                name=n.name,
                capacity=n.gpus,
                gpu_model=n.gpu_model,
                allocations=dict(sorted(alloc[n.name].items())),
                reserved_for=reserved[1] if reserved and reserved[0] == n.name else None,
                ready=n.ready,
            )
            for n in self.nodes
        ]

    def free_gpu_ids(self) -> dict[str, list[int]]:
        return {
            u.name: [i for i in range(u.capacity) if i not in u.allocations] for u in self.usage()
        }

    # ---------------------------------------------------------------- mutations
    def submit(
        self,
        task_id: str,
        name: str,
        gpus: int,
        priority: int = 0,
        duration_s: float | None = None,
    ) -> list[Task]:
        """Add a task and run a scheduling pass. Returns every task that changed."""
        self.validate_request(name, gpus)
        if task_id in self._tasks:
            raise InvalidRequestError(f"task id {task_id} already exists")
        self._seq += 1
        task = Task(
            id=task_id,
            name=name.strip(),
            gpus=gpus,
            priority=priority,
            seq=self._seq,
            created_at=self._clock(),
            duration_s=duration_s,
        )
        self._tasks[task.id] = task
        changed = self.schedule()
        return [task, *[t for t in changed if t is not task]]

    def complete(self, task_id: str) -> list[Task]:
        return self._finish(task_id, TaskStatus.COMPLETED)

    def cancel(self, task_id: str) -> list[Task]:
        return self._finish(task_id, TaskStatus.CANCELED)

    def set_node_ready(self, name: str, ready: bool) -> list[Task]:
        """Mark a node Ready / NotReady and run a scheduling pass.

        Running tasks are left alone either way: GPU ownership lives on the tasks,
        so there is nothing to release. Returns the tasks that started (a node
        becoming Ready may unblock the queue).
        """
        if name not in {n.name for n in self.nodes}:
            raise InvalidRequestError(f"unknown node {name}")
        self.nodes = tuple(replace(n, ready=ready) if n.name == name else n for n in self.nodes)
        return self.schedule()

    def due_for_completion(self, now: float) -> list[Task]:
        """RUNNING tasks whose simulated duration has elapsed (simulated executor)."""
        return [
            t
            for t in self.tasks()
            if t.status is TaskStatus.RUNNING
            and t.duration_s is not None
            and t.started_at is not None
            and t.started_at + t.duration_s <= now
        ]

    def restore(self, tasks: Iterable[Task]) -> None:
        """Rebuild in-memory state from persisted tasks (e.g. after a restart).

        Because GPU ownership lives on the tasks themselves, restoring the tasks
        *is* restoring the resource ledger. Inconsistent records are rejected
        loudly instead of silently over-allocating.
        """
        self._tasks.clear()
        self._reservation = None
        for t in sorted(tasks, key=lambda t: t.seq):
            self._tasks[t.id] = t
        self._seq = max((t.seq for t in self._tasks.values()), default=0)
        self.check_invariants()

    # ----------------------------------------------------------------- internals
    def validate_request(self, name: str, gpus: object) -> None:
        if not isinstance(name, str) or not name.strip():
            raise InvalidRequestError("task name must be a non-empty string")
        # bool is a subclass of int; True must not mean "1 GPU".
        if not isinstance(gpus, int) or isinstance(gpus, bool):
            raise InvalidRequestError("gpus must be an integer")
        if gpus <= 0:
            raise InvalidRequestError("gpus must be >= 1")
        if gpus > self.max_node_gpus:
            # Never satisfiable: tasks cannot span nodes. Queuing it would block the
            # queue forever under StrictFIFO, so reject up front.
            raise InvalidRequestError(
                f"requested {gpus} GPUs but the largest node has {self.max_node_gpus}; "
                "a task cannot span multiple nodes"
            )

    def _finish(self, task_id: str, target: TaskStatus) -> list[Task]:
        task = self.get(task_id)
        self._transition(task, target)
        # The GPUs are released simply because the task is no longer RUNNING.
        # We keep node/gpu_ids on COMPLETED tasks as history ("where did it run").
        if target is TaskStatus.CANCELED and task.started_at is None:
            task.node, task.gpu_ids = None, []
        task.finished_at = self._clock()
        task.reason = None
        if self._reservation and self._reservation[1] == task.id:
            self._reservation = None
        return [task, *self.schedule()]

    def _transition(self, task: Task, target: TaskStatus) -> None:
        if target not in ALLOWED_TRANSITIONS[task.status]:
            raise InvalidTransitionError(task, target)
        task.status = target

    def queue(self) -> list[Task]:
        queued = [t for t in self._tasks.values() if t.status is TaskStatus.QUEUED]
        # Higher priority first, then submission order (FIFO).
        return sorted(queued, key=lambda t: (-t.priority, t.seq))

    def schedule(self) -> list[Task]:
        """One scheduling pass over the queue. Returns tasks that started."""
        started: list[Task] = []
        free_ids = self.free_gpu_ids()
        reserved_node: str | None = None
        self._reservation = None

        for task in self.queue():
            candidates = [n for n in self.nodes if n.ready and n.name != reserved_node]
            free = {n.name: len(free_ids[n.name]) for n in candidates}
            node = self.placement.choose(task.gpus, candidates, free)
            if node is not None:
                topo = TOPOLOGIES.get(node.gpu_topology) if node.gpu_topology else None
                ids = self.gpu_picker.pick(topo, free_ids[node.name], task.gpus)
                free_ids[node.name] = [i for i in free_ids[node.name] if i not in ids]
                self._transition(task, TaskStatus.RUNNING)
                task.node, task.gpu_ids = node.name, ids
                task.started_at = self._clock()
                task.reason = None
                started.append(task)
                continue

            task.reason = self._queue_reason(task, free_ids, reserved_node)
            if self.queueing is QueueingStrategy.STRICT_FIFO:
                break
            if self.queueing is QueueingStrategy.BACKFILL_RESERVE and reserved_node is None:
                reserved_node = self._pick_reservation(task, free_ids)
                if reserved_node is not None:
                    self._reservation = (reserved_node, task.id)
        return started

    def _pick_reservation(self, task: Task, free_ids: dict[str, list[int]]) -> str | None:
        # Reserve the Ready node that can host the task and is closest to fitting it.
        # A reservation on a NotReady node would protect nothing, so none is made.
        able = [n for n in self.nodes if n.ready and n.gpus >= task.gpus]
        if not able:
            return None
        return max(able, key=lambda n: (len(free_ids[n.name]), -n.gpus, n.name)).name

    def _queue_reason(
        self, task: Task, free_ids: dict[str, list[int]], reserved: str | None
    ) -> str:
        ready = {n.name for n in self.nodes if n.ready}
        best = max((len(v) for k, v in free_ids.items() if k in ready and k != reserved), default=0)
        msg = f"waiting for {task.gpus} free GPUs on one node (max free now: {best})"
        if reserved:
            msg += f"; {reserved} is reserved for an earlier task"
        not_ready = [n.name for n in self.nodes if not n.ready]
        if not_ready:
            msg += f"; NotReady: {', '.join(not_ready)}"
        return msg

    def check_invariants(self) -> None:
        """Assert the ledger invariants. Used by tests and after restore()."""
        seen: dict[tuple[str, int], str] = {}
        capacity = {n.name: n.gpus for n in self.nodes}
        for t in self._tasks.values():
            if not t.holds_gpus:
                continue
            if t.node not in capacity:
                raise AssertionError(f"task {t.id} runs on unknown node {t.node}")
            if len(t.gpu_ids) != t.gpus or len(set(t.gpu_ids)) != t.gpus:
                raise AssertionError(f"task {t.id} holds {t.gpu_ids}, wants {t.gpus}")
            for i in t.gpu_ids:
                if not 0 <= i < capacity[t.node]:
                    raise AssertionError(f"task {t.id} holds bad GPU {t.node}/{i}")
                if (t.node, i) in seen:
                    raise AssertionError(f"GPU {t.node}/{i} held by {seen[(t.node, i)]} and {t.id}")
                seen[(t.node, i)] = t.id


def _wall_clock() -> float:
    import time

    return time.time()

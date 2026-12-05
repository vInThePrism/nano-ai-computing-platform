"""Restart recovery and memory/disk consistency (方向 A)."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import pytest

from miniai.core import DEFAULT_NODES, Scheduler, Task, TaskStatus
from miniai.service import SimulatedResourceManager
from miniai.store import InMemoryTaskRepository, SqliteTaskRepository


def _rm(db: Path) -> SimulatedResourceManager:
    return SimulatedResourceManager(Scheduler(DEFAULT_NODES), SqliteTaskRepository(db))


def test_restart_restores_tasks_and_gpu_ledger(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    rm = _rm(db)
    t1 = rm.submit("a", 4)
    t2 = rm.submit("b", 2)
    t3 = rm.submit("c", 1)
    rm.close()

    rm2 = _rm(db)  # "restart"
    by_id = {t.id: t for t in rm2.list_tasks()}
    assert by_id[t1.id].status is TaskStatus.RUNNING and by_id[t1.id].gpu_ids == [0, 1, 2, 3]
    assert by_id[t3.id].status is TaskStatus.QUEUED
    assert {u.name: u.used for u in rm2.usage()} == {"node-a": 4, "node-b": 2}

    # The restored queue keeps working: completing t2 starts t3 on node-b.
    rm2.complete(t2.id)
    assert rm2.get_task(t3.id).node == "node-b"
    # New tasks keep a monotonically increasing seq after restart (FIFO preserved).
    t4 = rm2.submit("d", 1)
    assert rm2.scheduler.get(t4.id).seq == 4


def test_restart_with_inconsistent_db_fails_loudly(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    repo = SqliteTaskRepository(db)
    repo.save(
        [
            Task("x", "x", 2, seq=1, status=TaskStatus.RUNNING, node="node-b", gpu_ids=[0, 1]),
            Task("y", "y", 1, seq=2, status=TaskStatus.RUNNING, node="node-b", gpu_ids=[1]),
        ]
    )
    with pytest.raises(AssertionError, match="node-b/1"):
        _rm(db)


class FlakyRepo(InMemoryTaskRepository):
    def __init__(self) -> None:
        super().__init__()
        self.fail = False

    def save(self, tasks: Iterable[Task]) -> None:
        if self.fail:
            raise OSError("disk full")
        super().save(tasks)


def test_failed_write_rolls_back_memory() -> None:
    repo = FlakyRepo()
    rm = SimulatedResourceManager(Scheduler(DEFAULT_NODES), repo)
    t = rm.submit("a", 4)
    repo.fail = True
    with pytest.raises(OSError):
        rm.complete(t.id)
    # Memory must not claim the GPUs are free when disk still says RUNNING.
    assert rm.get_task(t.id).status is TaskStatus.RUNNING
    assert {u.name: u.used for u in rm.usage()} == {"node-a": 4, "node-b": 0}


def test_simulated_executor_completes_after_duration() -> None:
    rm = SimulatedResourceManager(Scheduler(DEFAULT_NODES), InMemoryTaskRepository())
    a = rm.submit("a", 4, duration_s=10)
    b = rm.submit("b", 4)
    started = rm.get_task(a.id).started_at
    assert started is not None
    assert rm.tick(now=started + 5) == []
    done = rm.tick(now=started + 10)
    assert [t.id for t in done][:1] == [a.id]
    assert rm.get_task(b.id).status is TaskStatus.RUNNING

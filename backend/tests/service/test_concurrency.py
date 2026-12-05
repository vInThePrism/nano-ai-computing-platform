"""Concurrency (方向 A): many simultaneous submits must never over-allocate.

Also demonstrates *why* multiple replicas need either leader election or the
database as the source of truth: two lock-based managers sharing one DB file
each trust their own in-memory view and over-allocate.
"""

from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from miniai.core import DEFAULT_NODES, Scheduler, TaskStatus
from miniai.service import SimulatedResourceManager, TransactionalResourceManager
from miniai.store import SqliteTaskRepository


def _hammer(submit: object, n: int = 60) -> None:
    barrier = threading.Barrier(12)

    def one(i: int) -> None:
        if i < 12:
            barrier.wait()  # release the first 12 at exactly the same moment
        submit(f"t{i}", 1 + i % 3)  # type: ignore[operator]

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(one, range(n)))


def _assert_no_overallocation(tasks: list) -> None:  # type: ignore[type-arg]
    held: dict[tuple[str, int], str] = {}
    used = {"node-a": 0, "node-b": 0}
    for t in tasks:
        if t.status is TaskStatus.RUNNING:
            used[t.node] += t.gpus
            for i in t.gpu_ids:
                assert (t.node, i) not in held, f"GPU {t.node}/{i} double-allocated"
                held[(t.node, i)] = t.id
    assert used["node-a"] <= 4 and used["node-b"] <= 2, used


def test_lock_manager_under_concurrent_submits(tmp_path: Path) -> None:
    rm = SimulatedResourceManager(Scheduler(DEFAULT_NODES), SqliteTaskRepository(tmp_path / "a.db"))
    _hammer(lambda name, gpus: rm.submit(name, gpus))
    _assert_no_overallocation(rm.list_tasks())
    rm.scheduler.check_invariants()
    # what is on disk must equal what is in memory
    on_disk = {t.id: t.status for t in SqliteTaskRepository(tmp_path / "a.db").load_all()}
    assert on_disk == {t.id: t.status for t in rm.list_tasks()}


def test_transactional_replicas_share_one_db_safely(tmp_path: Path) -> None:
    db = tmp_path / "shared.db"
    # Two "replicas": separate connections, no shared Python state.
    replicas = [
        TransactionalResourceManager(
            DEFAULT_NODES, SqliteTaskRepository(db), lambda: Scheduler(DEFAULT_NODES)
        )
        for _ in range(2)
    ]
    counter = iter(range(10_000))
    lock = threading.Lock()

    def submit(name: str, gpus: int) -> None:
        with lock:
            k = next(counter)
        replicas[k % 2].submit(name, gpus)

    _hammer(submit)
    tasks = SqliteTaskRepository(db).load_all()
    assert len(tasks) == 60
    _assert_no_overallocation(tasks)


def test_two_lock_managers_on_one_db_are_unsafe(tmp_path: Path) -> None:
    """Negative control: this is the bug leader election exists to prevent.

    Replica b's in-memory scheduler never sees replica a's task, so it would hand
    node-a's GPUs out a second time. Here it is only *accidentally* stopped by the
    UNIQUE(seq) constraint (both replicas think they are issuing seq=1); the GPU
    conflict itself is invisible to b.
    """
    db = tmp_path / "shared.db"
    a = SimulatedResourceManager(Scheduler(DEFAULT_NODES), SqliteTaskRepository(db))
    b = SimulatedResourceManager(Scheduler(DEFAULT_NODES), SqliteTaskRepository(db))
    a.submit("from-replica-a", 4)
    assert {u.name: u.used for u in b.usage()} == {"node-a": 0, "node-b": 0}  # stale view
    with pytest.raises(sqlite3.IntegrityError):
        b.submit("from-replica-b", 4)

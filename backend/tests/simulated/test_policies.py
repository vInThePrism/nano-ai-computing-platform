"""Behavioural differences between placement and queueing strategies.

These tests document *why* the defaults were chosen (docs/adr/0003).
"""

from __future__ import annotations

from miniai.core import (
    DEFAULT_NODES,
    BestFit,
    FirstFit,
    Node,
    QueueingStrategy,
    Scheduler,
    TaskStatus,
    WorstFit,
)


def test_best_fit_avoids_fragmentation_first_fit_does_not() -> None:
    # A 1-GPU task arrives while both nodes are empty, then a 4-GPU task.
    best = Scheduler(DEFAULT_NODES, placement=BestFit())
    best.submit("small", "s", 1)
    best.submit("big", "b", 4)
    assert best.get("small").node == "node-b"  # packed into the smaller node
    assert best.get("big").status is TaskStatus.RUNNING

    first = Scheduler(DEFAULT_NODES, placement=FirstFit())
    first.submit("small", "s", 1)
    first.submit("big", "b", 4)
    assert first.get("small").node == "node-a"
    # 5 GPUs are free in total, but no single node has 4: fragmentation.
    assert first.get("big").status is TaskStatus.QUEUED


def test_worst_fit_spreads() -> None:
    s = Scheduler((Node("n1", 4), Node("n2", 4)), placement=WorstFit())
    s.submit("a", "a", 1)
    s.submit("b", "b", 1)
    assert {s.get("a").node, s.get("b").node} == {"n1", "n2"}


def _hol_setup(q: QueueingStrategy) -> Scheduler:
    """node-a busy with 3 GPUs; a 4-GPU task is at the head; a 1-GPU task behind it."""
    s = Scheduler(DEFAULT_NODES, queueing=q)
    s.submit("busy", "busy", 3)  # best-fit -> node-a (node-b too small)
    s.submit("big", "big", 4)  # cannot fit anywhere right now
    s.submit("small", "small", 1)
    return s


def test_strict_fifo_head_of_line_blocking() -> None:
    s = _hol_setup(QueueingStrategy.STRICT_FIFO)
    assert s.get("big").status is TaskStatus.QUEUED
    # node-b has 2 free GPUs, yet the small task waits behind the big one.
    assert s.get("small").status is TaskStatus.QUEUED


def test_best_effort_fifo_backfills_small_task() -> None:
    s = _hol_setup(QueueingStrategy.BEST_EFFORT_FIFO)
    assert s.get("small").status is TaskStatus.RUNNING
    assert s.get("small").node in {"node-a", "node-b"}


def test_best_effort_fifo_can_starve_big_task() -> None:
    s = Scheduler(DEFAULT_NODES, queueing=QueueingStrategy.BEST_EFFORT_FIFO)
    s.submit("blocker", "blocker", 3)  # node-a, 1 left
    s.submit("big", "big", 4)
    for i in range(5):
        s.submit(f"s{i}", "s", 1)
    # Small tasks fill every remaining GPU, including the last one on node-a.
    assert s.usage()[0].used == 4
    s.complete("blocker")
    # node-a now has 3 free, still not 4 because a small task backfilled it.
    assert s.get("big").status is TaskStatus.QUEUED


def test_backfill_reserve_protects_big_task() -> None:
    s = Scheduler(DEFAULT_NODES, queueing=QueueingStrategy.BACKFILL_RESERVE)
    s.submit("blocker", "blocker", 3)  # node-a, 1 left
    s.submit("big", "big", 4)  # reserves node-a
    for i in range(5):
        s.submit(f"s{i}", "s", 1)
    a, b = s.usage()
    assert a.reserved_for == "big"
    assert a.used == 3  # the free GPU on node-a was NOT backfilled
    assert b.used == 2  # small tasks still use node-b (no head-of-line blocking)
    s.complete("blocker")
    assert s.get("big").status is TaskStatus.RUNNING
    assert s.get("big").node == "node-a"


def test_priority_beats_fifo() -> None:
    s = Scheduler(DEFAULT_NODES)
    s.submit("busy", "busy", 4)
    s.submit("busy2", "busy2", 2)
    s.submit("low", "low", 1, priority=0)
    s.submit("high", "high", 1, priority=10)
    s.complete("busy2")
    assert s.get("high").status is TaskStatus.RUNNING

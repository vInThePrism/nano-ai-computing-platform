"""The six scenarios required by the assignment (任务三), one test each."""

from __future__ import annotations

import pytest

from miniai.core import (
    DEFAULT_NODES,
    InvalidRequestError,
    InvalidTransitionError,
    QueueingStrategy,
    Scheduler,
    TaskNotFoundError,
    TaskStatus,
)


@pytest.fixture(params=list(QueueingStrategy), ids=lambda q: q.value)
def sched(request: pytest.FixtureRequest) -> Scheduler:
    # Every queueing strategy must satisfy the required scenarios.
    return Scheduler(DEFAULT_NODES, queueing=request.param)


def used(s: Scheduler) -> dict[str, int]:
    return {u.name: u.used for u in s.usage()}


def test_1_four_gpu_task_lands_on_node_a(sched: Scheduler) -> None:
    sched.submit("t1", "train-4", 4)
    t1 = sched.get("t1")
    assert t1.status is TaskStatus.RUNNING
    assert t1.node == "node-a"
    assert t1.gpu_ids == [0, 1, 2, 3]
    assert used(sched) == {"node-a": 4, "node-b": 0}


def test_2_two_gpu_task_lands_on_node_b(sched: Scheduler) -> None:
    sched.submit("t1", "train-4", 4)
    sched.submit("t2", "train-2", 2)
    t2 = sched.get("t2")
    assert (t2.status, t2.node, t2.gpu_ids) == (TaskStatus.RUNNING, "node-b", [0, 1])
    assert used(sched) == {"node-a": 4, "node-b": 2}


def test_3_one_gpu_task_queues_when_cluster_full(sched: Scheduler) -> None:
    sched.submit("t1", "train-4", 4)
    sched.submit("t2", "train-2", 2)
    sched.submit("t3", "train-1", 1)
    t3 = sched.get("t3")
    assert t3.status is TaskStatus.QUEUED
    assert t3.node is None and t3.gpu_ids == []
    assert t3.reason and "waiting" in t3.reason
    assert used(sched) == {"node-a": 4, "node-b": 2}


def test_4_completion_releases_gpus_and_queued_task_starts(sched: Scheduler) -> None:
    sched.submit("t1", "train-4", 4)
    sched.submit("t2", "train-2", 2)
    sched.submit("t3", "train-1", 1)

    changed = sched.complete("t1")

    assert sched.get("t1").status is TaskStatus.COMPLETED
    t3 = sched.get("t3")
    assert t3.status is TaskStatus.RUNNING and t3.node == "node-a"
    assert {t.id for t in changed} == {"t1", "t3"}
    assert used(sched) == {"node-a": 1, "node-b": 2}
    sched.check_invariants()


@pytest.mark.parametrize("first", ["complete", "cancel"])
@pytest.mark.parametrize("second", ["complete", "cancel"])
def test_5_repeated_complete_or_cancel_never_double_releases(
    sched: Scheduler, first: str, second: str
) -> None:
    sched.submit("t1", "train-4", 4)
    sched.submit("t2", "train-2", 2)
    sched.submit("t3", "train-4b", 4)  # queued behind t1
    getattr(sched, first)("t1")
    assert sched.get("t3").status is TaskStatus.RUNNING
    before = used(sched)

    with pytest.raises(InvalidTransitionError):
        getattr(sched, second)("t1")

    # Nothing changed: node-a still fully owned by t3, no phantom free GPUs.
    assert used(sched) == before == {"node-a": 4, "node-b": 2}
    sched.check_invariants()


def test_5b_cancel_queued_task_releases_nothing(sched: Scheduler) -> None:
    sched.submit("t1", "train-4", 4)
    sched.submit("t2", "train-4b", 4)
    sched.cancel("t2")
    assert sched.get("t2").status is TaskStatus.CANCELED
    assert used(sched) == {"node-a": 4, "node-b": 0}


@pytest.mark.parametrize(
    "gpus",
    [0, -1, 5, 100, 1.5, "2", None, True],
    ids=["zero", "negative", "over-max-node", "huge", "float", "string", "none", "bool"],
)
def test_6_invalid_gpu_requests_are_rejected(sched: Scheduler, gpus: object) -> None:
    with pytest.raises(InvalidRequestError):
        sched.submit("t1", "bad", gpus)  # type: ignore[arg-type]
    assert sched.tasks() == []


@pytest.mark.parametrize("name", ["", "   "])
def test_6_empty_name_rejected(sched: Scheduler, name: str) -> None:
    with pytest.raises(InvalidRequestError):
        sched.submit("t1", name, 1)


@pytest.mark.parametrize("op", ["complete", "cancel", "get"])
def test_6_unknown_task_is_not_found(sched: Scheduler, op: str) -> None:
    with pytest.raises(TaskNotFoundError):
        getattr(sched, op)("nope")


def test_6_complete_queued_task_is_invalid_transition(sched: Scheduler) -> None:
    sched.submit("t1", "train-4", 4)
    sched.submit("t2", "train-4b", 4)
    with pytest.raises(InvalidTransitionError):
        sched.complete("t2")

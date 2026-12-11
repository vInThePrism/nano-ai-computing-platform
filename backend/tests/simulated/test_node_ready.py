"""Node Ready / NotReady in the simulated backend.

New behaviour: nodes are Ready by default; a NotReady node takes no *new*
placements, but tasks already running there keep their GPUs.

Regression guards: the places where "filter out NotReady nodes" most easily
breaks existing logic (reservation, queue reason, 422 validation, backfill after
release, restart recovery, config plumbing, default two-node behaviour).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from miniai.core import (
    DEFAULT_NODES,
    PLACEMENTS,
    InvalidRequestError,
    Node,
    QueueingStrategy,
    Scheduler,
    TaskStatus,
)
from miniai.service import SimulatedResourceManager
from miniai.settings import NodeSpec, Settings
from miniai.store import SqliteTaskRepository

NOT_READY_B = (Node("node-a", 4), Node("node-b", 2, ready=False))


@pytest.fixture(params=list(QueueingStrategy), ids=lambda q: q.value)
def queueing(request: pytest.FixtureRequest) -> QueueingStrategy:
    return request.param  # type: ignore[no-any-return]


@pytest.fixture(params=sorted(PLACEMENTS), ids=str)
def placement(request: pytest.FixtureRequest) -> str:
    return request.param  # type: ignore[no-any-return]


def used(s: Scheduler) -> dict[str, int]:
    return {u.name: u.used for u in s.usage()}


def fill_node_a(s: Scheduler) -> None:
    for i in range(4):
        s.submit(f"a{i}", f"one-{i}", 1)


# ------------------------------------------------------------------ new feature
def test_nodes_are_ready_by_default() -> None:
    assert all(n.ready for n in DEFAULT_NODES)
    assert Node("x", 1).ready is True
    assert all(u.ready for u in Scheduler(DEFAULT_NODES).usage())


def test_one_gpu_task_queues_when_a_is_full_and_idle_b_is_not_ready(
    queueing: QueueingStrategy, placement: str
) -> None:
    """The acceptance scenario, under every queueing x placement combination."""
    s = Scheduler(NOT_READY_B, placement=PLACEMENTS[placement](), queueing=queueing)
    fill_node_a(s)
    assert used(s) == {"node-a": 4, "node-b": 0}

    s.submit("t", "one-more", 1)
    t = s.get("t")
    assert t.status is TaskStatus.QUEUED
    assert (t.node, t.gpu_ids) == (None, [])
    # The four running tasks keep exactly what they had.
    assert sorted(i for k in range(4) for i in s.get(f"a{k}").gpu_ids) == [0, 1, 2, 3]
    assert all(s.get(f"a{k}").node == "node-a" for k in range(4))
    s.check_invariants()


def test_not_ready_node_takes_no_placement_even_when_preferred() -> None:
    # best-fit would normally pick node-b (2 free) for a 2-GPU task.
    s = Scheduler(NOT_READY_B)
    s.submit("t", "two", 2)
    assert (s.get("t").node, s.get("t").gpu_ids) == ("node-a", [0, 1])


def test_marking_node_not_ready_keeps_running_tasks() -> None:
    s = Scheduler(DEFAULT_NODES)
    s.submit("big", "four", 4)
    s.submit("b", "two", 2)
    assert s.get("b").node == "node-b"

    assert s.set_node_ready("node-b", False) == []
    b = s.get("b")
    assert (b.status, b.node, b.gpu_ids) == (TaskStatus.RUNNING, "node-b", [0, 1])
    assert used(s) == {"node-a": 4, "node-b": 2}
    assert {u.name: u.ready for u in s.usage()} == {"node-a": True, "node-b": False}
    s.check_invariants()

    # The task can still finish normally; its GPUs are released but not reused.
    s.submit("q", "one", 1)
    s.complete("b")
    assert used(s)["node-b"] == 0
    assert s.get("q").status is TaskStatus.QUEUED


def test_becoming_ready_triggers_a_scheduling_pass(queueing: QueueingStrategy) -> None:
    s = Scheduler(NOT_READY_B, queueing=queueing)
    fill_node_a(s)
    s.submit("t", "one", 1)
    assert s.get("t").status is TaskStatus.QUEUED

    started = s.set_node_ready("node-b", True)
    assert [t.id for t in started] == ["t"]
    assert (s.get("t").node, s.get("t").gpu_ids) == ("node-b", [0])


def test_set_node_ready_unknown_node() -> None:
    with pytest.raises(InvalidRequestError, match="unknown node"):
        Scheduler(DEFAULT_NODES).set_node_ready("nope", False)


def test_set_node_ready_is_idempotent() -> None:
    s = Scheduler(DEFAULT_NODES)
    assert s.set_node_ready("node-a", True) == []
    s.set_node_ready("node-b", False)
    assert s.set_node_ready("node-b", False) == []
    assert [n.ready for n in s.nodes] == [True, False]


# ------------------------------------------------------- regression / breakage
def test_reservation_never_lands_on_a_not_ready_node() -> None:
    """BackfillReserve must reserve a node that can actually run the big task.

    a: 4 GPUs, 3 used; b: 2 GPUs idle but NotReady. A 2-GPU task is blocked.
    Reserving node-b (most free) would be useless, and node-a would keep being
    backfilled by 1-GPU tasks forever.
    """
    s = Scheduler(NOT_READY_B, queueing=QueueingStrategy.BACKFILL_RESERVE)
    for i in range(3):
        s.submit(f"a{i}", "one", 1)
    s.submit("big", "two", 2)
    assert s.get("big").status is TaskStatus.QUEUED
    reserved = {u.name: u.reserved_for for u in s.usage()}
    assert reserved == {"node-a": "big", "node-b": None}

    s.submit("small", "one", 1)  # must not backfill the last free GPU on node-a
    assert s.get("small").status is TaskStatus.QUEUED

    s.complete("a0")
    assert s.get("big").status is TaskStatus.RUNNING and s.get("big").node == "node-a"


def test_no_reservation_when_no_ready_node_can_host_task() -> None:
    nodes = (Node("node-a", 4, ready=False), Node("node-b", 2))
    s = Scheduler(nodes, queueing=QueueingStrategy.BACKFILL_RESERVE)
    s.submit("big", "four", 4)  # only node-a is big enough, and it is NotReady
    assert s.get("big").status is TaskStatus.QUEUED
    assert all(u.reserved_for is None for u in s.usage())
    # Small tasks are not blocked behind an unplaceable reservation.
    s.submit("small", "one", 1)
    assert s.get("small").node == "node-b"


def test_queue_reason_ignores_free_gpus_on_not_ready_nodes() -> None:
    s = Scheduler(NOT_READY_B)
    fill_node_a(s)
    s.submit("t", "one", 1)
    reason = s.get("t").reason or ""
    assert "max free now: 0" in reason
    assert "node-b" in reason and "NotReady" in reason


def test_request_larger_than_ready_nodes_still_queues_not_422() -> None:
    """NotReady is temporary: a 4-GPU task must wait for node-a, not be rejected."""
    s = Scheduler((Node("node-a", 4, ready=False), Node("node-b", 2)))
    s.submit("big", "four", 4)
    assert s.get("big").status is TaskStatus.QUEUED
    with pytest.raises(InvalidRequestError):
        s.submit("huge", "five", 5)  # larger than every node, ready or not


def test_release_backfills_onto_ready_node_only(queueing: QueueingStrategy) -> None:
    s = Scheduler(NOT_READY_B, queueing=queueing)
    fill_node_a(s)
    s.submit("t", "one", 1)
    s.cancel("a2")
    t = s.get("t")
    assert (t.status, t.node, t.gpu_ids) == (TaskStatus.RUNNING, "node-a", [2])
    assert used(s) == {"node-a": 4, "node-b": 0}


def test_restore_keeps_running_task_on_not_ready_node(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    rm = SimulatedResourceManager(Scheduler(DEFAULT_NODES), SqliteTaskRepository(db))
    rm.submit("a", 4)
    b = rm.submit("b", 2)
    rm.close()

    # Restart with node-b configured NotReady: b keeps its GPUs, nothing new lands.
    rm2 = SimulatedResourceManager(Scheduler(NOT_READY_B), SqliteTaskRepository(db))
    got = rm2.get_task(b.id)
    assert (got.status, got.node, got.gpu_ids) == (TaskStatus.RUNNING, "node-b", [0, 1])
    rm2.complete(b.id)
    q = rm2.submit("c", 1)
    assert rm2.get_task(q.id).status is TaskStatus.QUEUED
    rm2.scheduler.check_invariants()
    rm2.close()


def test_settings_default_nodes_are_ready_and_ready_is_configurable() -> None:
    assert all(n.ready for n in Settings().nodes)
    spec = NodeSpec(name="node-b", gpus=2, ready=False)
    assert spec.ready is False


def test_app_passes_node_readiness_from_settings(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from miniai.api.app import create_app

    settings = Settings(
        db_path=str(tmp_path / "x.db"),
        nodes=[NodeSpec(name="node-a", gpus=4), NodeSpec(name="node-b", gpus=2, ready=False)],
    )
    with TestClient(create_app(settings)) as c:
        for i in range(4):
            assert c.post("/api/v1/tasks", json={"name": f"t{i}", "gpus": 1}).status_code == 201
        r = c.post("/api/v1/tasks", json={"name": "t4", "gpus": 1}).json()
        assert r["status"] == "QUEUED"
        nodes = {n["name"]: n["used"] for n in c.get("/api/v1/nodes").json()}
        assert nodes == {"node-a": 4, "node-b": 0}

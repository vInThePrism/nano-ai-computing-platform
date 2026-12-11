"""End-to-end: the six required scenarios against a real API server.

Needs a cluster prepared by ``make cluster-up`` (KWOK fake GPU nodes node-a=4,
node-b=2; Kueue optional). Skipped unless MINIAI_E2E=1. CI runs it on kind.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator

import pytest

from miniai.core import InvalidRequestError, InvalidTransitionError, TaskStatus

pytestmark = pytest.mark.skipif(os.environ.get("MINIAI_E2E") != "1", reason="set MINIAI_E2E=1")

NS = os.environ.get("MINIAI_E2E_NAMESPACE", "miniai")


def _kueue_installed() -> bool:
    from kubernetes import client

    from miniai.k8s.manager import load_kube_config

    try:
        client.ApiextensionsV1Api(load_kube_config()).read_custom_resource_definition(
            "workloads.kueue.x-k8s.io"
        )
        return True
    except Exception:
        return False


@pytest.fixture(params=["native", "platform", "kueue"])
def rm(request: pytest.FixtureRequest) -> Iterator[object]:

    from miniai.k8s import KubernetesResourceManager, QueueMode
    from miniai.k8s.manager import load_kube_config

    if request.param == "kueue" and not _kueue_installed():
        pytest.skip("Kueue not installed")
    api = load_kube_config()
    _delete_all_tasks(api)
    m = KubernetesResourceManager(QueueMode(request.param), namespace=NS)
    yield m
    m.close()
    # Leave the cluster empty: later steps (e.g. CI's deploy smoke test) need free GPUs.
    _delete_all_tasks(api)


def _delete_all_tasks(api: object) -> None:
    from kubernetes import client

    batch, core = client.BatchV1Api(api), client.CoreV1Api(api)
    selector = "app.kubernetes.io/managed-by=miniai"
    batch.delete_collection_namespaced_job(
        NS, label_selector=selector, propagation_policy="Background"
    )
    _eventually(lambda: not batch.list_namespaced_job(NS, label_selector=selector).items)
    _eventually(lambda: not core.list_namespaced_pod(NS, label_selector=selector).items)


def _eventually(pred: object, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():  # type: ignore[operator]
            return
        time.sleep(0.2)
    raise AssertionError("condition not met in time")


def test_required_scenarios(rm: object) -> None:
    from miniai.k8s import KubernetesResourceManager

    assert isinstance(rm, KubernetesResourceManager)

    def status(tid: str) -> tuple[TaskStatus, str | None]:
        t = rm.get_task(tid)
        return t.status, t.node

    # 1. 4-GPU -> node-a
    t1 = rm.submit("train-4", 4)
    _eventually(lambda: status(t1.id) == (TaskStatus.RUNNING, "node-a"))
    # 2. 2-GPU -> node-b
    t2 = rm.submit("train-2", 2)
    _eventually(lambda: status(t2.id) == (TaskStatus.RUNNING, "node-b"))
    # 3. 1-GPU -> queued, with a reason explaining why
    t3 = rm.submit("train-1", 1)
    time.sleep(2)
    assert rm.get_task(t3.id).status is TaskStatus.QUEUED
    assert rm.get_task(t3.id).reason
    # 4. complete t1 -> t3 is scheduled automatically onto node-a
    rm.complete(t1.id)
    _eventually(lambda: rm.get_task(t1.id).status is TaskStatus.COMPLETED)
    _eventually(lambda: status(t3.id) == (TaskStatus.RUNNING, "node-a"))
    # 5. repeating complete / cancel is rejected and frees nothing
    before = {u.name: u.used for u in rm.usage()}
    with pytest.raises(InvalidTransitionError):
        rm.complete(t1.id)
    with pytest.raises(InvalidTransitionError):
        rm.cancel(t1.id)
    assert {u.name: u.used for u in rm.usage()} == before == {"node-a": 1, "node-b": 2}
    # cancel a running task releases its GPUs
    rm.cancel(t2.id)
    _eventually(lambda: {u.name: u.used for u in rm.usage()}["node-b"] == 0)
    # 6. invalid requests
    for gpus in (0, -1, 5):
        with pytest.raises(InvalidRequestError):
            rm.submit("bad", gpus)


def test_kueue_priority_preemption() -> None:
    """kueue mode: priority reaches Kueue (WorkloadPriorityClass) and preempts.

    Regression: priority used to live only in a miniai.io/priority annotation,
    which Kueue never reads, so every task had the same priority.
    """
    from miniai.k8s import KubernetesResourceManager, QueueMode
    from miniai.k8s.manager import load_kube_config

    if not _kueue_installed():
        pytest.skip("Kueue not installed")
    api = load_kube_config()
    _delete_all_tasks(api)
    rm = KubernetesResourceManager(QueueMode.KUEUE, namespace=NS)
    try:
        low4 = rm.submit("batch-low-4", 4, priority=10)
        low2 = rm.submit("batch-low-2", 2, priority=10)
        _eventually(lambda: rm.get_task(low4.id).status is TaskStatus.RUNNING)
        _eventually(lambda: rm.get_task(low2.id).status is TaskStatus.RUNNING)
        high = rm.submit("prod-high-4", 4, priority=90)
        _eventually(lambda: rm.get_task(high.id).status is TaskStatus.RUNNING, timeout=60)
        evicted = rm.get_task(low4.id)
        assert evicted.status is TaskStatus.QUEUED
        assert evicted.reason and "preempted" in evicted.reason
        # the 2-GPU low-priority task was not needed for the 4 GPUs and keeps running
        assert rm.get_task(low2.id).status is TaskStatus.RUNNING
    finally:
        rm.close()
        _delete_all_tasks(api)


def test_fragmented_cluster_reason_differs_by_mode(rm: object) -> None:
    """STEP 4 contrast: node-a has 1 free, node-b has 2 free, a 3-GPU task arrives.

    3 GPUs are free in total but no single node has 3. Every mode keeps the task
    QUEUED; what differs is *who* holds it back and what the user is told:

    * kueue    - never admitted (TAS: no single kubernetes.io/hostname domain fits),
                 so no Pod exists and no GPU quota is held; reason from the Workload.
    * native   - the Pod exists and sits Pending; the reason is kube-scheduler's
                 "Insufficient nvidia.com/gpu", which does not say it is fragmentation.
    * platform - our own scheduler explains it (max free GPUs on one node).
    """
    from miniai.k8s import KubernetesResourceManager, QueueMode

    assert isinstance(rm, KubernetesResourceManager)
    first = rm.submit("hold-3", 3)
    _eventually(lambda: rm.get_task(first.id).node == "node-a")
    frag = rm.submit("frag-3", 3)
    time.sleep(3)
    t = rm.get_task(frag.id)
    assert t.status is TaskStatus.QUEUED
    reason = t.reason or ""
    print(f"{rm.mode.value}: {reason}")
    if rm.mode is QueueMode.KUEUE:
        assert reason.startswith("Kueue:") and "topology" in reason.lower()
        assert not [
            p
            for p in rm.pods.items()
            if (p["metadata"].get("labels") or {}).get("miniai.io/task-id") == frag.id
        ]
    elif rm.mode is QueueMode.NATIVE:
        assert reason.startswith("Pending (kube-scheduler)")
        assert "nvidia.com/gpu" in reason
    else:
        assert reason.startswith("platform scheduler:")

"""Unit tests for Task <-> Kubernetes object mapping (no cluster needed)."""

from __future__ import annotations

from typing import Any

import pytest

from miniai.core import Node, TaskStatus
from miniai.k8s.objects import (
    A_CANCELED,
    A_DURATION,
    GPU,
    HOSTNAME,
    KUEUE_QUEUE,
    KUEUE_TAS_REQUIRED,
    JobSpec,
    QueueMode,
    build_job,
    gpu_nodes,
    node_usage,
    task_from_job,
)

SPEC = JobSpec("abc123", "llama sft", 2, priority=3, duration_s=1.5, seq=7)


def test_native_job_runs_immediately() -> None:
    job = build_job(SPEC, QueueMode.NATIVE, "miniai")
    assert job["metadata"]["name"] == "task-abc123"
    assert job["spec"]["suspend"] is False
    assert job["spec"]["backoffLimit"] == 3
    c = job["spec"]["template"]["spec"]["containers"][0]
    assert c["resources"]["limits"] == {GPU: "2"}
    assert job["spec"]["template"]["metadata"]["annotations"][A_DURATION] == "1500ms"
    assert KUEUE_QUEUE not in job["metadata"]["labels"]


@pytest.mark.parametrize("mode", [QueueMode.KUEUE, QueueMode.PLATFORM])
def test_queue_modes_create_suspended_jobs(mode: QueueMode) -> None:
    assert build_job(SPEC, mode, "miniai")["spec"]["suspend"] is True


def test_kueue_job_has_queue_label_and_tas_annotation() -> None:
    job = build_job(SPEC, QueueMode.KUEUE, "miniai", local_queue="gpu-queue")
    assert job["metadata"]["labels"][KUEUE_QUEUE] == "gpu-queue"
    assert job["spec"]["template"]["metadata"]["annotations"][KUEUE_TAS_REQUIRED] == HOSTNAME


def test_real_cluster_jobs_have_no_kwok_toleration() -> None:
    job = build_job(SPEC, QueueMode.NATIVE, "miniai", simulate=False)
    keys = {t["key"] for t in job["spec"]["template"]["spec"]["tolerations"]}
    assert "kwok.x-k8s.io/node" not in keys


def test_node_disruption_does_not_fail_the_task() -> None:
    job = build_job(SPEC, QueueMode.NATIVE, "miniai")
    rule = job["spec"]["podFailurePolicy"]["rules"][0]
    assert rule == {"action": "Ignore", "onPodConditions": [{"type": "DisruptionTarget"}]}
    assert job["spec"]["template"]["spec"]["restartPolicy"] == "Never"  # required by the policy


# ---------------------------------------------------------------- status mapping
def _job(**over: Any) -> dict[str, Any]:
    job = build_job(SPEC, QueueMode.PLATFORM, "miniai")
    job["metadata"]["creationTimestamp"] = "2026-12-05T08:00:00Z"
    job["status"] = {}
    for k, v in over.items():
        if k == "suspend":
            job["spec"]["suspend"] = v
        elif k == "annotations":
            job["metadata"]["annotations"].update(v)
        else:
            job["status"][k] = v
    return job


def _pod(node: str | None = None, phase: str = "Pending", msg: str | None = None) -> dict[str, Any]:
    pod: dict[str, Any] = {
        "metadata": {"name": "p", "creationTimestamp": "2026-12-05T08:00:01Z"},
        "spec": {"nodeName": node} if node else {},
        "status": {"phase": phase, "startTime": "2026-12-05T08:00:02Z"},
    }
    if msg:
        pod["status"]["conditions"] = [{"type": "PodScheduled", "status": "False", "message": msg}]
    return pod


def test_suspended_job_is_queued_with_queue_reason() -> None:
    t = task_from_job(_job(suspend=True), [], queue_reason="Kueue: insufficient quota")
    assert (t.status, t.reason, t.node) == (TaskStatus.QUEUED, "Kueue: insufficient quota", None)
    assert (t.id, t.name, t.gpus, t.priority, t.seq) == ("abc123", "llama sft", 2, 3, 7)
    assert t.duration_s == 1.5


def test_unschedulable_pod_is_queued_with_scheduler_message() -> None:
    msg = "0/2 nodes are available: 2 Insufficient nvidia.com/gpu."
    t = task_from_job(_job(suspend=False), [_pod(msg=msg)])
    assert t.status is TaskStatus.QUEUED
    assert t.reason == f"Pending (kube-scheduler): {msg}"


def test_bound_pod_is_running() -> None:
    t = task_from_job(_job(suspend=False), [_pod("node-a", "Running")])
    assert (t.status, t.node) == (TaskStatus.RUNNING, "node-a")


def test_complete_and_failed_conditions() -> None:
    done = {"type": "Complete", "status": "True", "lastTransitionTime": "2026-12-05T08:01:00Z"}
    t = task_from_job(_job(suspend=False, conditions=[done]), [_pod("node-a", "Succeeded")])
    assert t.status is TaskStatus.COMPLETED and t.finished_at is not None
    failed = {"type": "Failed", "status": "True", "reason": "BackoffLimitExceeded", "message": "x"}
    t = task_from_job(_job(suspend=False, conditions=[failed]), [])
    assert t.status is TaskStatus.FAILED and "BackoffLimitExceeded" in (t.reason or "")


def test_canceled_annotation_wins_over_failed_condition() -> None:
    # cancel uses activeDeadlineSeconds, so the Job ends Failed/DeadlineExceeded
    failed = {"type": "Failed", "status": "True", "reason": "DeadlineExceeded"}
    t = task_from_job(
        _job(suspend=False, conditions=[failed], annotations={A_CANCELED: "1764921600.0"}), []
    )
    assert t.status is TaskStatus.CANCELED


def test_gpu_nodes_and_usage() -> None:
    nodes = gpu_nodes(
        [
            {"metadata": {"name": "cpu-only"}, "status": {"allocatable": {"cpu": "8"}}},
            {"metadata": {"name": "node-b"}, "status": {"allocatable": {GPU: "2"}}},
            {
                "metadata": {"name": "node-a", "labels": {"nvidia.com/gpu.product": "A100"}},
                "status": {"allocatable": {GPU: "4"}},
            },
        ]
    )
    assert nodes == [Node("node-a", 4, "A100"), Node("node-b", 2, "nvidia")]
    usage = node_usage(nodes, [("node-a", "t1", 1), ("node-a", "t2", 2)], {"node-b": "t9"})
    assert usage[0].allocations == {0: "t1", 1: "t2", 2: "t2"} and usage[0].free == 1
    assert usage[1].reserved_for == "t9" and usage[1].used == 0

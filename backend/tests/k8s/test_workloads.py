"""Pure mapping tests: TrainingJob -> batch/v1 Job (no cluster needed)."""

from __future__ import annotations

import pytest

from miniai.k8s.objects import JobSpec, QueueMode, build_job, priority_tier
from miniai.k8s.workloads import Admission, Topology, TrainingJob, build_training_job


def test_gang_is_one_indexed_job() -> None:
    job = build_training_job(
        TrainingJob("llm", "research", replicas=4, gpus_per_replica=8), Admission.KUEUE
    )
    spec = job["spec"]
    assert job["metadata"]["namespace"] == "team-research"
    assert spec["completionMode"] == "Indexed"
    assert spec["parallelism"] == spec["completions"] == 4
    assert spec["suspend"] is True
    limits = spec["template"]["spec"]["containers"][0]["resources"]["limits"]
    assert limits == {"nvidia.com/gpu": "8"}


def test_kueue_job_carries_queue_and_workload_priority() -> None:
    job = build_training_job(TrainingJob("x", "quant", priority="high"), Admission.KUEUE)
    labels = job["metadata"]["labels"]
    assert labels["kueue.x-k8s.io/queue-name"] == "gpu"
    assert labels["kueue.x-k8s.io/priority-class"] == "miniai-high"
    assert "priorityClassName" not in job["spec"]["template"]["spec"]


def test_native_job_uses_pod_priority_and_is_not_queued() -> None:
    job = build_training_job(TrainingJob("x", "quant", priority="high"), Admission.NATIVE)
    assert job["spec"]["suspend"] is False
    assert "kueue.x-k8s.io/queue-name" not in job["metadata"]["labels"]
    assert job["spec"]["template"]["spec"]["priorityClassName"] == "miniai-pod-high"


@pytest.mark.parametrize(
    ("topo", "key", "value"),
    [
        (
            Topology.required("rack"),
            "kueue.x-k8s.io/podset-required-topology",
            "cloud.miniai.io/rack",
        ),
        (
            Topology.preferred("host"),
            "kueue.x-k8s.io/podset-preferred-topology",
            "kubernetes.io/hostname",
        ),
    ],
)
def test_topology_annotation(topo: Topology, key: str, value: str) -> None:
    job = build_training_job(TrainingJob("x", "r", topology=topo), Admission.KUEUE)
    assert job["spec"]["template"]["metadata"]["annotations"][key] == value


def test_dra_claim_replaces_gpu_count() -> None:
    job = build_training_job(
        TrainingJob("x", "r", resource_claim_template="nvlink-4"), Admission.KUEUE
    )
    pod = job["spec"]["template"]["spec"]
    assert pod["resourceClaims"] == [{"name": "gpus", "resourceClaimTemplateName": "nvlink-4"}]
    assert pod["containers"][0]["resources"] == {"claims": [{"name": "gpus"}]}


def test_node_loss_is_not_a_job_failure() -> None:
    job = build_training_job(TrainingJob("x", "r"), Admission.KUEUE)
    rules = job["spec"]["podFailurePolicy"]["rules"]
    assert rules[0] == {"action": "Ignore", "onPodConditions": [{"type": "DisruptionTarget"}]}


def test_signal_exit_codes_are_retried_not_fatal() -> None:
    """Preemption / suspension kill pods with 137; that must not fail the job."""
    job = build_training_job(TrainingJob("x", "r"), Admission.KUEUE)
    fail = job["spec"]["podFailurePolicy"]["rules"][1]
    assert fail["action"] == "FailJob"
    codes = set(fail["onExitCodes"]["values"])
    assert 1 in codes and 127 in codes
    assert not codes & {137, 143}


@pytest.mark.parametrize(
    ("value", "tier"),
    [(0, "low"), (29, "low"), (30, "normal"), (69, "normal"), (70, "high"), (100, "high")],
)
def test_platform_priority_maps_to_workload_priority_class(value: int, tier: str) -> None:
    assert priority_tier(value) == tier
    job = build_job(JobSpec("t1", "n", 1, priority=value), QueueMode.KUEUE, "miniai")
    assert job["metadata"]["labels"]["kueue.x-k8s.io/priority-class"] == f"miniai-{tier}"

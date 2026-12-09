"""Pure mapping tests: TrainingJob -> batch/v1 Job (no cluster needed)."""

from __future__ import annotations

import pytest

from miniai.k8s.objects import JobSpec, QueueMode, build_job, priority_tier
from miniai.k8s.workloads import (
    POD_GROUP_LABEL,
    SCHEDULER_NAME,
    WORKLOAD_POD_GROUP,
    Admission,
    Topology,
    TrainingJob,
    build_gang_group,
    build_ray_job,
    build_training_job,
)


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


def test_coscheduling_job_targets_second_scheduler_with_pod_group() -> None:
    job = TrainingJob("llm", "quant", replicas=4, gpus_per_replica=8)
    body = build_training_job(job, Admission.COSCHEDULING)
    tmpl = body["spec"]["template"]
    assert body["spec"]["suspend"] is False
    assert tmpl["spec"]["schedulerName"] == SCHEDULER_NAME
    assert tmpl["metadata"]["labels"][POD_GROUP_LABEL] == "llm"
    group = build_gang_group(job, Admission.COSCHEDULING)
    assert group is not None
    assert group["kind"] == "PodGroup"
    assert group["spec"]["minMember"] == 4


def test_workload_api_job_references_gang_workload() -> None:
    job = TrainingJob("llm", "quant", replicas=3, gpus_per_replica=8)
    body = build_training_job(job, Admission.WORKLOAD_API)
    pod = body["spec"]["template"]["spec"]
    assert "schedulerName" not in pod  # the stock scheduler's GangScheduling plugin
    assert pod["workloadRef"] == {"name": "llm", "podGroup": WORKLOAD_POD_GROUP}
    group = build_gang_group(job, Admission.WORKLOAD_API)
    assert group is not None
    assert group["apiVersion"] == "scheduling.k8s.io/v1alpha1"
    assert group["spec"]["podGroups"] == [
        {"name": WORKLOAD_POD_GROUP, "policy": {"gang": {"minCount": 3}}}
    ]


@pytest.mark.parametrize("admission", [Admission.KUEUE, Admission.NATIVE])
def test_admission_and_native_need_no_group_object(admission: Admission) -> None:
    assert build_gang_group(TrainingJob("x", "quant"), admission) is None


def test_elastic_pool_uses_burst_queue_and_pool_selector() -> None:
    body = build_training_job(TrainingJob("b", "research", pool="elastic"), Admission.KUEUE)
    pod = body["spec"]["template"]["spec"]
    assert body["metadata"]["labels"]["kueue.x-k8s.io/queue-name"] == "gpu-burst"
    assert pod["nodeSelector"] == {"miniai.io/pool": "elastic"}
    assert {
        "key": "miniai.io/pool",
        "operator": "Equal",
        "value": "elastic",
        "effect": "NoSchedule",
    } in pod["tolerations"]


def test_ray_job_is_one_kueue_workload_with_head_and_gpu_workers() -> None:
    body = build_ray_job(TrainingJob("sweep", "quant", replicas=2, gpus_per_replica=8))
    spec = body["spec"]
    assert body["metadata"]["labels"]["kueue.x-k8s.io/queue-name"] == "gpu"
    assert spec["suspend"] is True  # Kueue un-suspends it on admission
    assert spec["shutdownAfterJobFinishes"] is True  # required by Kueue's webhook
    assert spec["jobId"]  # leaves Waiting, where KubeRay ignores suspend
    cluster = spec["rayClusterSpec"]
    head = cluster["headGroupSpec"]["template"]["spec"]["containers"][0]
    assert "nvidia.com/gpu" not in head["resources"].get("limits", {})
    (workers,) = cluster["workerGroupSpecs"]
    assert workers["replicas"] == workers["minReplicas"] == workers["maxReplicas"] == 2
    w = workers["template"]["spec"]["containers"][0]
    assert w["resources"]["limits"]["nvidia.com/gpu"] == "8"
    assert workers["template"]["metadata"]["labels"]["miniai.io/job"] == "sweep"


def test_node_selector_merges_with_pool_and_cannot_override_it() -> None:
    kata = {"katacontainers.io/kata-runtime": "true"}
    job = TrainingJob("k", "research", node_selector={**kata, "miniai.io/pool": "x"})
    pod = build_training_job(job, Admission.KUEUE)["spec"]["template"]["spec"]
    assert pod["nodeSelector"] == {**kata, "miniai.io/pool": "lab"}


def test_rdma_rails_add_one_sriov_vf_per_rail_via_multus() -> None:
    body = build_training_job(TrainingJob("r", "research", 2, 8, rdma_rails=4), Admission.KUEUE)
    tmpl = body["spec"]["template"]
    c = tmpl["spec"]["containers"][0]
    assert tmpl["metadata"]["annotations"]["k8s.v1.cni.cncf.io/networks"] == (
        "rdma-rail-0,rdma-rail-1,rdma-rail-2,rdma-rail-3"
    )
    assert c["resources"]["limits"] == {
        "nvidia.com/gpu": "8",
        **{f"nvidia.com/rdma_rail_{i}": "1" for i in range(4)},
    }
    assert "IPC_LOCK" in c["securityContext"]["capabilities"]["add"]


def test_no_rdma_means_no_secondary_networks() -> None:
    tmpl = build_training_job(TrainingJob("r", "research"), Admission.KUEUE)["spec"]["template"]
    assert "k8s.v1.cni.cncf.io/networks" not in (tmpl["metadata"].get("annotations") or {})

"""Distributed training jobs: the AI-shaped workload model.

The take-home's ``Task`` is one pod on one node. Real training is a *gang*:
N workers x M GPUs that must all run at the same time (NCCL rendezvous waits
for every rank), should sit close together in the network, and is expensive to
kill. This module turns that model into Kubernetes objects:

    TrainingJob(replicas=4, gpus_per_replica=8, tenant="research",
                priority="high", topology=Topology.required("rack"))
        -> batch/v1 Job, completionMode Indexed, parallelism = completions = 4
           (one pod per rank, JOB_COMPLETION_INDEX = rank)

and lets the *same* job be run through two very different control planes:

* ``Admission.KUEUE`` - Job created suspended in the tenant's LocalQueue.
  Kueue admits the whole job or nothing (one Workload with podset count N),
  charges it to the tenant's quota, preempts it as a unit, and with TAS
  picks a rack where all N pods fit before un-suspending it.
* ``Admission.NATIVE`` - Job created running; kube-scheduler places each pod
  independently. Kept on purpose as the *contrast*: it is what produces
  partial gangs, deadlock and single-pod preemption in the lab scenarios.

Why an Indexed Job and not JobSet / PyTorchJob / RayJob: it is built in (no
extra operator in the lab), Kueue treats it as one gang, and every framework
operator ends up creating this same shape. The platform-level ``framework``
field is where PyTorchJob / RayJob would plug in (docs/adr/0009).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from miniai.k8s.job import DOMAIN, GPU, L_MANAGED, MANAGER, POD_FAILURE_POLICY
from miniai.k8s.kueue import KUEUE_QUEUE

L_JOB = f"{DOMAIN}/job"
L_TENANT = f"{DOMAIN}/tenant"
L_KIND = f"{DOMAIN}/kind"
A_DURATION = f"{DOMAIN}/duration"
KUEUE_PRIORITY = "kueue.x-k8s.io/priority-class"
TAS_REQUIRED = "kueue.x-k8s.io/podset-required-topology"
TAS_PREFERRED = "kueue.x-k8s.io/podset-preferred-topology"

# Not "default": Kueue's LocalQueueDefaulting would then capture the native-mode
# contrast Jobs (which deliberately carry no queue label) too.
LOCAL_QUEUE = "gpu"
POOL_LABEL = "miniai.io/pool"
Pool = Literal["lab", "elastic", "global"]
POOL_QUEUE: dict[str, str] = {"lab": LOCAL_QUEUE, "elastic": "gpu-burst", "global": "gpu-global"}
"""LocalQueue per node pool: the fixed lab pool; cloud burst nodes bought on
demand through a ProvisioningRequest (deploy/cluster/autoscaling/elastic.yaml);
or any worker datacenter through MultiKueue (deploy/cluster/multikueue/)."""


def pool_tolerations(pool: str) -> list[dict[str, str]]:
    return [
        {"key": "kwok.x-k8s.io/node", "operator": "Exists", "effect": "NoSchedule"},
        {"key": POOL_LABEL, "operator": "Equal", "value": pool, "effect": "NoSchedule"},
    ]


LAB_POOL = {POOL_LABEL: "lab"}
LAB_TOLERATIONS = pool_tolerations("lab")

# Topology levels -> node labels (must match deploy/cluster/lab/kueue.yaml Topology).
LEVELS: dict[str, str] = {
    "block": "cloud.miniai.io/block",
    "rack": "cloud.miniai.io/rack",
    "host": "kubernetes.io/hostname",
}

Priority = Literal["low", "normal", "high"]


class Admission(StrEnum):
    """Where the all-or-nothing decision for a gang is made."""

    KUEUE = "kueue"
    """Admission layer: Kueue un-suspends the whole Job once quota (and TAS) fit."""
    NATIVE = "native"
    """Nowhere: kube-scheduler places pods one by one (the contrast)."""
    COSCHEDULING = "coscheduling"
    """Scheduler layer, out-of-tree: miniai-scheduler (Coscheduling Permit +
    GangTopology Score) binds the PodGroup together or not at all."""
    WORKLOAD_API = "workload-api"
    """Scheduler layer, in-tree: Kubernetes 1.35 alpha Workload API +
    GangScheduling plugin of the stock kube-scheduler."""


SCHEDULER_NAME = "miniai-scheduler"
POD_GROUP_LABEL = "scheduling.x-k8s.io/pod-group"
WORKLOAD_POD_GROUP = "workers"


@dataclass(frozen=True, slots=True)
class Topology:
    mode: Literal["required", "preferred"]
    level: str

    @classmethod
    def required(cls, level: str) -> Topology:
        return cls("required", level)

    @classmethod
    def preferred(cls, level: str) -> Topology:
        return cls("preferred", level)

    def annotation(self) -> tuple[str, str]:
        key = TAS_REQUIRED if self.mode == "required" else TAS_PREFERRED
        return key, LEVELS[self.level]


MULTUS_NETWORKS = "k8s.v1.cni.cncf.io/networks"
RDMA_NAD_PREFIX = "rdma-rail-"
RDMA_RESOURCE_PREFIX = "nvidia.com/rdma_rail_"


@dataclass(frozen=True, slots=True)
class TrainingJob:
    name: str
    tenant: str
    replicas: int = 1
    gpus_per_replica: int = 8
    priority: Priority = "normal"
    topology: Topology | None = None
    duration_s: float | None = None
    """Simulated run time (KWOK finishes the pods). None: until completed."""
    resource_claim_template: str | None = None
    """DRA: request devices through a ResourceClaimTemplate instead of a GPU count."""
    node_name: str | None = None
    """Pin to one node (lab scenarios use it to create fragmentation on purpose)."""
    pool: Pool = "lab"
    runtime_class: str | None = None
    """e.g. "kata-qemu-nvidia-gpu" for VM-isolated tenants (lab scenario: kata)."""
    node_selector: dict[str, str] = field(default_factory=dict)
    """Extra node labels to require (merged into the pool selector)."""
    rdma_rails: int = 0
    """GPUDirect RDMA: one SR-IOV VF per rail (deploy/cluster/network/multus-sriov.yaml)."""
    """Extra node labels to require (merged into the pool selector)."""
    labels: dict[str, str] = field(default_factory=dict)
    scheduler_name: str | None = None
    """Pick a scheduler profile for a non-gang job, e.g. "miniai-scheduler" to get
    MostAllocated bin-packing instead of the default LeastAllocated spread."""

    @property
    def namespace(self) -> str:
        return f"team-{self.tenant}"

    @property
    def total_gpus(self) -> int:
        return self.replicas * self.gpus_per_replica


def build_training_job(job: TrainingJob, admission: Admission) -> dict[str, Any]:
    if job.replicas < 1 or job.gpus_per_replica < 0:
        raise ValueError("replicas must be >= 1 and gpus_per_replica >= 0")
    labels = {
        L_MANAGED: MANAGER,
        L_JOB: job.name,
        L_TENANT: job.tenant,
        L_KIND: "training",
        **job.labels,
    }
    pod_labels = dict(labels)
    pod_annotations: dict[str, str] = {}
    if job.duration_s is not None:
        pod_annotations[A_DURATION] = f"{int(job.duration_s * 1000)}ms"

    container: dict[str, Any] = {
        "name": "worker",
        "image": "busybox:1.36",
        # A real image would run torchrun with --node-rank=$JOB_COMPLETION_INDEX.
        "command": ["sh", "-c", "echo rank $JOB_COMPLETION_INDEX; sleep infinity"],
        "resources": {},
    }
    if job.resource_claim_template is None and job.gpus_per_replica:
        container["resources"] = {"limits": {GPU: str(job.gpus_per_replica)}}
    pod_spec: dict[str, Any] = {
        "restartPolicy": "Never",
        "containers": [container],
        "nodeSelector": {**job.node_selector, POOL_LABEL: job.pool},
        "tolerations": pool_tolerations(job.pool),
    }
    if job.resource_claim_template:
        container["resources"] = {"claims": [{"name": "gpus"}]}
        pod_spec["resourceClaims"] = [
            {"name": "gpus", "resourceClaimTemplateName": job.resource_claim_template}
        ]
    if job.node_name:
        pod_spec["nodeSelector"][LEVELS["host"]] = job.node_name
    if job.runtime_class:
        pod_spec["runtimeClassName"] = job.runtime_class
    if job.rdma_rails:
        # Secondary interfaces: the default (Cilium) network stays for control
        # traffic; NCCL gets one VF per rail through Multus + SR-IOV CNI.
        pod_annotations[MULTUS_NETWORKS] = ",".join(
            f"{RDMA_NAD_PREFIX}{i}" for i in range(job.rdma_rails)
        )
        limits = container["resources"].setdefault("limits", {})
        for i in range(job.rdma_rails):
            limits[f"{RDMA_RESOURCE_PREFIX}{i}"] = "1"
        # RDMA pins memory for DMA: needs IPC_LOCK (or a raised memlock limit).
        container["securityContext"] = {"capabilities": {"add": ["IPC_LOCK"]}}
        container["env"] = [{"name": "NCCL_IB_HCA", "value": "mlx5"}]

    if admission is Admission.KUEUE:
        labels[KUEUE_QUEUE] = POOL_QUEUE[job.pool]
        labels[KUEUE_PRIORITY] = f"miniai-{job.priority}"
        if job.topology:
            k, v = job.topology.annotation()
            pod_annotations[k] = v
    else:
        # Not queued by Kueue: kube-scheduler only knows pod priority.
        pod_spec["priorityClassName"] = (
            "miniai-pod-high" if job.priority == "high" else "miniai-pod-low"
        )
    if job.scheduler_name:
        pod_spec["schedulerName"] = job.scheduler_name
    if admission is Admission.COSCHEDULING:
        pod_spec["schedulerName"] = SCHEDULER_NAME
        pod_labels[POD_GROUP_LABEL] = job.name
    elif admission is Admission.WORKLOAD_API:
        pod_spec["workloadRef"] = {"name": job.name, "podGroup": WORKLOAD_POD_GROUP}

    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": job.name, "namespace": job.namespace, "labels": labels},
        "spec": {
            "suspend": admission is Admission.KUEUE,
            "completionMode": "Indexed",
            "parallelism": job.replicas,
            "completions": job.replicas,
            # Node loss is not a failure; exit 1-127 (the program's own error) fails
            # the job at once; signals (preemption/suspension kill pods with 137)
            # are retried. See objects.POD_FAILURE_POLICY.
            "backoffLimit": job.replicas * 2,
            "podFailurePolicy": POD_FAILURE_POLICY,
            "template": {
                "metadata": {"labels": pod_labels, "annotations": pod_annotations},
                "spec": pod_spec,
            },
        },
    }


def build_gang_group(job: TrainingJob, admission: Admission) -> dict[str, Any] | None:
    """The object that tells a scheduler-layer gang how many pods to wait for.

    Kueue needs none (the suspended Job *is* the gang); the two scheduler-layer
    implementations each need their own group object, created next to the Job.
    """
    labels = {L_MANAGED: MANAGER, L_JOB: job.name, L_TENANT: job.tenant}
    meta = {"name": job.name, "namespace": job.namespace, "labels": labels}
    if admission is Admission.COSCHEDULING:
        return {
            "apiVersion": "scheduling.x-k8s.io/v1alpha1",
            "kind": "PodGroup",
            "metadata": meta,
            "spec": {"minMember": job.replicas},
        }
    if admission is Admission.WORKLOAD_API:
        return {
            "apiVersion": "scheduling.k8s.io/v1alpha1",
            "kind": "Workload",
            "metadata": meta,
            "spec": {
                "podGroups": [
                    {"name": WORKLOAD_POD_GROUP, "policy": {"gang": {"minCount": job.replicas}}}
                ]
            },
        }
    return None


RAY_IMAGE = "rayproject/ray:2.52.0"


def build_ray_job(job: TrainingJob) -> dict[str, Any]:
    """The same gang as a KubeRay RayJob: 1 CPU head + ``replicas`` GPU workers.

    Kueue integrates RayJob natively: the head and the worker group become two
    PodSets of *one* Workload, admitted, charged and preempted together. When
    Kueue suspends the RayJob, KubeRay deletes the whole RayCluster.
    InteractiveMode: no submitter pod (the lab has no real Ray head to submit
    to); K8sJobMode would add one.
    """
    labels = {
        L_MANAGED: MANAGER,
        L_JOB: job.name,
        L_TENANT: job.tenant,
        L_KIND: "training",
        **job.labels,
    }

    def template(container: dict[str, Any]) -> dict[str, Any]:
        return {
            "metadata": {"labels": dict(labels)},
            "spec": {
                "containers": [container],
                "nodeSelector": {POOL_LABEL: job.pool},
                "tolerations": pool_tolerations(job.pool),
            },
        }

    head = {
        "name": "ray-head",
        "image": RAY_IMAGE,
        "resources": {"requests": {"cpu": "4", "memory": "16Gi"}},
    }
    worker = {
        "name": "ray-worker",
        "image": RAY_IMAGE,
        "resources": {"limits": {GPU: str(job.gpus_per_replica)}},
    }
    return {
        "apiVersion": "ray.io/v1",
        "kind": "RayJob",
        "metadata": {
            "name": job.name,
            "namespace": job.namespace,
            "labels": {
                **labels,
                KUEUE_QUEUE: POOL_QUEUE[job.pool],
                KUEUE_PRIORITY: f"miniai-{job.priority}",
            },
        },
        "spec": {
            "suspend": True,
            "submissionMode": "InteractiveMode",
            # The id the user passes to `ray job submit --submission-id`. Set up
            # front so KubeRay goes Waiting -> Running: in Waiting it ignores
            # spec.suspend, so Kueue could not preempt it (KubeRay 1.8).
            "jobId": f"{job.name}-1",
            # Kueue requires it: a finished job must give its GPUs back.
            "shutdownAfterJobFinishes": True,
            "rayClusterSpec": {
                "headGroupSpec": {"rayStartParams": {}, "template": template(head)},
                "workerGroupSpecs": [
                    {
                        "groupName": "gpu",
                        "replicas": job.replicas,
                        "minReplicas": job.replicas,
                        "maxReplicas": job.replicas,
                        "rayStartParams": {},
                        "template": template(worker),
                    }
                ],
            },
        },
    }

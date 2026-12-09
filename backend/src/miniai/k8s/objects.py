"""Pure translation between platform tasks and Kubernetes objects.

No API calls here, so every mapping rule is unit-testable with plain dicts
(camelCase, exactly as the API server returns them).

Task  ->  batch/v1 Job  (one Pod, restartPolicy Never, backoffLimit 0)

Why a Job and not a bare Pod: the Job controller gives us retries/backoff,
completion tracking, ``suspend`` (the hook every K8s batch queue - Kueue, our
platform queue - uses to hold a workload back) and ``ttlSecondsAfterFinished``.
See docs/adr/0006-kubernetes-integration.md.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from miniai.core import Node, NodeUsage, Task, TaskStatus

Obj = Mapping[str, Any]

GPU = "nvidia.com/gpu"
DOMAIN = "miniai.io"
L_MANAGED = "app.kubernetes.io/managed-by"
L_TASK_ID = f"{DOMAIN}/task-id"
L_MODE = f"{DOMAIN}/queueing"
A_NAME = f"{DOMAIN}/name"
A_PRIORITY = f"{DOMAIN}/priority"
A_CANCELED = f"{DOMAIN}/canceled-at"
A_COMPLETE = f"{DOMAIN}/complete"  # KWOK stage: pod -> Succeeded (simulated "complete")
A_DURATION = f"{DOMAIN}/duration"  # KWOK stage: pod -> Succeeded after this delay
A_SEQ = f"{DOMAIN}/seq"
KUEUE_QUEUE = "kueue.x-k8s.io/queue-name"
KUEUE_TAS_REQUIRED = "kueue.x-k8s.io/podset-required-topology"
KUEUE_PRIORITY_CLASS = "kueue.x-k8s.io/priority-class"
HOSTNAME = "kubernetes.io/hostname"
MANAGER = "miniai"


class QueueMode(StrEnum):
    NATIVE = "native"
    """Create the Job immediately; Pending pods wait in kube-scheduler's queue."""
    KUEUE = "kueue"
    """Create the Job suspended in a Kueue LocalQueue; Kueue admits it by quota."""
    PLATFORM = "platform"
    """Create the Job suspended; *our* scheduler picks a node, injects a
    nodeSelector and un-suspends it (the same mechanism Kueue uses)."""


@dataclass(frozen=True, slots=True)
class JobSpec:
    task_id: str
    name: str
    gpus: int
    priority: int = 0
    duration_s: float | None = None
    seq: int = 0


POD_FAILURE_POLICY: dict[str, Any] = {
    "rules": [
        {"action": "Ignore", "onPodConditions": [{"type": "DisruptionTarget"}]},
        {
            "action": "FailJob",
            "onExitCodes": {"operator": "In", "values": list(range(1, 128))},
        },
    ]
}


def priority_tier(value: int) -> str:
    """Platform priority 0-100 -> WorkloadPriorityClass tier (Kueue needs a named class)."""
    if value >= 70:
        return "high"
    if value >= 30:
        return "normal"
    return "low"


def job_name(task_id: str) -> str:
    return f"task-{task_id}"


def build_job(
    spec: JobSpec,
    mode: QueueMode,
    namespace: str,
    image: str = "busybox:1.36",
    local_queue: str = "gpu-queue",
    simulate: bool = True,
) -> dict[str, Any]:
    labels = {L_MANAGED: MANAGER, L_TASK_ID: spec.task_id, L_MODE: mode.value}
    pod_annotations: dict[str, str] = {}
    if spec.duration_s is not None:
        pod_annotations[A_DURATION] = f"{int(spec.duration_s * 1000)}ms"
    if mode is QueueMode.KUEUE:
        labels[KUEUE_QUEUE] = local_queue
        # Kueue ignores our annotation; it orders and preempts by the
        # WorkloadPriorityClass named in this label (deploy/cluster/priorities.yaml).
        labels[KUEUE_PRIORITY_CLASS] = f"miniai-{priority_tier(spec.priority)}"
        # Topology-Aware Scheduling: all pods of the PodSet on one host, so Kueue
        # only admits when a *single node* has room (quota alone is cluster-wide).
        pod_annotations[KUEUE_TAS_REQUIRED] = HOSTNAME

    pod_spec: dict[str, Any] = {
        "restartPolicy": "Never",
        "containers": [
            {
                "name": "main",
                "image": image,
                "command": ["sh", "-c", "echo simulated GPU task; sleep infinity"],
                # Extended resources: request must equal limit; setting limits is enough.
                "resources": {"limits": {GPU: str(spec.gpus)}},
            }
        ],
    }
    # Evict from a NotReady/unreachable node after 30s instead of the default 300s.
    pod_spec["tolerations"] = [
        {
            "key": f"node.kubernetes.io/{t}",
            "operator": "Exists",
            "effect": "NoExecute",
            "tolerationSeconds": 30,
        }
        for t in ("not-ready", "unreachable")
    ]
    if simulate:
        # Fake KWOK nodes carry this taint so real workloads never land on them.
        pod_spec["tolerations"].append(
            {"key": "kwok.x-k8s.io/node", "operator": "Exists", "effect": "NoSchedule"}
        )

    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": job_name(spec.task_id),
            "namespace": namespace,
            "labels": labels,
            "annotations": {
                A_NAME: spec.name,
                A_PRIORITY: str(spec.priority),
                A_SEQ: str(spec.seq),
            },
        },
        "spec": {
            # Queue modes hold the Job back until admitted. Native lets it go now.
            "suspend": mode is not QueueMode.NATIVE,
            "backoffLimit": 3,
            # Node failure recovery: a pod killed because its node died/was drained
            # gets condition DisruptionTarget. Ignore => not counted against
            # backoffLimit, the Job controller just creates a replacement pod.
            # Exit codes follow Kubeflow's ExitCode restart policy: 1-127 is the
            # program's own error (fail now, retrying will not help); 128+ means it
            # was killed by a signal (137 SIGKILL, 143 SIGTERM: preemption, OOM,
            # suspension), which is retried up to backoffLimit. Without that split a
            # task preempted by Kueue - whose pod exits 137 - would be marked FAILED.
            "podFailurePolicy": POD_FAILURE_POLICY,
            "ttlSecondsAfterFinished": 86_400,
            "template": {
                "metadata": {"labels": labels, "annotations": pod_annotations},
                "spec": pod_spec,
            },
        },
    }


# --------------------------------------------------------------- reading state
def _ts(value: str | None) -> float | None:
    if not value:
        return None
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _condition(obj: Obj, type_: str) -> Obj | None:
    for c in obj.get("status", {}).get("conditions") or []:
        if c.get("type") == type_ and c.get("status") == "True":
            return c  # type: ignore[no-any-return]
    return None


def gpu_request(pod_or_template: Obj) -> int:
    total = 0
    for c in pod_or_template.get("spec", {}).get("containers", []):
        res = c.get("resources", {})
        q = (res.get("limits") or {}).get(GPU) or (res.get("requests") or {}).get(GPU)
        total += int(q or 0)
    return total


def pod_is_active(pod: Obj) -> bool:
    return pod.get("status", {}).get("phase") not in {"Succeeded", "Failed"} and not pod.get(
        "metadata", {}
    ).get("deletionTimestamp")


def task_from_job(job: Obj, pods: Iterable[Obj], queue_reason: str | None = None) -> Task:
    """Derive the platform's view of a task from the Job and its Pods."""
    md = job["metadata"]
    ann = md.get("annotations") or {}
    spec = job.get("spec", {})
    template = spec.get("template", {})
    pods = sorted(pods, key=lambda p: p["metadata"].get("creationTimestamp") or "")
    pod = pods[-1] if pods else None
    node = pod.get("spec", {}).get("nodeName") if pod else None
    created = _ts(md.get("creationTimestamp")) or 0.0
    started = _ts(job.get("status", {}).get("startTime"))

    task = Task(
        id=md["labels"][L_TASK_ID],
        name=ann.get(A_NAME, md["name"]),
        gpus=gpu_request(template),
        priority=int(ann.get(A_PRIORITY, 0)),
        seq=int(ann.get(A_SEQ, 0)),
        created_at=created,
        node=node,
    )
    dur = (template.get("metadata", {}).get("annotations") or {}).get(A_DURATION)
    if dur and dur.endswith("ms"):
        task.duration_s = int(dur[:-2]) / 1000

    if ann.get(A_CANCELED):
        task.status = TaskStatus.CANCELED
        task.finished_at = float(ann[A_CANCELED])
        task.started_at = started
        return task
    if done := _condition(job, "Complete"):
        task.status = TaskStatus.COMPLETED
        task.started_at = started
        task.finished_at = _ts(done.get("lastTransitionTime"))
        return task
    if failed := _condition(job, "Failed"):
        task.status = TaskStatus.FAILED
        task.started_at = started
        task.finished_at = _ts(failed.get("lastTransitionTime"))
        task.reason = f"{failed.get('reason')}: {failed.get('message')}"
        return task

    if node and pod and pod_is_active(pod):
        task.status = TaskStatus.RUNNING
        task.started_at = _ts(pod.get("status", {}).get("startTime")) or started
        return task

    task.status = TaskStatus.QUEUED
    task.node = None
    if spec.get("suspend"):
        task.reason = queue_reason or "suspended: waiting to be admitted by the queue"
    elif pod is None:
        task.reason = "admitted: waiting for the Job controller to create the pod"
    else:
        sched = next(
            (
                c
                for c in pod.get("status", {}).get("conditions") or []
                if c["type"] == "PodScheduled"
            ),
            None,
        )
        msg = sched.get("message") if sched else None
        task.reason = f"Pending (kube-scheduler): {msg}" if msg else "Pending: not scheduled yet"
    return task


def gpu_nodes(nodes: Iterable[Obj]) -> list[Node]:
    out = []
    for n in nodes:
        alloc = int((n.get("status", {}).get("allocatable") or {}).get(GPU, 0))
        if alloc > 0:
            labels = n["metadata"].get("labels") or {}
            out.append(
                Node(n["metadata"]["name"], alloc, labels.get("nvidia.com/gpu.product", "nvidia"))
            )
    return sorted(out, key=lambda n: n.name)


def node_usage(
    nodes: Iterable[Node],
    holders: Iterable[tuple[str, str, int]],
    reserved: Mapping[str, str] | None = None,
) -> list[NodeUsage]:
    """Usage per node from (node, task_id, gpus) holders.

    Kubernetes does not tell the API which *physical* GPU indices a pod got (the
    device plugin decides; kubelet's PodResources API exposes it on the node), so
    indices here are assigned in order for display only.
    """
    by_node: dict[str, dict[int, str]] = {}
    for node, task_id, gpus in sorted(holders):
        slots = by_node.setdefault(node, {})
        start = len(slots)
        for i in range(start, start + gpus):
            slots[i] = task_id
    reserved = reserved or {}
    return [
        NodeUsage(
            name=n.name,
            capacity=n.gpus,
            gpu_model=n.gpu_model,
            allocations=by_node.get(n.name, {}),
            reserved_for=reserved.get(n.name),
        )
        for n in nodes
    ]

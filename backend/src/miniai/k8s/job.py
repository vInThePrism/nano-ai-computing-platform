"""STEP 2 — 任务变 Job：平台任务 -> batch/v1 Job 清单（纯函数，不调 API）。

Task  ->  batch/v1 Job  (one Pod, restartPolicy Never)

* ``nvidia.com/gpu`` 写在 limits 里（扩展资源 request 必须等于 limit，只写 limit 即可）；
* 任务 ID 放**标签**（要拿来筛选），名称/优先级/顺序号放**注解**（名称可能含中文和空格，
  标签值不允许）；卡数不另存，从 Pod 模板的 limits 读回来，避免两处不一致；
* 假节点带 ``kwok.x-k8s.io/node`` 污点，模拟集群里要加容忍；
* ``suspend`` 是所有 K8s 批队列（Kueue、platform 模式）共用的"先别放行"钩子，
  native 模式直接放行，kueue/platform 模式挂起创建（STEP 4）。

Why a Job and not a bare Pod: the Job controller gives us retries/backoff,
completion tracking, ``suspend`` and ``ttlSecondsAfterFinished``.
See docs/adr/0006-kubernetes-integration.md and docs/steps/step2-job.md.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from .kueue import kueue_job_directives

GPU = "nvidia.com/gpu"
DOMAIN = "miniai.io"
L_MANAGED = "app.kubernetes.io/managed-by"
L_TASK_ID = f"{DOMAIN}/task-id"
L_MODE = f"{DOMAIN}/queueing"
A_NAME = f"{DOMAIN}/name"
A_PRIORITY = f"{DOMAIN}/priority"
A_CANCELED = f"{DOMAIN}/canceled-at"  # STEP 3: cancel = record, not delete
A_COMPLETE = f"{DOMAIN}/complete"  # KWOK stage: pod -> Succeeded (simulated "complete")
A_DURATION = f"{DOMAIN}/duration"  # KWOK stage: pod -> Succeeded after this delay
A_SEQ = f"{DOMAIN}/seq"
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
    if mode is QueueMode.KUEUE:  # STEP 4: queue label, priority class, TAS annotation
        extra_labels, extra_pod_annotations = kueue_job_directives(
            local_queue, priority_tier(spec.priority)
        )
        labels.update(extra_labels)
        pod_annotations.update(extra_pod_annotations)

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

"""STEP 3 — 状态读回：从 Job + Pod + Node 推导平台任务状态（纯函数，不调 API）。

判断顺序（先到先得）：

1. Job 上有 ``miniai.io/canceled-at`` 注解        -> CANCELED（取消只打记录，不删 Job）
2. Job 条件 Complete=True                         -> COMPLETED
3. Job 条件 Failed=True                           -> FAILED（超过重试次数、超时）
4. 有已绑定节点、未结束的 Pod                      -> RUNNING
5. 其余                                           -> QUEUED，并给出原因：
   * Job 挂起（kueue/platform 模式还没放行，此时根本没有 Pod）-> 队列给的原因（STEP 4）
   * 已放行但 Job 控制器还没建 Pod
   * Pod Pending（kube-scheduler 放不下）-> PodScheduled 条件里的 message

The informer (informer.py) keeps Jobs/Pods/Nodes fresh; the manager calls these
functions on every read. See docs/steps/step3-status.md.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping
from typing import Any

from miniai.core import Node, NodeUsage, Task, TaskStatus

from .job import A_CANCELED, A_DURATION, A_NAME, A_PRIORITY, A_SEQ, GPU, L_TASK_ID

Obj = Mapping[str, Any]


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

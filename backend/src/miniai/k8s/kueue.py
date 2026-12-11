"""STEP 4 — Kueue 模式和 TAS：Job 上要带什么，以及从 Workload 读回排队原因（纯函数）。

Kueue 准入要三样东西配合（deploy/cluster/kueue/queues.yaml）：

* Job 标签 ``kueue.x-k8s.io/queue-name``   -> 进哪个 LocalQueue（配额由 ClusterQueue 管）；
* Job 标签 ``kueue.x-k8s.io/priority-class`` -> WorkloadPriorityClass（Kueue 不看我们的注解）；
* Pod 模板注解 ``kueue.x-k8s.io/podset-required-topology: kubernetes.io/hostname``
  -> Topology-Aware Scheduling：只有**单台节点**放得下时才准入（配额是全集群的，
  不加这条，"node-a 剩 1、node-b 剩 2，提交 3 卡"会被准入然后 Pod 一直 Pending）。

排队原因取自 Workload 的 ``QuotaReserved=False`` / ``Preempted=True`` 条件。
See docs/steps/step4-kueue.md and docs/adr/0006-kubernetes-integration.md.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

KUEUE_GROUP = "kueue.x-k8s.io"
KUEUE_VERSION = "v1beta2"
KUEUE_QUEUE = "kueue.x-k8s.io/queue-name"
KUEUE_TAS_REQUIRED = "kueue.x-k8s.io/podset-required-topology"
KUEUE_PRIORITY_CLASS = "kueue.x-k8s.io/priority-class"
TAS_LEVEL = "kubernetes.io/hostname"


def kueue_job_directives(local_queue: str, tier: str) -> tuple[dict[str, str], dict[str, str]]:
    """(Job labels, Pod template annotations) that hand a Job to Kueue."""
    labels = {
        KUEUE_QUEUE: local_queue,
        # Kueue orders and preempts by the WorkloadPriorityClass named in this
        # label (deploy/cluster/priorities.yaml), not by our miniai.io/priority.
        KUEUE_PRIORITY_CLASS: f"miniai-{tier}",
    }
    # All pods of the PodSet on one host: "no cross-node split", enforced at admission.
    pod_annotations = {KUEUE_TAS_REQUIRED: TAS_LEVEL}
    return labels, pod_annotations


def queue_reasons(workloads: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """Job name -> why Kueue has not admitted it (or why it was preempted)."""
    out: dict[str, str] = {}
    for wl in workloads:
        owner: Mapping[str, Any] = next(iter(wl["metadata"].get("ownerReferences") or []), {})
        conds = {c["type"]: c for c in wl.get("status", {}).get("conditions") or []}
        pre = conds.get("Preempted")
        qr = conds.get("QuotaReserved")
        if pre and pre.get("status") == "True":
            out[owner.get("name", "")] = (
                f"Kueue: preempted ({pre.get('reason')}): {pre.get('message')}"
            )
        elif qr and qr.get("status") == "False":
            out[owner.get("name", "")] = f"Kueue: {qr.get('message')}"
    return out

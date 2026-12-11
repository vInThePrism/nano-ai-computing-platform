"""STEP 4 — Kueue 模式和 TAS：Job 上的 Kueue 指令、Workload 条件 -> 排队原因、队列配置。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from miniai.k8s.job import HOSTNAME, JobSpec, QueueMode, build_job, priority_tier
from miniai.k8s.kueue import KUEUE_PRIORITY_CLASS, KUEUE_QUEUE, KUEUE_TAS_REQUIRED, queue_reasons

SPEC = JobSpec("abc123", "llama sft", 2, priority=3, duration_s=1.5, seq=7)
QUEUES = Path(__file__).resolve().parents[3] / "deploy" / "cluster" / "kueue" / "queues.yaml"


def test_kueue_job_has_queue_label_and_tas_annotation() -> None:
    job = build_job(SPEC, QueueMode.KUEUE, "miniai", local_queue="gpu-queue")
    assert job["metadata"]["labels"][KUEUE_QUEUE] == "gpu-queue"
    assert job["spec"]["template"]["metadata"]["annotations"][KUEUE_TAS_REQUIRED] == HOSTNAME


def test_kueue_priority_is_a_label_kueue_reads() -> None:
    job = build_job(JobSpec("t", "n", 1, priority=90), QueueMode.KUEUE, "miniai")
    assert job["metadata"]["labels"][KUEUE_PRIORITY_CLASS] == "miniai-high"
    assert [priority_tier(p) for p in (0, 29, 30, 69, 70, 100)] == [
        "low",
        "low",
        "normal",
        "normal",
        "high",
        "high",
    ]


def test_native_and_platform_jobs_carry_no_kueue_directives() -> None:
    for mode in (QueueMode.NATIVE, QueueMode.PLATFORM):
        job = build_job(SPEC, mode, "miniai")
        assert KUEUE_QUEUE not in job["metadata"]["labels"]
        assert KUEUE_TAS_REQUIRED not in job["spec"]["template"]["metadata"]["annotations"]


def _wl(owner: str, *conds: dict[str, Any]) -> dict[str, Any]:
    return {
        "metadata": {"ownerReferences": [{"name": owner}]},
        "status": {"conditions": list(conds)},
    }


def test_queue_reason_comes_from_workload_conditions() -> None:
    msg = (
        "couldn't assign flavors to pod set main: topology \"hostname\" doesn't allow to fit "
        "any of 1 pod(s) in a single kubernetes.io/hostname topology domain"
    )
    reasons = queue_reasons(
        [
            _wl("task-a", {"type": "QuotaReserved", "status": "False", "message": msg}),
            _wl("task-b", {"type": "QuotaReserved", "status": "True"}),
            _wl(
                "task-c",
                {"type": "Preempted", "status": "True", "reason": "InClusterQueue", "message": "m"},
            ),
        ]
    )
    assert reasons["task-a"] == f"Kueue: {msg}"
    assert "task-b" not in reasons  # admitted: no reason
    assert reasons["task-c"].startswith("Kueue: preempted (InClusterQueue)")


def test_tas_is_wired_in_all_three_places() -> None:
    """Topology -> ResourceFlavor.topologyName -> pod annotation; miss one and TAS is off."""
    docs = {d["kind"]: d for d in yaml.safe_load_all(QUEUES.read_text())}
    levels = [lvl["nodeLabel"] for lvl in docs["Topology"]["spec"]["levels"]]
    assert levels == [HOSTNAME]
    assert docs["ResourceFlavor"]["spec"]["topologyName"] == docs["Topology"]["metadata"]["name"]
    cq = docs["ClusterQueue"]["spec"]
    assert cq["queueingStrategy"] in {"BestEffortFIFO", "StrictFIFO"}
    quota = cq["resourceGroups"][0]["flavors"][0]["resources"][0]["nominalQuota"]
    assert quota == 6  # node-a 4 + node-b 2

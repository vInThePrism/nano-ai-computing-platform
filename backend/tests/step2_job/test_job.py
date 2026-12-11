"""STEP 2 — 任务变 Job：Job 清单生成（纯函数，不需要集群）。"""

from __future__ import annotations

import pytest

from miniai.k8s.job import A_DURATION, GPU, JobSpec, QueueMode, build_job
from miniai.k8s.kueue import KUEUE_QUEUE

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


def test_real_cluster_jobs_have_no_kwok_toleration() -> None:
    job = build_job(SPEC, QueueMode.NATIVE, "miniai", simulate=False)
    keys = {t["key"] for t in job["spec"]["template"]["spec"]["tolerations"]}
    assert "kwok.x-k8s.io/node" not in keys


def test_node_disruption_does_not_fail_the_task() -> None:
    job = build_job(SPEC, QueueMode.NATIVE, "miniai")
    rule = job["spec"]["podFailurePolicy"]["rules"][0]
    assert rule == {"action": "Ignore", "onPodConditions": [{"type": "DisruptionTarget"}]}
    assert job["spec"]["template"]["spec"]["restartPolicy"] == "Never"  # required by the policy


def test_ids_go_to_labels_names_to_annotations() -> None:
    job = build_job(JobSpec("abc123", "训练 任务", 4), QueueMode.NATIVE, "miniai")
    md = job["metadata"]
    assert md["labels"]["miniai.io/task-id"] == "abc123"  # selectable
    assert md["labels"]["app.kubernetes.io/managed-by"] == "miniai"
    assert md["annotations"]["miniai.io/name"] == "训练 任务"  # free text: not a label value
    pod = job["spec"]["template"]["spec"]
    assert pod["containers"][0]["resources"]["limits"] == {GPU: "4"}
    keys = {t["key"] for t in pod["tolerations"]}
    assert "kwok.x-k8s.io/node" in keys  # fake nodes are tainted

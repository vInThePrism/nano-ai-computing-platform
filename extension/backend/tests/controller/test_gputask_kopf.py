"""Pure parts of the kopf GPUTask controller (mirrors the Go table test)."""

from __future__ import annotations

from typing import Any

import pytest

kopf_ctrl = pytest.importorskip("miniai_ext.controller.gputask_kopf")


def _job(suspend: bool = False, cond: str | None = None) -> dict[str, Any]:
    status: dict[str, Any] = {}
    if cond:
        status["conditions"] = [{"type": cond, "status": "True", "reason": "R", "message": "m"}]
    return {"metadata": {"name": "gputask-t"}, "spec": {"suspend": suspend}, "status": status}


def _pod(node: str = "", phase: str = "Pending", msg: str = "") -> dict[str, Any]:
    p: dict[str, Any] = {"metadata": {}, "spec": {"nodeName": node}, "status": {"phase": phase}}
    if msg:
        p["status"]["conditions"] = [{"type": "PodScheduled", "status": "False", "message": msg}]
    return p


@pytest.mark.parametrize(
    ("job", "pods", "phase", "node"),
    [
        (_job(suspend=True), [], "Queued", ""),
        (_job(), [_pod(msg="0/2 nodes are available")], "Queued", ""),
        (_job(), [_pod("node-a", "Running")], "Running", "node-a"),
        (_job(cond="Complete"), [_pod("node-a", "Succeeded")], "Completed", "node-a"),
        (_job(cond="Failed"), [], "Failed", ""),
    ],
)
def test_derive_status(
    job: dict[str, Any], pods: list[dict[str, Any]], phase: str, node: str
) -> None:
    st = kopf_ctrl.derive_status(job, pods)
    assert (st["phase"], st["node"]) == (phase, node)


def test_pending_reason_comes_from_scheduler() -> None:
    st = kopf_ctrl.derive_status(_job(), [_pod(msg="0/2 nodes are available")])
    assert st["reason"] == "Pending (kube-scheduler): 0/2 nodes are available"


def test_build_job_kueue() -> None:
    job = kopf_ctrl.build_job("t", "miniai", {"gpus": 2, "queueName": "gpu-queue"})
    assert job["spec"]["suspend"] is True
    assert job["metadata"]["labels"]["kueue.x-k8s.io/queue-name"] == "gpu-queue"
    limits = job["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]
    assert limits == {"nvidia.com/gpu": "2"}

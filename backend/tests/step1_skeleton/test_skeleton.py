"""STEP 1 — 骨架和假集群：健康检查、默认两节点、KWOK 假节点与完成 Stage 的清单。

集群上的验证（deploy/cluster/up-kwok.sh 之后 kubectl get nodes 看到 4 和 2 张卡）
见 docs/steps/step1-skeleton.md；这里只检查不需要集群就能确定的部分。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from fastapi.testclient import TestClient

from miniai.api.app import create_app
from miniai.settings import Settings

CLUSTER = Path(__file__).resolve().parents[3] / "deploy" / "cluster"


def _docs(name: str) -> list[dict[str, Any]]:
    return [d for d in yaml.safe_load_all((CLUSTER / name).read_text()) if d]


def test_healthz(tmp_path: Path) -> None:
    with TestClient(create_app(Settings(store="memory"))) as c:
        assert c.get("/healthz").json() == {"status": "ok"}


def test_default_cluster_is_node_a_4_and_node_b_2() -> None:
    assert [(n.name, n.gpus) for n in Settings().nodes] == [("node-a", 4), ("node-b", 2)]


def test_fake_gpu_nodes_advertise_4_and_2_gpus() -> None:
    nodes = {d["metadata"]["name"]: d for d in _docs("gpu-nodes.yaml") if d["kind"] == "Node"}
    assert {n: int(d["status"]["allocatable"]["nvidia.com/gpu"]) for n, d in nodes.items()} == {
        "node-a": 4,
        "node-b": 2,
    }
    for d in nodes.values():
        assert d["metadata"]["labels"]["kubernetes.io/hostname"] == d["metadata"]["name"]


def test_kwok_stages_complete_pods_only_on_request() -> None:
    stages = {d["metadata"]["name"]: d for d in _docs("kwok-stages.yaml")}
    # upstream "pod-complete" would finish every Job pod at once: no queueing to see
    assert "pod-complete" not in stages
    manual = stages["miniai-pod-complete-manual"]
    keys = {e["key"] for e in manual["spec"]["selector"]["matchExpressions"]}
    assert '.metadata.annotations["miniai.io/complete"]' in keys
    assert "phase: Succeeded" in manual["spec"]["next"]["statusTemplate"]
    # a deleted pod must terminate (exit 137), or it stays Terminating and holds GPUs
    assert "miniai-pod-terminate" in stages

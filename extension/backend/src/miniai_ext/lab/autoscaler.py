"""A fake cloud + node autoscaler for the elasticity scenario.

In a real cluster this role is played by cluster-autoscaler (or Karpenter, or
GKE's Dynamic Workload Scheduler): it buys nodes from the cloud. The lab has
no cloud, so ``FakeCloud`` "buys" KWOK nodes, and has a limited *stock*, like
a region that has only so many H800 nodes left.

It implements the two ways an autoscaler can be asked for capacity:

* ``pod-driven`` - classic cluster-autoscaler: look at pending pods and add a
  node for each one that does not fit. It never sees the job, only pods, so it
  happily buys 3 nodes for a 4-node gang when only 3 are in stock.
* ``atomic`` - answer ``ProvisioningRequest`` objects of class
  ``best-effort-atomic-scale-up.autoscaling.x-k8s.io`` (what Kueue's
  provisioning admission check creates *before* it admits a job): provision
  every node of the request, or none, and say so in the request's status.

Idle elastic nodes are removed after ``idle_s`` (scale-down).
"""

from __future__ import annotations

import contextlib
import math
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, Literal

from kubernetes.client.exceptions import ApiException

from miniai.k8s.job import GPU
from miniai.k8s.status import gpu_request
from miniai_ext.workloads import LEVELS, POOL_LABEL

from .cluster import TENANTS, Lab

PR = ("autoscaling.x-k8s.io", "v1", "provisioningrequests")
ATOMIC_CLASS = "best-effort-atomic-scale-up.autoscaling.x-k8s.io"
ELASTIC = "elastic"
NODE_GPUS = 8
L_FOR = "cloud.miniai.io/provisioned-for"

Mode = Literal["pod-driven", "atomic"]


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _cond(type_: str, reason: str, message: str) -> dict[str, str]:
    return {
        "type": type_,
        "status": "True",
        "reason": reason,
        "message": message,
        "lastTransitionTime": _now(),
    }


def nodes_needed(pod_sets: list[tuple[int, int]]) -> int:
    """(count, gpus per pod) per pod set -> 8-GPU nodes to buy (bin-packed per set)."""
    total = 0
    for count, gpus in pod_sets:
        per_node = NODE_GPUS // gpus if gpus else count
        total += math.ceil(count / max(per_node, 1))
    return total


class FakeCloud:
    def __init__(self, lab: Lab, mode: Mode, stock: int = 3, idle_s: float = 4.0) -> None:
        self.lab = lab
        self.mode = mode
        self.stock = stock
        """Nodes the cloud can still sell (bought nodes are subtracted)."""
        self.idle_s = idle_s
        self.log: list[str] = []
        self._served: set[str] = set()
        self._seq = 0
        self._stop = threading.Event()

    # ------------------------------------------------------------ inventory
    def nodes(self) -> list[dict[str, Any]]:
        return self.lab._items(self.lab.core.list_node, label_selector=f"{POOL_LABEL}={ELASTIC}")

    def _buy(self, reason: str, owner: str = "") -> str:
        self._seq += 1
        name = f"cloud-h800-{self._seq}"
        labels = {
            "type": "kwok",
            "kubernetes.io/hostname": name,
            "kubernetes.io/os": "linux",
            POOL_LABEL: ELASTIC,
            "nvidia.com/gpu.product": "NVIDIA-H800",
            LEVELS["rack"]: "cloud",
            LEVELS["block"]: "cloud",
        }
        if owner:
            labels[L_FOR] = owner
        cap = {"cpu": "128", "memory": "2Ti", "pods": "110", GPU: str(NODE_GPUS)}
        body = {
            "apiVersion": "v1",
            "kind": "Node",
            "metadata": {
                "name": name,
                "labels": labels,
                "annotations": {"kwok.x-k8s.io/node": "fake"},
            },
            "spec": {
                "taints": [
                    {"key": "kwok.x-k8s.io/node", "value": "fake", "effect": "NoSchedule"},
                    {"key": POOL_LABEL, "value": ELASTIC, "effect": "NoSchedule"},
                ]
            },
            "status": {"allocatable": cap, "capacity": cap},
        }
        self.lab.core.create_node(body)  # type: ignore[arg-type]
        self.stock -= 1
        self.log.append(f"bought {name} ({reason})")
        return name

    # ----------------------------------------------------------- reconcile
    def reconcile(self) -> None:
        if self.mode == "pod-driven":
            self._scale_for_pending_pods()
        else:
            self._answer_provisioning_requests()
        self._scale_down()

    def _scale_for_pending_pods(self) -> None:
        for t in TENANTS:
            for p in self.lab._items(self.lab.core.list_namespaced_pod, f"team-{t}"):
                uid, spec = p["metadata"]["uid"], p["spec"]
                if uid in self._served or spec.get("nodeName"):
                    continue
                if (spec.get("nodeSelector") or {}).get(POOL_LABEL) != ELASTIC:
                    continue
                conds = (p.get("status") or {}).get("conditions") or []
                if not any(
                    c["type"] == "PodScheduled" and c.get("reason") == "Unschedulable"
                    for c in conds
                ):
                    continue
                self._served.add(uid)
                if self.stock <= 0:
                    self.log.append(f"no stock left for pod {p['metadata']['name']}")
                    continue
                self._buy(f"pending pod {p['metadata']['name']}")

    def _answer_provisioning_requests(self) -> None:
        for t in TENANTS:
            ns = f"team-{t}"
            try:
                reqs = self.lab._items(
                    self.lab.custom.list_namespaced_custom_object, PR[0], PR[1], ns, PR[2]
                )
            except ApiException:
                return
            for r in reqs:
                md, spec = r["metadata"], r["spec"]
                done = {c["type"] for c in (r.get("status") or {}).get("conditions") or []}
                if md["uid"] in self._served or done & {"Provisioned", "Failed"}:
                    continue
                if spec.get("provisioningClassName") != ATOMIC_CLASS:
                    continue
                self._served.add(md["uid"])
                sets = []
                for ps in spec.get("podSets") or []:
                    tmpl = self.lab._items_one(
                        self.lab.core.read_namespaced_pod_template, ps["podTemplateRef"]["name"], ns
                    )
                    sets.append((int(ps["count"]), gpu_request(tmpl["template"])))
                need = nodes_needed(sets)
                if need > self.stock:
                    msg = f"atomic scale-up: need {need} nodes, region has {self.stock} in stock; bought none"
                    self.log.append(f"{md['name']}: {msg}")
                    self._status(ns, md["name"], [_cond("Failed", "OutOfStock", msg)])
                    continue
                for _ in range(need):
                    self._buy(f"ProvisioningRequest {md['name']}", owner=md["name"])
                msg = f"provisioned {need} nodes"
                self.log.append(f"{md['name']}: {msg}")
                self._status(
                    ns,
                    md["name"],
                    [_cond("Accepted", "Accepted", "ok"), _cond("Provisioned", "Provisioned", msg)],
                )

    def _status(self, ns: str, name: str, conditions: list[dict[str, str]]) -> None:
        self.lab.custom.patch_namespaced_custom_object_status(
            PR[0], PR[1], ns, PR[2], name, {"status": {"conditions": conditions}}
        )

    def _scale_down(self) -> None:
        busy: set[str] = set()
        for t in TENANTS:
            for p in self.lab._items(self.lab.core.list_namespaced_pod, f"team-{t}"):
                if p["spec"].get("nodeName") and p.get("status", {}).get("phase") in (
                    "Pending",
                    "Running",
                ):
                    busy.add(p["spec"]["nodeName"])
        for nd in self.nodes():
            name = nd["metadata"]["name"]
            created = datetime.fromisoformat(nd["metadata"]["creationTimestamp"])
            idle = (datetime.now(UTC) - created).total_seconds()
            if name not in busy and idle > self.idle_s:
                self.lab.core.delete_node(name)
                self.stock += 1
                self.log.append(f"scaled down idle {name}")

    # ------------------------------------------------------------ run loop
    @contextlib.contextmanager
    def running(self, interval: float = 0.5) -> Iterator[FakeCloud]:
        def loop() -> None:
            while not self._stop.is_set():
                with contextlib.suppress(ApiException, KeyError):
                    self.reconcile()
                self._stop.wait(interval)

        th = threading.Thread(target=loop, name="fake-cloud", daemon=True)
        th.start()
        try:
            yield self
        finally:
            self._stop.set()
            th.join(timeout=5)


def remove_elastic_nodes(lab: Lab) -> None:
    for nd in lab._items(lab.core.list_node, label_selector=f"{POOL_LABEL}={ELASTIC}"):
        with contextlib.suppress(ApiException):
            lab.core.delete_node(nd["metadata"]["name"])
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and lab._items(
        lab.core.list_node, label_selector=f"{POOL_LABEL}={ELASTIC}"
    ):
        time.sleep(0.3)

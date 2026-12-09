"""Lab harness: drive the lab pool and observe it at the level a scheduler
engineer cares about (gangs, quota, preemption), not at the level of pods.

Used by both the scenario tests (tests/scenarios) and the interactive demo
(`python -m miniai.lab`), so what is shown to an interviewer is exactly what CI
asserts.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from kubernetes import client
from kubernetes.client.exceptions import ApiException

from miniai.k8s.manager import load_kube_config
from miniai.k8s.objects import A_COMPLETE, GPU, L_MANAGED, MANAGER, gpu_request
from miniai.k8s.workloads import (
    L_JOB,
    L_KIND,
    L_TENANT,
    LEVELS,
    Admission,
    TrainingJob,
    build_training_job,
)

KUEUE = ("kueue.x-k8s.io", "v1beta2")
TENANTS = ("research", "quant")
SELECTOR = f"{L_MANAGED}={MANAGER},{L_KIND}=training"


class ScenarioFailed(AssertionError):
    pass


def check(cond: object, message: str) -> None:
    if not cond:
        raise ScenarioFailed(message)


@dataclass
class JobView:
    """One training job, as the scheduler sees it."""

    name: str
    tenant: str
    replicas: int
    gpus_per_replica: int
    suspended: bool
    running: int = 0
    pending: int = 0
    nodes: list[str] = field(default_factory=list)
    racks: list[str] = field(default_factory=list)
    admitted: bool = False
    cluster_queue: str | None = None
    priority: str | None = None
    preempted: str | None = None
    """Reason of the latest Kueue preemption (InClusterQueue / InCohortReclamation...)."""
    evictions: int = 0
    finished: bool = False
    queue_message: str | None = None

    @property
    def gpus_held(self) -> int:
        return self.running * self.gpus_per_replica

    @property
    def fully_running(self) -> bool:
        return self.running == self.replicas

    @property
    def partial(self) -> bool:
        """Some ranks hold GPUs, others cannot start: NCCL hangs, GPUs burn."""
        return 0 < self.running < self.replicas and not self.finished

    @property
    def state(self) -> str:
        if self.finished:
            return "Finished"
        if self.fully_running:
            return "Running"
        if self.partial:
            return "PARTIAL"
        if self.suspended:
            return "Queued"
        return "Pending"


@dataclass
class Snapshot:
    jobs: dict[str, JobView]
    node_free: dict[str, int]
    node_rack: dict[str, str]

    def __getitem__(self, name: str) -> JobView:
        return self.jobs[name]

    @property
    def wasted_gpus(self) -> int:
        """GPUs held by gangs that cannot make progress."""
        return sum(j.gpus_held for j in self.jobs.values() if j.partial)

    def tenant_gpus(self, tenant: str) -> int:
        return sum(j.gpus_held for j in self.jobs.values() if j.tenant == tenant)

    def table(self) -> str:
        rows = [("JOB", "TENANT", "PRIO", "SHAPE", "STATE", "RUN/ALL", "RACKS", "NOTE")]
        for j in sorted(self.jobs.values(), key=lambda j: j.name):
            note = ""
            if j.preempted:
                note = f"preempted ({j.preempted})"
            elif j.state in ("Queued", "Pending") and j.queue_message:
                note = j.queue_message[:60]
            rows.append(
                (
                    j.name,
                    j.tenant,
                    j.priority or "-",
                    f"{j.replicas}x{j.gpus_per_replica}",
                    j.state,
                    f"{j.running}/{j.replicas}",
                    ",".join(sorted(set(j.racks))) or "-",
                    note,
                )
            )
        widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
        lines = ["  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)) for r in rows]
        free = "  ".join(f"{n}:{f}" for n, f in sorted(self.node_free.items()))
        lines.append(f"free GPUs per node: {free}   wasted by partial gangs: {self.wasted_gpus}")
        return "\n".join(lines)


class Lab:
    """Thin, synchronous client for the lab pool."""

    def __init__(self, api: client.ApiClient | None = None) -> None:
        api = api or load_kube_config()
        self.batch = client.BatchV1Api(api)
        self.core = client.CoreV1Api(api)
        self.custom = client.CustomObjectsApi(api)

    # ------------------------------------------------------------- lifecycle
    def installed(self) -> bool:
        try:
            self.custom.get_cluster_custom_object(*KUEUE, "clusterqueues", "research")
            nodes = self._items(self.core.list_node, label_selector="miniai.io/pool=lab")
            return len(nodes) == 4
        except Exception:
            return False

    def reset(self, timeout: float = 60) -> None:
        for t in TENANTS:
            self.batch.delete_collection_namespaced_job(
                f"team-{t}", label_selector=SELECTOR, propagation_policy="Background"
            )
        self.wait_for(
            lambda: not self._pods() and not self._jobs(), "lab is empty", timeout=timeout
        )

    def submit(self, job: TrainingJob, admission: Admission = Admission.KUEUE) -> None:
        body = build_training_job(job, admission)
        self.batch.create_namespaced_job(job.namespace, body)  # type: ignore[arg-type]

    def complete(self, name: str, tenant: str) -> None:
        """Simulate the training finishing: KWOK marks every rank Succeeded."""
        for p in self._pods(f"{L_JOB}={name}", tenant):
            md = p["metadata"]
            self.core.patch_namespaced_pod(
                md["name"], md["namespace"], {"metadata": {"annotations": {A_COMPLETE: "true"}}}
            )

    def delete(self, name: str, tenant: str) -> None:
        try:
            self.batch.delete_namespaced_job(
                name, f"team-{tenant}", propagation_policy="Background"
            )
        except ApiException as e:
            if e.status != 404:
                raise

    # ------------------------------------------------------------- observing
    # Raw JSON (camelCase dicts, exactly as the API server sends them), like the
    # informers in miniai.k8s: no model classes, no None-checking every field.
    @staticmethod
    def _items(fn: Callable[..., Any], *args: object, **kwargs: object) -> list[dict[str, Any]]:
        resp = fn(*args, _preload_content=False, **kwargs)
        items: list[dict[str, Any]] = json.loads(resp.data)["items"]
        return items

    def _jobs(self) -> list[dict[str, Any]]:
        out = []
        for t in TENANTS:
            out += self._items(self.batch.list_namespaced_job, f"team-{t}", label_selector=SELECTOR)
        return out

    def _pods(self, extra: str = "", tenant: str | None = None) -> list[dict[str, Any]]:
        sel = SELECTOR + ("," + extra if extra else "")
        out = []
        for t in (tenant,) if tenant else TENANTS:
            out += self._items(self.core.list_namespaced_pod, f"team-{t}", label_selector=sel)
        return out

    def _workloads(self) -> dict[str, dict[str, Any]]:
        by_job: dict[str, dict[str, Any]] = {}
        for t in TENANTS:
            items = self._items(
                self.custom.list_namespaced_custom_object, *KUEUE, f"team-{t}", "workloads"
            )
            for w in items:
                for o in w["metadata"].get("ownerReferences") or []:
                    if o.get("kind") == "Job":
                        by_job[f"{t}/{o['name']}"] = w
        return by_job

    def snapshot(self) -> Snapshot:
        nodes = self._items(self.core.list_node, label_selector="miniai.io/pool=lab")
        rack: dict[str, str] = {}
        cap: dict[str, int] = {}
        for nd in nodes:
            name = nd["metadata"]["name"]
            rack[name] = nd["metadata"]["labels"].get(LEVELS["rack"], "?")
            cap[name] = int(nd["status"].get("allocatable", {}).get(GPU, 0))
        used = dict.fromkeys(cap, 0)
        wls = self._workloads()
        jobs: dict[str, JobView] = {}
        for j in self._jobs():
            md, spec = j["metadata"], j["spec"]
            tenant = md["labels"][L_TENANT]
            tmpl = spec["template"]
            v = JobView(
                name=md["name"],
                tenant=tenant,
                replicas=spec.get("parallelism") or 0,
                gpus_per_replica=gpu_request(tmpl),
                suspended=bool(spec.get("suspend")),
                priority=md["labels"].get("kueue.x-k8s.io/priority-class")
                or tmpl["spec"].get("priorityClassName"),
            )
            v.finished = any(
                c["type"] in ("Complete", "Failed") and c["status"] == "True"
                for c in j.get("status", {}).get("conditions") or []
            )
            if w := wls.get(f"{tenant}/{v.name}"):
                _apply_workload(v, w)
            jobs[v.name] = v
        for p in self._pods():
            pv = jobs.get(p["metadata"]["labels"].get(L_JOB, ""))
            if pv is None or p["metadata"].get("deletionTimestamp"):
                continue
            phase = p.get("status", {}).get("phase")
            node = p["spec"].get("nodeName")
            if phase in ("Succeeded", "Failed"):
                continue
            if node and phase == "Running":
                pv.running += 1
                pv.nodes.append(node)
                pv.racks.append(rack.get(node, "?"))
                used[node] = used.get(node, 0) + pv.gpus_per_replica
            else:
                pv.pending += 1
        free = {n: cap[n] - used.get(n, 0) for n in cap}
        return Snapshot(jobs, free, rack)

    def wait_for(
        self,
        pred: Callable[[], object],
        what: str,
        timeout: float = 60,
        interval: float = 0.5,
    ) -> None:
        deadline = time.monotonic() + timeout
        last: Exception | None = None
        while time.monotonic() < deadline:
            try:
                if pred():
                    return
            except (KeyError, ApiException) as e:  # object not created yet
                last = e
            time.sleep(interval)
        raise ScenarioFailed(f"timed out after {timeout:.0f}s waiting for: {what} ({last})")

    def wait_snapshot(
        self, pred: Callable[[Snapshot], object], what: str, timeout: float = 60
    ) -> Snapshot:
        box: list[Snapshot] = []

        def probe() -> object:
            s = self.snapshot()
            box[:] = [s]
            return pred(s)

        try:
            self.wait_for(probe, what, timeout)
        except ScenarioFailed as e:
            raise ScenarioFailed(f"{e}\n{box[0].table() if box else ''}") from None
        return box[0]

    def events(self, tenant: str, name: str) -> list[str]:
        out = []
        for e in self._items(self.core.list_namespaced_event, f"team-{tenant}"):
            obj = e["involvedObject"].get("name", "")
            if obj == name or obj.startswith((f"job-{name}-", f"{name}-")):
                out.append(f"{e.get('reason')}: {e.get('message')}")
        return out


def _apply_workload(v: JobView, w: dict[str, Any]) -> None:
    st = w.get("status") or {}
    conds = {c["type"]: c for c in st.get("conditions") or []}

    def true(t: str) -> bool:
        return bool(conds.get(t, {}).get("status") == "True")

    v.admitted = true("Admitted")
    v.cluster_queue = (st.get("admission") or {}).get("clusterQueue")
    if true("Preempted"):
        v.preempted = conds["Preempted"].get("reason")
    for ev in (st.get("schedulingStats") or {}).get("evictions") or []:
        v.evictions += int(ev.get("count", 0))
    if not v.admitted and (qr := conds.get("QuotaReserved")):
        v.queue_message = qr.get("message")


def tenants_of(jobs: Iterable[JobView]) -> set[str]:
    return {j.tenant for j in jobs}

"""Lab harness: drive the lab pool and observe it at the level a scheduler
engineer cares about (gangs, quota, preemption), not at the level of pods.

Used by both the scenario tests (tests/scenarios) and the interactive demo
(`python -m miniai_ext.lab`), so what is shown to an interviewer is exactly what CI
asserts.
"""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import Any

from kubernetes import client, config
from kubernetes.client.exceptions import ApiException

from miniai.k8s.job import A_COMPLETE, GPU, L_MANAGED, MANAGER
from miniai.k8s.manager import load_kube_config
from miniai.k8s.status import gpu_request
from miniai_ext.workloads import (
    L_JOB,
    L_KIND,
    L_TENANT,
    LEVELS,
    Admission,
    TrainingJob,
    build_gang_group,
    build_ray_job,
    build_training_job,
)

KUEUE = ("kueue.x-k8s.io", "v1beta2")
DRA = ("resource.k8s.io", "v1")
POD_GROUPS = ("scheduling.x-k8s.io", "v1alpha1", "podgroups")
"""scheduler-plugins Coscheduling (installed by deploy/cluster/scheduler-local.sh)."""
RAY = ("ray.io", "v1", "rayjobs")
GANG_WORKLOADS = ("scheduling.k8s.io", "v1alpha1", "workloads")
"""Kubernetes 1.35 alpha Workload API (GenericWorkload feature gate)."""
TEMP = "miniai.io/lab-temp=true"
TENANTS = ("research", "quant")
SELECTOR = f"{L_MANAGED}={MANAGER},{L_KIND}=training"
SELECTOR_GROUP = f"{L_MANAGED}={MANAGER},{L_JOB}"


class ScenarioFailed(AssertionError):
    pass


def check(cond: object, message: str) -> None:
    if not cond:
        raise ScenarioFailed(message)


@dataclass(frozen=True, order=True)
class Allocation:
    request: str
    driver: str
    pool: str
    """For node-local devices the pool is the node name."""
    device: str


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
    held: int = 0
    """GPUs held by running pods (summed per pod: a Ray head holds none)."""
    kind: str = "Job"
    reserved: int = 0
    """Pending pods a scheduler already picked a node for (waiting in Permit)."""
    nodes: list[str] = field(default_factory=list)
    racks: list[str] = field(default_factory=list)
    admitted: bool = False
    cluster_queue: str | None = None
    cluster: str | None = None
    """MultiKueue: the worker datacenter the job was dispatched to."""
    priority: str | None = None
    preempted: str | None = None
    """Reason of the latest Kueue preemption (InClusterQueue / InCohortReclamation...)."""
    evictions: int = 0
    finished: bool = False
    succeeded: int = 0
    charged: dict[str, str] = field(default_factory=dict)
    """Quota Kueue charged at admission, per resource (podSetAssignments resourceUsage)."""
    queue_message: str | None = None
    """Why it is not running: Kueue's reason (queued) or kube-scheduler's (pending)."""

    @property
    def gpus_held(self) -> int:
        return self.held

    @property
    def fully_running(self) -> bool:
        return self.running == self.replicas

    @property
    def partial(self) -> bool:
        """Some ranks hold GPUs, others cannot start: NCCL hangs, GPUs burn."""
        return 0 < self.running < self.replicas and not self.finished and not self.succeeded

    @property
    def state(self) -> str:
        if self.finished or (self.replicas and self.succeeded >= self.replicas):
            return "Finished"
        if self.cluster and not self.running:
            return "Dispatched"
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
    show_free: bool = True
    """False when GPUs are claimed through DRA (the count view would be wrong)."""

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
        why: list[str] = []
        for j in sorted(self.jobs.values(), key=lambda j: j.name):
            note = ""
            if j.cluster:
                note = f"-> {j.cluster}"
            elif j.preempted:
                note = f"preempted ({j.preempted})"
            elif j.state in ("Queued", "Pending") and j.queue_message:
                note = "see below"
                why.append(f"  why {j.name}: {j.queue_message}")
            rows.append(
                (
                    j.name,
                    j.tenant,
                    j.priority or "-",
                    f"{j.replicas}x{j.gpus_per_replica or 'DRA'}",
                    j.state,
                    f"{j.running}/{j.replicas}"
                    + (f" ({j.reserved} reserved)" if j.reserved else ""),
                    ",".join(sorted(set(j.racks))) or "-",
                    note,
                )
            )
        widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
        lines = ["  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)) for r in rows]
        free = "  ".join(f"{n}:{f}" for n, f in sorted(self.node_free.items()))
        if self.show_free:
            lines.append(
                f"free GPUs per node: {free}   wasted by partial gangs: {self.wasted_gpus}"
            )
        return "\n".join(lines + why)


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
            with contextlib.suppress(ApiException):  # KubeRay not installed
                self.custom.delete_collection_namespaced_custom_object(
                    RAY[0], RAY[1], f"team-{t}", RAY[2], label_selector=SELECTOR
                )
        self.wait_for(
            lambda: not self._pods() and not self._jobs() and not self._rayjobs(),
            "lab is empty",
            timeout=timeout,
        )
        # cloud burst nodes bought by the elastic scenario (miniai_ext.lab.autoscaler)
        self.core.delete_collection_node(label_selector="miniai.io/pool=elastic")
        for t in TENANTS:
            self.custom.delete_collection_namespaced_custom_object(
                *DRA, f"team-{t}", "resourceclaimtemplates", label_selector=TEMP
            )
            for group, version, plural in (POD_GROUPS, GANG_WORKLOADS):
                try:
                    self.custom.delete_collection_namespaced_custom_object(
                        group, version, f"team-{t}", plural, label_selector=SELECTOR_GROUP
                    )
                except ApiException as e:  # API not installed on this cluster
                    if e.status != 404:
                        raise

    # ------------------------------------------------------------------ DRA
    def claim_template(self, tenant: str, name: str, requests: list[dict[str, Any]]) -> None:
        """A throw-away ResourceClaimTemplate (removed by reset)."""
        body = {
            "apiVersion": "resource.k8s.io/v1",
            "kind": "ResourceClaimTemplate",
            "metadata": {"name": name, "labels": {TEMP.split("=")[0]: "true"}},
            "spec": {"spec": {"devices": {"requests": requests}}},
        }
        self.custom.create_namespaced_custom_object(
            *DRA, f"team-{tenant}", "resourceclaimtemplates", body
        )

    def allocations(self, tenant: str, job: str) -> list[Allocation]:
        """Devices kube-scheduler allocated to the claims of a job's pods."""
        pods = {p["metadata"]["name"] for p in self._pods(f"{L_JOB}={job}", tenant)}
        out = []
        for c in self._items(
            self.custom.list_namespaced_custom_object, *DRA, f"team-{tenant}", "resourceclaims"
        ):
            owners = {o["name"] for o in c["metadata"].get("ownerReferences") or []}
            if not owners & pods:
                continue
            alloc = (c.get("status") or {}).get("allocation") or {}
            for r in (alloc.get("devices") or {}).get("results") or []:
                out.append(Allocation(r["request"], r["driver"], r["pool"], r["device"]))
        return sorted(out)

    def dra_free(self) -> dict[str, list[str]]:
        """node -> unallocated GPU devices, from ResourceSlices minus all claims."""
        taken = set()
        for t in TENANTS:
            for c in self._items(
                self.custom.list_namespaced_custom_object, *DRA, f"team-{t}", "resourceclaims"
            ):
                alloc = (c.get("status") or {}).get("allocation") or {}
                for r in (alloc.get("devices") or {}).get("results") or []:
                    taken.add((r["pool"], r["device"]))
        free: dict[str, list[str]] = {}
        for driver, pool, dev in sorted(self.device_attributes()):
            if driver == "gpu.miniai.io" and (pool, dev) not in taken:
                free.setdefault(pool, []).append(dev)
        return free

    def device_attributes(self) -> dict[tuple[str, str, str], dict[str, Any]]:
        """(driver, pool, device) -> attribute values, from the ResourceSlices."""
        out: dict[tuple[str, str, str], dict[str, Any]] = {}
        for sl in self._items(self.custom.list_cluster_custom_object, *DRA, "resourceslices"):
            spec = sl["spec"]
            for d in spec.get("devices") or []:
                attrs = {k: next(iter(v.values())) for k, v in d.get("attributes", {}).items()}
                out[(spec["driver"], spec["pool"]["name"], d["name"])] = attrs
        return out

    def submit(self, job: TrainingJob, admission: Admission = Admission.KUEUE) -> None:
        if job.runtime_class:
            job = self.with_runtime_scheduling(job)
        if group := build_gang_group(job, admission):
            # Group first: a pod that arrives before its group is scheduled alone.
            api = GANG_WORKLOADS if admission is Admission.WORKLOAD_API else POD_GROUPS
            self.custom.create_namespaced_custom_object(
                api[0], api[1], job.namespace, api[2], group
            )
        # Raw JSON through the generic path (/apis/batch/v1/...): the typed client
        # model rejects fields newer than the client (pod.spec.workloadRef, 1.35).
        body = build_training_job(job, admission)
        self.custom.create_namespaced_custom_object("batch", "v1", job.namespace, "jobs", body)

    def with_runtime_scheduling(self, job: TrainingJob) -> TrainingJob:
        """Copy the RuntimeClass's nodeSelector into the job's pod template.

        The RuntimeClass admission plugin merges it into each *pod* at creation,
        but Kueue's topology-aware admission picks the hosts earlier, from the
        Job's pod template, so it would pick nodes without Kata and the pods
        would never schedule (found by the kata scenario).
        """
        assert job.runtime_class
        rc = client.NodeV1Api(self.core.api_client).read_runtime_class(job.runtime_class)
        sel = dict((rc.scheduling and rc.scheduling.node_selector) or {})
        return replace(job, node_selector={**sel, **job.node_selector})

    def submit_ray(self, job: TrainingJob) -> None:
        """The same gang as a KubeRay RayJob, always through Kueue."""
        r = RAY
        self.custom.create_namespaced_custom_object(
            r[0], r[1], job.namespace, r[2], build_ray_job(job)
        )

    def datacenters(self) -> dict[str, Lab]:
        """MultiKueue worker clusters (deploy/cluster/multikueue/up.sh), by name.

        Found in the kubeconfig as <runtime>-miniai-<dc> next to the current
        context <runtime>-miniai.
        """
        contexts, active = config.list_kube_config_contexts()  # type: ignore[no-untyped-call]
        prefix = active["name"] + "-"
        out = {}
        for c in contexts:
            if c["name"].startswith(prefix):
                dc = c["name"][len(prefix) :]
                api = config.new_client_from_config(context=c["name"])  # type: ignore[no-untyped-call]
                out[dc] = Lab(api)
        return dict(sorted(out.items()))

    def is_empty(self) -> bool:
        return not self._jobs()

    def has_kuberay(self) -> bool:
        try:
            self.custom.list_cluster_custom_object(*RAY, limit=1)
            return True
        except ApiException:
            return False

    def gang_apis(self) -> dict[Admission, bool]:
        """Which scheduler-layer gang implementations this cluster offers."""
        out = {}
        for adm, (group, version, plural) in (
            (Admission.COSCHEDULING, POD_GROUPS),
            (Admission.WORKLOAD_API, GANG_WORKLOADS),
        ):
            try:
                self.custom.list_cluster_custom_object(group, version, plural, limit=1)
                out[adm] = True
            except ApiException:
                out[adm] = False
        return out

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

    @staticmethod
    def _items_one(fn: Callable[..., Any], *args: object, **kwargs: object) -> dict[str, Any]:
        resp = fn(*args, _preload_content=False, **kwargs)
        obj: dict[str, Any] = json.loads(resp.data)
        return obj

    def _jobs(self) -> list[dict[str, Any]]:
        out = []
        for t in TENANTS:
            out += self._items(self.batch.list_namespaced_job, f"team-{t}", label_selector=SELECTOR)
        return out

    def _rayjobs(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for t in TENANTS:
            try:
                out += self._items(
                    self.custom.list_namespaced_custom_object,
                    RAY[0],
                    RAY[1],
                    f"team-{t}",
                    RAY[2],
                    label_selector=SELECTOR,
                )
            except ApiException as e:  # KubeRay not installed
                if e.status != 404:
                    raise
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
        nodes = self._items(
            self.core.list_node, label_selector="miniai.io/pool in (lab,elastic,global)"
        )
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
        for rj in self._rayjobs():
            md, spec = rj["metadata"], rj["spec"]
            tenant = md["labels"][L_TENANT]
            groups = spec["rayClusterSpec"]["workerGroupSpecs"]
            v = JobView(
                name=md["name"],
                tenant=tenant,
                replicas=1 + sum(int(g.get("replicas", 0)) for g in groups),
                gpus_per_replica=gpu_request(groups[0]["template"]) if groups else 0,
                suspended=bool(spec.get("suspend")),
                priority=md["labels"].get("kueue.x-k8s.io/priority-class"),
                kind="RayJob",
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
            if phase == "Succeeded":
                pv.succeeded += 1
                continue
            if phase == "Failed":
                continue
            if node and phase == "Running":
                gpus = gpu_request(p)
                pv.running += 1
                pv.held += gpus
                pv.nodes.append(node)
                pv.racks.append(rack.get(node, "?"))
                used[node] = used.get(node, 0) + gpus
            else:
                pv.pending += 1
                if p.get("status", {}).get("nominatedNodeName"):
                    pv.reserved += 1
                for c in p.get("status", {}).get("conditions") or []:
                    if c["type"] == "PodScheduled" and c.get("message") and not pv.queue_message:
                        pv.queue_message = c["message"]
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
    v.cluster = st.get("clusterName")
    for psa in (st.get("admission") or {}).get("podSetAssignments") or []:
        for r, q in (psa.get("resourceUsage") or {}).items():
            v.charged[r] = q if r not in v.charged else f"{v.charged[r]}+{q}"
    if true("Preempted"):
        v.preempted = conds["Preempted"].get("reason")
    for ev in (st.get("schedulingStats") or {}).get("evictions") or []:
        v.evictions += int(ev.get("count", 0))
    if not v.admitted and (qr := conds.get("QuotaReserved")):
        v.queue_message = qr.get("message")
        # Quota is reserved but an admission check (e.g. ProvisioningRequest:
        # "are the nodes there yet?") still says no.
        if qr.get("status") == "True":
            for ac in st.get("admissionChecks") or []:
                if ac.get("state") != "Ready":
                    v.queue_message = (
                        f"quota reserved, admission check {ac['name']} is {ac.get('state')}: "
                        f"{ac.get('message', '')}"
                    )


def tenants_of(jobs: Iterable[JobView]) -> set[str]:
    return {j.tenant for j in jobs}

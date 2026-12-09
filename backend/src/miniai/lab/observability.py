"""From hardware to job: one identity model, a fake DCGM, a GPU health
controller and a root-cause report.

Identity model (every signal carries the keys of the level it comes from, so a
metric, an event and a trace can be joined across levels):

    tenant -> job -> rank (pod) -> node -> gpu (uuid)
    team-x    llm-a   llm-a-0-abcde  h800-r1-n1  GPU-h800-r1-n1-3

Pieces, each standing in for a real component:

* FakeDcgm            NVIDIA dcgm-exporter: per-GPU metrics with the same
                      names (DCGM_FI_DEV_GPU_UTIL, DCGM_FI_DEV_XID_ERRORS, ...)
                      and the same pod/namespace labels dcgm-exporter adds from
                      the kubelet pod-resources API. Faults are injected through
                      a ConfigMap so the exporter, the controller and the demo
                      share one source of truth.
* GpuHealthController NVIDIA's GPU health checks / node-problem-detector:
                      a fatal XID taints the node NoExecute, Kubernetes evicts
                      the pods (condition DisruptionTarget), the Job's
                      podFailurePolicy ignores that, a replacement rank starts
                      on a healthy node.
* diagnose()          the root-cause report: walks the identity chain for a job
                      and lines up control-plane facts (Kueue admission and
                      preemption - including *who* preempted it -, scheduler
                      messages, events) with hardware facts (XID on the GPU a
                      rank was using, node taints).
* timeline()          the job's life as trace spans (queued -> admitted ->
                      running), what an OpenTelemetry exporter would emit.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from kubernetes.client.exceptions import ApiException

from miniai.k8s.objects import GPU
from miniai.k8s.workloads import L_JOB, L_TENANT

from .cluster import DRA, KUEUE, SELECTOR, TENANTS, Lab
from .tracing import SpanSpec, export, job_spans

FAULTS_NS, FAULTS_CM = "default", "miniai-gpu-faults"
HEALTH_TAINT = "nvidia.com/gpu-health"

# XIDs that mean "this GPU is gone until the node is drained and repaired".
# 48: double-bit ECC, 79: GPU has fallen off the bus, 94/95: contained/uncontained ECC,
# 119/120: GSP errors. 13/31/43 are usually the application's fault (bad kernel, page fault).
FATAL_XIDS = {48: "DBE ECC error", 79: "GPU has fallen off the bus", 94: "contained ECC error",
              95: "uncontained ECC error", 119: "GSP RPC timeout", 120: "GSP error"}  # fmt: skip


def gpu_uuid(node: str, index: int) -> str:
    return f"GPU-{node}-{index}"


@dataclass(frozen=True)
class GpuAssignment:
    """Which pod uses which GPU (what kubelet's pod-resources API reports)."""

    node: str
    index: int
    namespace: str
    pod: str
    job: str
    tenant: str

    @property
    def uuid(self) -> str:
        return gpu_uuid(self.node, self.index)


@dataclass
class Finding:
    level: str
    """tenant | job | rank | node | gpu | queue"""
    subject: str
    fact: str
    evidence: str = ""


@dataclass
class Diagnosis:
    tenant: str
    job: str
    findings: list[Finding] = field(default_factory=list)
    root_cause: str | None = None

    def add(self, level: str, subject: str, fact: str, evidence: str = "") -> None:
        self.findings.append(Finding(level, subject, fact, evidence))

    def text(self) -> str:
        lines = [f"diagnosis {self.tenant}/{self.job}"]
        for f in self.findings:
            ev = f"   [{f.evidence}]" if f.evidence else ""
            lines.append(f"  {f.level:<6} {f.subject:<28} {f.fact}{ev}")
        if self.root_cause:
            lines.append(f"  ROOT CAUSE: {self.root_cause}")
        return "\n".join(lines)

    def mentions(self, needle: str) -> bool:
        hay = [f"{f.subject} {f.fact} {f.evidence}" for f in self.findings]
        return any(needle in h for h in [*hay, self.root_cause or ""])


# ----------------------------------------------------------------- faults
def _faults(lab: Lab) -> dict[str, dict[str, int]]:
    try:
        cm = lab.core.read_namespaced_config_map(FAULTS_CM, FAULTS_NS)
    except ApiException as e:
        if e.status == 404:
            return {}
        raise
    return {k: json.loads(v) for k, v in (cm.data or {}).items()}


def inject_xid(lab: Lab, node: str, index: int, xid: int) -> None:
    """Simulate the driver logging an XID for one GPU."""
    faults = _faults(lab)
    faults.setdefault(node, {})[str(index)] = xid
    body = {
        "metadata": {"name": FAULTS_CM, "namespace": FAULTS_NS},
        "data": {k: json.dumps(v) for k, v in faults.items()},
    }
    try:
        lab.core.replace_namespaced_config_map(FAULTS_CM, FAULTS_NS, body)  # type: ignore[arg-type]
    except ApiException as e:
        if e.status != 404:
            raise
        lab.core.create_namespaced_config_map(FAULTS_NS, body)  # type: ignore[arg-type]


def clear_faults(lab: Lab) -> None:
    """Back to healthy: drop injected XIDs and the health taints."""
    try:
        lab.core.delete_namespaced_config_map(FAULTS_CM, FAULTS_NS)
    except ApiException as e:
        if e.status != 404:
            raise
    for ev in lab._items(lab.core.list_namespaced_event, "default"):
        if ev.get("reason") == "GpuXidFatal":
            lab.core.delete_namespaced_event(ev["metadata"]["name"], "default")
    for nd in lab._items(lab.core.list_node, label_selector="miniai.io/pool=lab"):
        taints = nd["spec"].get("taints") or []
        keep = [t for t in taints if t["key"] != HEALTH_TAINT]
        if len(keep) != len(taints):
            lab.core.patch_node(nd["metadata"]["name"], {"spec": {"taints": keep}})


# ------------------------------------------------------- identity / DCGM
def assignments(lab: Lab) -> list[GpuAssignment]:
    """pod -> GPU indices on its node.

    On a real node this is kubelet's pod-resources API (what dcgm-exporter
    reads). KWOK has no kubelet, so count-based pods get GPUs in creation order;
    DRA pods get exactly the devices in their allocated ResourceClaim.
    """
    out: list[GpuAssignment] = []
    claimed: dict[str, list[int]] = {}
    for t in TENANTS:
        for c in lab._items(
            lab.custom.list_namespaced_custom_object, *DRA, f"team-{t}", "resourceclaims"
        ):
            alloc = (c.get("status") or {}).get("allocation") or {}
            for o in c["metadata"].get("ownerReferences") or []:
                for r in (alloc.get("devices") or {}).get("results") or []:
                    if r["driver"] == "gpu.miniai.io":
                        claimed.setdefault(o["name"], []).append(int(r["device"].split("-")[1]))
    used: dict[str, set[int]] = {}
    pods = sorted(
        lab._pods(), key=lambda p: (p["metadata"]["creationTimestamp"], p["metadata"]["name"])
    )
    running = [
        p for p in pods
        if p.get("status", {}).get("phase") == "Running" and p["spec"].get("nodeName")
    ]  # fmt: skip
    for p in running:  # DRA pods first: their devices are fixed
        if p["metadata"]["name"] in claimed:
            used.setdefault(p["spec"]["nodeName"], set()).update(claimed[p["metadata"]["name"]])
    for p in running:
        md, node = p["metadata"], p["spec"]["nodeName"]
        if md["name"] in claimed:
            ids = claimed[md["name"]]
        else:
            n = sum(
                int((c.get("resources", {}).get("limits") or {}).get(GPU, 0))
                for c in p["spec"]["containers"]
            )
            taken = used.setdefault(node, set())
            ids = [i for i in range(8) if i not in taken][:n]
            taken.update(ids)
        for i in ids:
            out.append(
                GpuAssignment(
                    node,
                    i,
                    md["namespace"],
                    md["name"],
                    md["labels"].get(L_JOB, ""),
                    md["labels"].get(L_TENANT, ""),
                )
            )
    return out


class FakeDcgm:
    """Renders the dcgm-exporter metrics for the lab nodes (Prometheus text)."""

    def __init__(self, lab: Lab) -> None:
        self.lab = lab

    def samples(self) -> Iterator[tuple[str, dict[str, str], float]]:
        faults = _faults(self.lab)
        by_gpu = {(a.node, a.index): a for a in assignments(self.lab)}
        for nd in self.lab._items(self.lab.core.list_node, label_selector="miniai.io/pool=lab"):
            node = nd["metadata"]["name"]
            for i in range(int(nd["status"]["capacity"].get(GPU, 0))):
                a = by_gpu.get((node, i))
                xid = int(faults.get(node, {}).get(str(i), 0))
                labels = {
                    "gpu": str(i),
                    "UUID": gpu_uuid(node, i),
                    "Hostname": node,
                    "modelName": "NVIDIA H800",
                    "namespace": a.namespace if a else "",
                    "pod": a.pod if a else "",
                    "container": "worker" if a else "",
                }
                busy = a is not None and not xid
                yield "DCGM_FI_DEV_GPU_UTIL", labels, 97.0 if busy else 0.0
                yield "DCGM_FI_DEV_FB_USED", labels, 71_000.0 if busy else 0.0
                yield "DCGM_FI_DEV_GPU_TEMP", labels, 71.0 if busy else 34.0
                yield "DCGM_FI_DEV_XID_ERRORS", labels, float(xid)

    def render(self) -> str:
        out, seen = [], set()
        for name, labels, value in self.samples():
            if name not in seen:
                seen.add(name)
                out.append(f"# TYPE {name} gauge")
            lbl = ",".join(f'{k}="{v}"' for k, v in labels.items())
            out.append(f"{name}{{{lbl}}} {value}")
        return "\n".join(out) + "\n"


class GpuHealthController:
    """Taint nodes whose GPUs report a fatal XID (one reconcile per call)."""

    def __init__(self, lab: Lab) -> None:
        self.lab = lab

    def reconcile(self) -> list[str]:
        acted = []
        bad: dict[str, list[tuple[int, int]]] = {}
        for node, gpus in _faults(self.lab).items():
            for gpu_idx, code in gpus.items():
                if int(code) in FATAL_XIDS:
                    bad.setdefault(node, []).append((int(gpu_idx), int(code)))
        for node, sick in bad.items():
            nd = self.lab._items_one(self.lab.core.read_node, node)
            taints = list(nd["spec"].get("taints") or [])
            if any(t["key"] == HEALTH_TAINT for t in taints):
                continue
            idx, xid = sick[0]
            value = f"xid-{xid}"
            taints.append({"key": HEALTH_TAINT, "value": value, "effect": "NoExecute"})
            self.lab.core.patch_node(node, {"spec": {"taints": taints}})
            self._event(node, idx, xid)
            acted.append(node)
        return acted

    def _event(self, node: str, idx: int, xid: int) -> None:
        now = dt.datetime.now(dt.UTC).isoformat()
        self.lab.core.create_namespaced_event(
            "default",
            {  # type: ignore[arg-type]
                "metadata": {"generateName": f"{node}.gpu-health."},
                "involvedObject": {"kind": "Node", "name": node, "uid": node},
                "reason": "GpuXidFatal",
                "message": (
                    f"GPU {idx} ({gpu_uuid(node, idx)}) XID {xid}: {FATAL_XIDS[xid]}; "
                    f"node tainted {HEALTH_TAINT}=xid-{xid}:NoExecute"
                ),
                "type": "Warning",
                "source": {"component": "miniai-gpu-health"},
                "firstTimestamp": now,
                "lastTimestamp": now,
                "count": 1,
            },
        )


# -------------------------------------------------------------- diagnosis
def _ts(value: str | None) -> float | None:
    if not value:
        return None
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _workload(lab: Lab, tenant: str, job: str) -> dict[str, Any] | None:
    for w in lab._items(
        lab.custom.list_namespaced_custom_object, *KUEUE, f"team-{tenant}", "workloads"
    ):
        if any(o["name"] == job for o in w["metadata"].get("ownerReferences") or []):
            return w
    return None


def _job_of_workload_uid(lab: Lab, uid: str) -> str | None:
    for t in TENANTS:
        for w in lab._items(
            lab.custom.list_namespaced_custom_object, *KUEUE, f"team-{t}", "workloads"
        ):
            if w["metadata"]["uid"] == uid:
                owner: dict[str, Any] = next(iter(w["metadata"].get("ownerReferences") or []), {})
                return f"{t}/{owner.get('name', w['metadata']['name'])}"
    return None


def diagnose(lab: Lab, tenant: str, job: str) -> Diagnosis:
    d = Diagnosis(tenant, job)
    ns = f"team-{tenant}"
    d.add("tenant", tenant, f"namespace {ns}")

    # control plane: queue / admission / preemption
    if w := _workload(lab, tenant, job):
        st = w.get("status") or {}
        conds = {c["type"]: c for c in st.get("conditions") or []}
        cq = (st.get("admission") or {}).get("clusterQueue", "-")
        prio = w["spec"].get("priorityClassRef", {}).get("name", "-")
        d.add("queue", w["metadata"]["name"], f"ClusterQueue {cq}, priority {prio}")
        preempted = conds.get("Preempted", {}).get("status") == "True"
        for typ in ("QuotaReserved", "Admitted", "Evicted", "Preempted", "PodsReady"):
            c = conds.get(typ)
            if typ == "Evicted" and preempted:
                continue  # same message as Preempted
            if c and (c["status"] == "True" or typ in ("QuotaReserved", "Admitted")):
                msg = c.get("message", "")
                if typ == "Preempted" and "UID: " in msg:
                    uid = msg.split("UID: ")[1].split(")")[0].split(",")[0]
                    if who := _job_of_workload_uid(lab, uid):
                        msg += f" -> preemptor is {who}"
                d.add("queue", typ, f"{c['status']} {c.get('reason')}: {msg}")

    # ranks -> nodes -> GPUs
    faults = _faults(lab)
    gpus_by_pod: dict[str, list[GpuAssignment]] = {}
    for a in assignments(lab):
        gpus_by_pod.setdefault(a.pod, []).append(a)
    pods = lab._items(lab.core.list_namespaced_pod, ns, label_selector=f"{L_JOB}={job}")
    events = sorted(
        lab._items(lab.core.list_namespaced_event, ns), key=lambda e: e.get("lastTimestamp") or ""
    )
    # where every rank of this job ever ran, including pods that are gone
    ran_on: dict[str, str] = {}
    for e in events:
        obj = e["involvedObject"]
        if e.get("reason") == "Scheduled" and obj.get("name", "").startswith(f"{job}-"):
            ran_on[obj["name"]] = e.get("message", "").rsplit(" to ", 1)[-1]
    for p in pods:
        if node := p["spec"].get("nodeName"):
            ran_on[p["metadata"]["name"]] = node

    for p in sorted(pods, key=lambda p: p["metadata"]["creationTimestamp"]):
        md, st = p["metadata"], p.get("status", {})
        rank = md.get("annotations", {}).get("batch.kubernetes.io/job-completion-index", "?")
        node = p["spec"].get("nodeName") or "-"
        state = st.get("phase", "?")
        if md.get("deletionTimestamp"):
            state += " (terminating)"
        for c in st.get("conditions") or []:
            if c["type"] == "DisruptionTarget" and c["status"] == "True":
                state += f", disrupted: {c.get('reason')} {c.get('message', '')}"
        mine = gpus_by_pod.get(md["name"], [])
        d.add("rank", f"rank {rank} {md['name']}", f"{state} on {node}, {len(mine)} GPUs")
        sick = [a for a in mine if int(faults.get(a.node, {}).get(str(a.index), 0))]
        if mine and not sick:
            d.add("gpu", f"{node} gpu {','.join(str(a.index) for a in mine)}", "healthy",
                  "DCGM_FI_DEV_XID_ERRORS=0")  # fmt: skip
        for a in sick:
            xid = int(faults[a.node][str(a.index)])
            d.add("gpu", a.uuid, f"XID {xid} {FATAL_XIDS.get(xid, '')}",
                  f"DCGM_FI_DEV_XID_ERRORS={xid}")  # fmt: skip

    # ranks that are already gone (evicted, preempted) live on in events
    live = {p["metadata"]["name"] for p in pods}
    for e in events:
        obj = e["involvedObject"]
        name = obj.get("name", "")
        if obj.get("kind") != "Pod" or not name.startswith(f"{job}-") or name in live:
            continue
        if e.get("reason") in ("TaintManagerEviction", "Preempted") or e.get("type") == "Warning":
            where = ran_on.get(name, "?")
            d.add(
                "rank", f"{name} (gone)", f"was on {where}; {e.get('reason')}: {e.get('message')}"
            )

    # nodes the job ran on: taints and GPU health events -> root cause
    touched = set(ran_on.values())
    for e in lab._items(lab.core.list_namespaced_event, "default"):
        node = e["involvedObject"].get("name")
        if e.get("reason") == "GpuXidFatal" and node in touched:
            d.add("node", node, f"GpuXidFatal: {e.get('message')}", "miniai-gpu-health")
            gone = sorted(p for p, n in ran_on.items() if n == node and p not in live)
            for idx, xid in faults.get(node, {}).items():
                if int(xid) in FATAL_XIDS and gone:
                    d.root_cause = (
                        f"{gpu_uuid(node, int(idx))} on {node} raised XID {xid} "
                        f"({FATAL_XIDS[int(xid)]}); node tainted, rank pods on it evicted "
                        f"({', '.join(gone)}) and rebuilt on healthy nodes"
                    )
    for node in sorted(touched):
        try:
            nd = lab._items_one(lab.core.read_node, node)
        except ApiException:
            continue
        for t in nd["spec"].get("taints") or []:
            if t["key"] == HEALTH_TAINT:
                d.add("node", node, f"taint {t['key']}={t.get('value')}:{t['effect']}")
    if d.root_cause is None:
        pre = next((f for f in d.findings if f.subject == "Preempted"), None)
        if pre and "preemptor is " in pre.fact:
            d.root_cause = "preempted by " + pre.fact.split("preemptor is ")[1]
    return d


def timeline(lab: Lab, tenant: str, job: str) -> list[tuple[str, float, float]]:
    """Spans (name, start, end) in seconds since submission, from object timestamps."""
    j = lab._items_one(lab.batch.read_namespaced_job, job, f"team-{tenant}")
    t0 = _ts(j["metadata"]["creationTimestamp"]) or 0.0
    w = _workload(lab, tenant, job) or {}
    conds = {c["type"]: c for c in (w.get("status") or {}).get("conditions") or []}
    adm = conds.get("Admitted", {})
    admitted = _ts(adm.get("lastTransitionTime")) if adm.get("status") == "True" else None
    pods = lab._items(
        lab.core.list_namespaced_pod, f"team-{tenant}", label_selector=f"{L_JOB}={job}"
    )
    started = [s for p in pods if (s := _ts(p.get("status", {}).get("startTime")))]
    spans = []
    if admitted:
        spans.append(("queued (Kueue: waiting for quota/topology)", 0.0, admitted - t0))
        if started:
            spans.append(("admitted -> all ranks started", admitted - t0, max(started) - t0))
    return spans


def lab_selector() -> str:
    return SELECTOR


def trace_job(lab: Lab, tenant: str, job: str, tp: Any = None) -> list[SpanSpec]:
    """Build the job's trace from live objects; export it if a provider is given."""
    j = lab._items_one(lab.batch.read_namespaced_job, job, f"team-{tenant}")
    pods = lab._items(
        lab.core.list_namespaced_pod, f"team-{tenant}", label_selector=f"{L_JOB}={job}"
    )
    gpus: dict[str, list[str]] = {}
    for a in assignments(lab):
        if a.job == job:
            gpus.setdefault(a.pod, []).append(a.uuid)
    spans = job_spans(j, _workload(lab, tenant, job), pods, gpus)
    if tp is not None:
        export(spans, tp)
    return spans

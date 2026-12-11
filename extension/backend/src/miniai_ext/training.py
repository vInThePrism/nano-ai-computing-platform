"""Training-jobs API: the researcher-facing surface of the lab control plane.

    POST   /api/v1/training-jobs                         submit a gang
    GET    /api/v1/training-jobs?tenant=quant            list (state per gang)
    GET    /api/v1/training-jobs/{tenant}/{name}         one job
    POST   /api/v1/training-jobs/{tenant}/{name}/complete  (simulation) finish it
    DELETE /api/v1/training-jobs/{tenant}/{name}         cancel
    GET    /api/v1/training-jobs/{tenant}/{name}/diagnosis   root-cause report
    GET    /api/v1/training-jobs/{tenant}/{name}/timeline    queue/start spans
    GET    /dcgm/metrics                                 fake dcgm-exporter

The platform does not re-implement distributed training: it validates the
request, maps it to the Kubernetes objects Kueue understands (k8s.workloads)
and explains what the control plane did. The Python SDK and the `miniai` CLI
are generated from this API's OpenAPI document (sdk/python).
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse
from kubernetes.client.exceptions import ApiException
from pydantic import BaseModel, ConfigDict, Field

from miniai_ext.lab.cluster import TENANTS, JobView, Lab
from miniai_ext.lab.observability import FakeDcgm, diagnose, timeline
from miniai_ext.workloads import Admission, Topology, TrainingJob

router = APIRouter()
DNS1123 = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


class TopologyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["required", "preferred"]
    level: Literal["block", "rack", "host"]


class TrainingJobCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        min_length=1, max_length=50, pattern=DNS1123.pattern, examples=["llama-70b-sft"]
    )
    tenant: Literal["research", "quant"]
    replicas: int = Field(default=1, ge=1, le=64, description="Workers (ranks); a gang")
    gpus_per_replica: int = Field(default=8, ge=1, le=8)
    priority: Literal["low", "normal", "high"] = "normal"
    topology: TopologyIn | None = Field(
        default=None, description="Keep all ranks inside one block/rack/host"
    )
    duration_s: float | None = Field(default=None, gt=0, le=86_400)


class TrainingJobOut(BaseModel):
    name: str
    tenant: str
    replicas: int
    gpus_per_replica: int
    priority: str | None
    state: Literal["Queued", "Pending", "PARTIAL", "Running", "Finished"]
    running: int
    nodes: list[str]
    racks: list[str]
    cluster_queue: str | None
    preempted: str | None
    reason: str | None

    @classmethod
    def of(cls, v: JobView) -> TrainingJobOut:
        return cls(
            name=v.name,
            tenant=v.tenant,
            replicas=v.replicas,
            gpus_per_replica=v.gpus_per_replica,
            priority=v.priority,
            state=v.state,  # type: ignore[arg-type]
            running=v.running,
            nodes=v.nodes,
            racks=sorted(set(v.racks)),
            cluster_queue=v.cluster_queue,
            preempted=v.preempted,
            reason=v.queue_message,
        )


class FindingOut(BaseModel):
    level: str
    subject: str
    fact: str
    evidence: str


class DiagnosisOut(BaseModel):
    tenant: str
    job: str
    root_cause: str | None
    findings: list[FindingOut]


class SpanOut(BaseModel):
    name: str
    start_s: float
    end_s: float


def get_lab(request: Request) -> Lab:
    lab: Lab | None = getattr(request.app.state, "lab", None)
    if lab is None:
        try:
            lab = Lab()
        except Exception as e:  # no kubeconfig / no cluster
            raise HTTPException(503, f"training jobs need a Kubernetes cluster: {e}") from e
        request.app.state.lab = lab
    return lab


LabDep = Annotated[Lab, Depends(get_lab)]


def _find(lab: Lab, tenant: str, name: str) -> JobView:
    if tenant not in TENANTS:
        raise HTTPException(404, f"unknown tenant {tenant}")
    v = lab.snapshot().jobs.get(name)
    if v is None or v.tenant != tenant:
        raise HTTPException(404, f"training job {tenant}/{name} not found")
    return v


@router.post("/api/v1/training-jobs", status_code=status.HTTP_201_CREATED, tags=["training-jobs"])
def submit_training_job(body: TrainingJobCreate, lab: LabDep) -> TrainingJobOut:
    """Submit a gang of `replicas` x `gpus_per_replica` GPUs to the tenant's queue."""
    topo = Topology(body.topology.mode, body.topology.level) if body.topology else None
    job = TrainingJob(
        body.name,
        body.tenant,
        replicas=body.replicas,
        gpus_per_replica=body.gpus_per_replica,
        priority=body.priority,
        topology=topo,
        duration_s=body.duration_s,
    )
    try:
        lab.submit(job, Admission.KUEUE)
    except ApiException as e:
        if e.status == 409:
            raise HTTPException(409, f"training job {body.tenant}/{body.name} exists") from e
        raise
    lab.wait_for(lambda: body.name in lab.snapshot().jobs, "job visible", timeout=5)
    return TrainingJobOut.of(lab.snapshot()[body.name])


@router.get("/api/v1/training-jobs", tags=["training-jobs"])
def list_training_jobs(
    lab: LabDep, tenant: Annotated[str | None, Query()] = None
) -> list[TrainingJobOut]:
    jobs = lab.snapshot().jobs.values()
    return [TrainingJobOut.of(v) for v in jobs if tenant in (None, v.tenant)]


@router.get("/api/v1/training-jobs/{tenant}/{name}", tags=["training-jobs"])
def get_training_job(tenant: str, name: str, lab: LabDep) -> TrainingJobOut:
    return TrainingJobOut.of(_find(lab, tenant, name))


@router.post("/api/v1/training-jobs/{tenant}/{name}/complete", tags=["training-jobs"])
def complete_training_job(tenant: str, name: str, lab: LabDep) -> TrainingJobOut:
    """Simulation only: mark every rank Succeeded (stands in for training finishing)."""
    v = _find(lab, tenant, name)
    if v.state != "Running":
        raise HTTPException(409, f"training job is {v.state}, only Running jobs can complete")
    lab.complete(name, tenant)
    return TrainingJobOut.of(v)


@router.delete(
    "/api/v1/training-jobs/{tenant}/{name}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["training-jobs"],
)
def cancel_training_job(tenant: str, name: str, lab: LabDep) -> None:
    _find(lab, tenant, name)
    lab.delete(name, tenant)


@router.get("/api/v1/training-jobs/{tenant}/{name}/diagnosis", tags=["training-jobs"])
def diagnose_training_job(tenant: str, name: str, lab: LabDep) -> DiagnosisOut:
    """Why is it queued / slow / restarted? Control-plane and GPU facts, joined."""
    _find(lab, tenant, name)
    d = diagnose(lab, tenant, name)
    return DiagnosisOut(
        tenant=tenant,
        job=name,
        root_cause=d.root_cause,
        findings=[FindingOut(**vars(f)) for f in d.findings],
    )


@router.get("/api/v1/training-jobs/{tenant}/{name}/timeline", tags=["training-jobs"])
def training_job_timeline(tenant: str, name: str, lab: LabDep) -> list[SpanOut]:
    _find(lab, tenant, name)
    return [SpanOut(name=n, start_s=a, end_s=b) for n, a, b in timeline(lab, tenant, name)]


@router.get("/dcgm/metrics", response_class=PlainTextResponse, tags=["observability"])
def dcgm_metrics(lab: LabDep) -> str:
    """dcgm-exporter compatible metrics for the lab GPUs (simulated)."""
    return FakeDcgm(lab).render()

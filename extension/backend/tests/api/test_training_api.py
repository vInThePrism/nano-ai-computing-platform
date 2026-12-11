"""Training-jobs API without a cluster: request mapping and error contract.

The Lab dependency is replaced by a recorder, so these tests pin down what the
API asks Kubernetes for. tests/scenarios + CI drive the same API for real.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from miniai.settings import Settings
from miniai_ext.app import create_app
from miniai_ext.lab.cluster import JobView, Snapshot
from miniai_ext.training import get_lab
from miniai_ext.workloads import Admission, Topology, TrainingJob


class RecordingLab:
    def __init__(self) -> None:
        self.submitted: list[tuple[TrainingJob, Admission]] = []

    def submit(self, job: TrainingJob, admission: Admission) -> None:
        self.submitted.append((job, admission))

    def wait_for(self, *_: object, **__: object) -> None:
        pass

    def snapshot(self) -> Snapshot:
        jobs = {
            j.name: JobView(j.name, j.tenant, j.replicas, j.gpus_per_replica, suspended=True)
            for j, _ in self.submitted
        }
        return Snapshot(jobs, {}, {})


@pytest.fixture
def lab_client(tmp_path: Path) -> Iterator[tuple[TestClient, RecordingLab]]:
    app = create_app(Settings(db_path=str(tmp_path / "t.db"), executor_interval_s=3600))
    lab = RecordingLab()
    app.dependency_overrides[get_lab] = lambda: lab
    with TestClient(app) as c:
        yield c, lab


def test_submit_maps_to_a_kueue_gang(lab_client: tuple[TestClient, RecordingLab]) -> None:
    c, lab = lab_client
    r = c.post(
        "/api/v1/training-jobs",
        json={
            "name": "llama-sft",
            "tenant": "research",
            "replicas": 4,
            "gpus_per_replica": 8,
            "priority": "high",
            "topology": {"mode": "required", "level": "rack"},
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["state"] == "Queued"
    job, admission = lab.submitted[0]
    assert admission is Admission.KUEUE
    assert (job.tenant, job.replicas, job.gpus_per_replica, job.priority) == (
        "research",
        4,
        8,
        "high",
    )
    assert job.topology == Topology.required("rack")


@pytest.mark.parametrize(
    "body",
    [
        {"name": "Bad_Name", "tenant": "quant"},  # not a DNS-1123 label
        {"name": "x", "tenant": "marketing"},  # unknown tenant
        {"name": "x", "tenant": "quant", "gpus_per_replica": 9},  # more than a node
        {"name": "x", "tenant": "quant", "topology": {"mode": "required", "level": "row"}},
    ],
)
def test_invalid_requests_are_problem_json(
    lab_client: tuple[TestClient, RecordingLab], body: dict[str, object]
) -> None:
    c, lab = lab_client
    r = c.post("/api/v1/training-jobs", json=body)
    assert r.status_code == 422
    assert r.headers["content-type"] == "application/problem+json"
    assert {"title", "status", "detail"} <= r.json().keys()
    assert not lab.submitted


def test_router_errors_are_problem_json_too(lab_client: tuple[TestClient, RecordingLab]) -> None:
    c, _ = lab_client
    r = c.get("/api/v1/training-jobs/nobody/x")
    assert r.status_code == 404
    assert r.headers["content-type"] == "application/problem+json"
    assert r.json()["title"] == "Not Found"
